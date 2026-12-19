"""Find the host harness among this process's ancestors.

The fallback for a harness that exports no environment marker to the
commands its agent runs (readiness.HOST_ENV_MARKERS). Kimi Code 2.5.0 is the
one: measured, its Bash tool's children see only HOME, PATH, SHELL and the
like. It does name its own process, though -- `process.title = "kimi-code"`,
which Node turns into the process name and its command line -- so walking up
the parent chain finds it.

Consulted only when no environment marker matched and no `--host-provider`
was given, and only for the providers listed here: a provider that has a
marker is better identified by it, and matching a common name such as
`node` or `claude` in an ancestor would mistake whatever happens to have
started the shell for the host.

Stdlib only: `/proc` on Linux, `ps` on macOS and other Unixes, nothing on
Windows (no cheap ancestry there; the explicit flag still works).
"""

from collections.abc import Callable, Iterator
from dataclasses import dataclass
import functools
import os
from pathlib import Path
import subprocess
import sys

from . import execresolve

# provider -> (process names, command-line fragments). A name matches the
# process name or the basename of argv[0]; a fragment matches anywhere in the
# command line (an unrenamed `node .../kimi-code/dist/main.mjs`).
PROCESS_HOSTS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "kimi": (("kimi-code",), ("/@moonshot-ai/kimi-code/",)),
}
MAX_DEPTH = 32
_PS_TIMEOUT_S = 2.0


@dataclass(frozen=True)
class ProcessInfo:
    pid: int
    ppid: int
    name: str
    command: str


def _linux_info(pid: int, proc: Path = Path("/proc")) -> ProcessInfo | None:
    try:
        stat = (proc / str(pid) / "stat").read_text(encoding="utf-8", errors="replace")
        raw = (proc / str(pid) / "cmdline").read_bytes()
    except OSError:
        return None
    # `pid (comm) state ppid ...`; comm may hold spaces and parentheses.
    close = stat.rfind(")")
    fields = stat[close + 2 :].split()
    if close < 0 or len(fields) < 2:
        return None
    name = stat[stat.find("(") + 1 : close]
    command = raw.replace(b"\0", b" ").decode("utf-8", errors="replace").strip()
    try:
        return ProcessInfo(pid, int(fields[1]), name, command)
    except ValueError:
        return None


def _ps_info(pid: int) -> ProcessInfo | None:
    ps = execresolve.safe_which("ps")
    if ps is None:
        return None
    try:
        result = subprocess.run(
            [ps, "-o", "ppid=", "-o", "comm=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=_PS_TIMEOUT_S,
            check=False,
        )
        args = subprocess.run(
            [ps, "-o", "args=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=_PS_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    parts = result.stdout.strip().split(None, 1)
    if result.returncode != 0 or len(parts) != 2:
        return None
    try:
        return ProcessInfo(pid, int(parts[0]), parts[1], args.stdout.strip())
    except ValueError:
        return None


def ancestors(
    start: int | None = None,
    info: Callable[[int], ProcessInfo | None] | None = None,
) -> Iterator[ProcessInfo]:
    """This process's parent, its parent, and so on, nearest first."""
    if info is None:
        if sys.platform == "win32":
            return
        info = _linux_info if Path("/proc/self/stat").exists() else _ps_info
    pid = os.getppid() if start is None else start
    seen: set[int] = set()
    for _ in range(MAX_DEPTH):
        if pid <= 1 or pid in seen:
            return
        seen.add(pid)
        found = info(pid)
        if found is None:
            return
        yield found
        pid = found.ppid


def _matches(process: ProcessInfo, names: tuple[str, ...], fragments: tuple[str, ...]) -> bool:
    argv0 = process.command.split(" ", 1)[0] if process.command else ""
    if Path(process.name).name in names or Path(argv0).name in names:
        return True
    return any(fragment in process.command for fragment in fragments)


def _first_host(processes: Iterator[ProcessInfo]) -> str | None:
    for process in processes:
        for provider, (names, fragments) in PROCESS_HOSTS.items():
            if _matches(process, names, fragments):
                return provider
    return None


@functools.cache
def _live_host() -> str | None:
    # A process's ancestry does not change under it, and on macOS each step
    # costs two `ps` calls, so the live answer is computed once.
    return _first_host(ancestors())


def detect(processes: Iterator[ProcessInfo] | None = None) -> str | None:
    """The nearest ancestor that is a known marker-less host, or None."""
    return _live_host() if processes is None else _first_host(processes)
