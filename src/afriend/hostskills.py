"""Where each host harness loads afriend's skills from, and how to refresh them.

`afriend skills` reports, per host, whether the afriend plugin or skills are
installed, their version, and where they load from. `afriend skills update`
refreshes only hosts that already have them, from the payload the installed
CLI carries (`pluginpayload`), using the host's own CLI where it has one.

A host loading from somewhere afriend does not manage -- a git checkout, a
Git marketplace, another directory -- is left alone unless the user passes
`--migrate`: switching it to the CLI's copy changes where that host reads
skills from, so it has to be asked for.

The host adapters live in `hostskills_plugins` (Claude Code, Codex,
Antigravity) and `hostskills_dirs` (Kimi Code and the skill-folder hosts); this module holds
what they share.
"""

from collections.abc import Callable, Mapping, Sequence
import contextlib
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import subprocess
from typing import Any, Protocol

from . import gitproc
from .pluginpayload import Payload

PROBE_TIMEOUT_S = 30.0
UPDATE_TIMEOUT_S = 300.0


@dataclass(frozen=True)
class Ran:
    """One host CLI invocation's result."""

    code: int
    out: str
    err: str


def run_cli(argv: Sequence[str], timeout: float = PROBE_TIMEOUT_S) -> Ran:
    """Run a host CLI with no stdin; a missing binary or timeout is a result.

    The CLI runs in its own process group (a process tree on Windows), and a
    timeout stops the whole of it, as `gitproc` does for git: a plugin
    installer the CLI started must not go on changing the host's state after
    afriend has reported the step as failed.
    """
    try:
        process = subprocess.Popen(
            list(argv),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            creationflags=gitproc.NEW_GROUP_FLAGS,
        )
    except OSError as exc:
        return Ran(127, "", str(exc))
    try:
        out, err = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        gitproc.reap_tree(process)
        return Ran(
            124, "", f"timed out after {timeout:.0f}s; it and everything it started were stopped"
        )
    return Ran(process.returncode, _text(out), _text(err))


def _text(raw: bytes) -> str:
    return raw.decode("utf-8", errors="replace")


def tail(text: str, limit: int = 300) -> str:
    """The last non-empty line of `text`, shortened, for a one-line failure."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    last = lines[-1] if lines else ""
    return last if len(last) <= limit else "..." + last[-limit:]


class ProbeError(Exception):
    """A host CLI answered, but not in a way that says what is installed."""


def run_json(argv: Sequence[str]) -> Any:
    ran = run_cli(argv)
    if ran.code != 0:
        raise ProbeError(f"`{' '.join(argv[1:])}` exited {ran.code}: {tail(ran.err or ran.out)}")
    try:
        return json.loads(ran.out)
    except json.JSONDecodeError as exc:
        raise ProbeError(f"`{' '.join(argv[1:])}` did not print JSON ({exc.msg})") from exc


@dataclass(frozen=True)
class Install:
    """One place a host loads afriend from.

    `kind` is `managed` (the CLI's copy under the data root), `checkout`
    (inside a git working tree), `git` (a Git marketplace the host fetches),
    `copy` (a plain directory copy of the skills), `path` (any other
    directory) or `unknown`. `current` is true when a managed install already
    reads through the data root's `current` pointer.
    """

    version: str | None
    kind: str
    source: str | None
    ident: str = ""
    scope: str | None = None
    current: bool = False


@dataclass(frozen=True)
class HostStatus:
    host: str
    label: str
    installs: tuple[Install, ...] = ()
    problem: str | None = None
    note: str | None = None
    executable: str | None = None
    # What a host's own plan needs beyond `installs`, e.g. its marketplaces.
    facts: Mapping[str, Any] = field(default_factory=dict)

    @property
    def installed(self) -> bool:
        return bool(self.installs)


@dataclass(frozen=True)
class Step:
    """One change: a host command (`argv`) or a file change (`apply`).

    `undo` puts back what this step changed; when a later step of the same
    plan fails, the done steps' undos run, last first.
    """

    text: str
    argv: tuple[str, ...] | None = None
    apply: Callable[[], None] | None = None
    undo: tuple["Step", ...] = ()


@dataclass(frozen=True)
class HostPlan:
    steps: tuple[Step, ...] = ()
    skip: str | None = None
    notes: tuple[str, ...] = ()
    restart: str | None = None
    # (ident, scope) of installs the plan names but leaves for the user, so
    # an old version there after the update is not a failure of the update.
    left: tuple[tuple[str, str | None], ...] = ()


@dataclass(frozen=True)
class Context:
    environ: Mapping[str, str]
    payload: Payload
    extra: dict[str, Any] = field(default_factory=dict)


class Host(Protocol):
    name: str
    label: str

    def homes(self, environ: Mapping[str, str]) -> list[Path]:
        """The folders this host's state lives in, which tell one user home
        (or config directory) from another."""
        ...

    def probe(self, ctx: Context) -> HostStatus: ...

    def plan(self, status: HostStatus, ctx: Context, migrate: bool) -> HostPlan: ...


def _absolute(path: str | Path) -> Path:
    # Absolute and normalized without resolving symlinks: `current` is a link.
    return Path(os.path.normpath(Path(path).expanduser().absolute()))


def is_under(path: str | Path, root: Path) -> bool:
    """True when `path` lies in `root`, literally or once symlinks resolve."""
    candidates = {_absolute(path)}
    with contextlib.suppress(OSError):
        candidates.add(Path(path).expanduser().resolve())
    roots = {_absolute(root)}
    with contextlib.suppress(OSError):
        roots.add(root.resolve())
    return any(c == r or r in c.parents for c in candidates for r in roots)


def resolved(path: Path) -> Path:
    """`path` with links followed, or as given where that fails (a loop)."""
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return path


def same_path(left: str | Path, right: Path) -> bool:
    return _absolute(left) == _absolute(right)


def inside_checkout(path: str | Path) -> bool:
    """True when `path` or a parent holds a `.git` entry."""
    start = _absolute(path)
    return any((candidate / ".git").exists() for candidate in (start, *start.parents))


def classify(path: str | None, payload: Payload) -> str:
    if not path:
        return "unknown"
    if is_under(path, payload.root):
        return "managed"
    if inside_checkout(path):
        return "checkout"
    return "path"


def foreign_message(install: Install) -> str:
    """Why a host is left alone without --migrate, and the two ways forward."""
    where = install.source or "an unknown source"
    if install.kind == "checkout":
        loads = f"loads from a checkout at {where}"
        yourself = "update the checkout yourself"
    elif install.kind == "git":
        loads = f"loads from the Git marketplace {where}"
        yourself = "refresh it with the host's own marketplace update"
    else:
        loads = f"loads from {where}"
        yourself = "update that copy yourself"
    return f"{loads}; run with --migrate to switch to the CLI's copy, or {yourself}"


def base_version(version: str) -> str:
    """`0.14.0+codex.local-...` -> `0.14.0`: a local cachebuster is the same release."""
    return version.split("+", 1)[0].strip()


def matches(version: str | None, cli: str) -> bool:
    return version is not None and base_version(version) == base_version(cli)


def _numbers(version: str) -> tuple[int, ...] | None:
    parts = base_version(version).split(".")
    if not parts or not all(part.isdigit() for part in parts):
        return None
    return tuple(int(part) for part in parts)


def is_behind(version: str | None, cli: str) -> bool:
    """True only when both versions parse and the installed one is older."""
    if version is None:
        return False
    installed, ours = _numbers(version), _numbers(cli)
    return installed is not None and ours is not None and installed < ours


def read_json_file(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def manifest_version(plugin_dir: Path) -> str | None:
    """The version a plugin directory declares in any host's manifest."""
    for manifest in (".claude-plugin", ".codex-plugin", ".kimi-plugin"):
        data = read_json_file(plugin_dir / manifest / "plugin.json")
        if isinstance(data, dict) and isinstance(data.get("version"), str):
            return str(data["version"])
    return None
