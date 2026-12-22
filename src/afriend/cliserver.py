"""A CLI's own server, started by afriend on a port afriend chose.

opencode 2.5.1's `run --standalone` starts a private `opencode serve --stdio
--port 0` and talks to it over loopback TCP. The port is random and no flag or
variable fixes it, so a confined opencode needed the kernel's whole ephemeral
range (usually 32768-60999), and Landlock cannot limit a port to loopback:
every loopback and LAN service listening in that range was reachable from the
sandbox.

So afriend starts the server itself, the way `--standalone` would, on a free
loopback port it picks, and runs the CLI against it (`opencode run --server
URL`). The sandbox then admits that one port. An adapter declares this with a
`[server]` table:

* `argv` -- the server's arguments after the binary; `{port}` is replaced.
* `attach_argv` -- appended to the friend's argv; `{url}` is replaced with
  `http://127.0.0.1:<port>`.
* `password_env` -- the variable both processes read the server password
  from. A fresh random one is generated per launch, so nothing else on the
  machine that finds the port can drive the server.

The server is what runs the model's tools, so it is launched with the same
environment and under the same OS policy as the friend. The readiness
protocol is opencode's `--stdio` one: the first stdout line is
`{"url": "http://127.0.0.1:<port>"}`, and the server exits when its stdin
closes. Teardown closes stdin, waits briefly, then sweeps the process group
(POSIX) or Job Object (Windows) exactly as spawn.py sweeps a friend. The
server's output is drained by procio's pumps, as a friend's is: a pump still
blocked after the sweep means a descendant that left the group (`setsid()`)
still holds the pipe, and that counts as a suspected orphan, as in spawn.py.
A server that fails to start carries its teardown's verdict with it
(`StartFailure.leaked`), so a leak during a failed start still reaches the
friend's `orphans_suspected`.

The port is released between being chosen and being bound, so another
process can take it. A server that then dies before it is ready, with its
port now held by someone else and its own teardown clean, is retried on a fresh port -- ATTEMPTS in all
-- and the sandbox policy is rebuilt for each port, so only the port the
server actually bound is ever admitted to the friend.

Measured against opencode 2.5.1 (2026-12-20, no model call): `serve --stdio
--hostname 127.0.0.1 --port N` with OPENCODE_PASSWORD set printed
`{"url":"http://127.0.0.1:N"}` in 0.35s, answered `/api/info` only with that
password (HTTP basic, user `opencode`; a wrong one got 401), and exited 0
within 0.1s of its stdin closing. In stdio mode it removes the password from
its own environment before running anything, so the model's tools never see
it.
"""

from collections.abc import Callable
import contextlib
from dataclasses import dataclass, field
import json
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import threading
import time
from typing import Any

from . import procio, spawn
from .errors import UsageError

if sys.platform == "win32":
    from . import wingroup
else:
    from . import procgroup

LOOPBACK = "127.0.0.1"
# How long a server may take to print its readiness line. opencode answers
# in well under a second; under bwrap on a cold cache it loads its bundle
# first, so this is generous rather than tight.
READY_TIMEOUT_S = 60.0
# After stdin closes, how long a server gets to exit on its own before its
# group is signalled.
STOP_GRACE_S = 3.0
# Ports tried when the chosen one is taken before the server binds it.
ATTEMPTS = 3
_TAIL_BYTES = 4096
_POLL_S = 0.05
# What the pumps keep: stdout is read only for its first line; stderr for a
# failure's tail. Past these they drain into the void.
_STDOUT_LIMIT = 64 * 1024
_STDERR_LIMIT = 1024 * 1024


@dataclass(frozen=True)
class ServerDecl:
    argv: tuple[str, ...]
    attach_argv: tuple[str, ...]
    password_env: str = ""


def _strings(path: Path, key: str, raw: object) -> tuple[str, ...]:
    if not isinstance(raw, list) or not raw or not all(isinstance(x, str) and x for x in raw):
        raise UsageError(f"{path}: server.{key} must be a nonempty list of nonempty strings")
    return tuple(raw)


def parse(path: Path, raw: object, prompt_mode: str) -> ServerDecl | None:
    """The adapter's `[server]` table, or None when it declares none."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise UsageError(f"{path}: server must be a table")
    argv = _strings(path, "argv", raw.get("argv"))
    attach = _strings(path, "attach_argv", raw.get("attach_argv"))
    if not any("{port}" in part for part in argv):
        raise UsageError(f"{path}: server.argv must name {{port}}")
    if not any("{url}" in part for part in attach):
        raise UsageError(f"{path}: server.attach_argv must name {{url}}")
    password_env = raw.get("password_env", "")
    if not isinstance(password_env, str):
        raise UsageError(f"{path}: server.password_env must be a string")
    # attach_argv is appended after everything build_argv emits, which is
    # only safe when no prompt rides at the end of argv.
    if prompt_mode != "stdin":
        raise UsageError(f"{path}: a server needs prompt_mode = 'stdin'")
    return ServerDecl(argv, attach, password_env)


def url_for(port: int) -> str:
    return f"http://{LOOPBACK}:{port}"


def server_args(decl: ServerDecl, port: int) -> list[str]:
    return [part.replace("{port}", str(port)) for part in decl.argv]


def attach_args(decl: ServerDecl, port: int) -> list[str]:
    return [part.replace("{url}", url_for(port)) for part in decl.attach_argv]


def free_port() -> int:
    """A loopback port nothing is listening on right now.

    Released before the server binds it, so another process could take it in
    between; the server then fails to start and the friend fails with that
    reason, rather than anything connecting somewhere unintended -- the URL
    the server reports is checked against the port afriend chose.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind((LOOPBACK, 0))
        port: int = probe.getsockname()[1]
        return port


@dataclass
class Plan:
    """One launch's server: how to start it and the password both sides
    get. The port is chosen per attempt (see `launch`)."""

    name: str
    launcher: list[str]
    decl: ServerDecl
    password: str = field(default_factory=lambda: secrets.token_urlsafe(32), repr=False)

    def argv(self, port: int) -> list[str]:
        return [*self.launcher, *server_args(self.decl, port)]

    def attach(self, port: int) -> list[str]:
        return attach_args(self.decl, port)

    def env(self) -> dict[str, str]:
        return {self.decl.password_env: self.password} if self.decl.password_env else {}


def plan(name: str, launcher: list[str], decl: ServerDecl) -> Plan:
    return Plan(name, launcher, decl)


def port_taken(port: int) -> bool:
    """Whether something else is listening on `port` now -- asked after a
    server exited before it was ready, to tell a lost race for the port
    from any other startup failure."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        try:
            probe.bind((LOOPBACK, port))
        except OSError:
            return True
    return False


@dataclass(frozen=True)
class StartFailure:
    """Why a server did not come up, and whether stopping it may have left
    something running (the same contract as `stop`'s result)."""

    reason: str
    leaked: bool = False


@dataclass
class RunningServer:
    process: subprocess.Popen[bytes]
    pgid: int
    job: int | None
    port: int
    _stdout: list[str] = field(default_factory=list)
    _stderr: list[str] = field(default_factory=list)
    _stop: threading.Event = field(default_factory=threading.Event)
    _threads: list[threading.Thread] = field(default_factory=list)

    def stderr_tail(self) -> str:
        return "".join(self._stderr)[-_TAIL_BYTES:].strip()

    def first_line(self) -> str | None:
        """The server's first stdout line once it is complete -- or, once
        stdout has ended, whatever came; None while still waiting."""
        text = "".join(self._stdout)
        if "\n" in text:
            return text.split("\n", 1)[0]
        if self._threads and not self._threads[0].is_alive():
            return text
        return None


def _pump(running: RunningServer, stream: Any, into: list[str], limit: int) -> threading.Thread:
    return threading.Thread(
        target=procio._pump_output,
        args=(stream, into, running._stop, limit, threading.Event()),
        daemon=True,
    )


def _launch(argv: list[str], cwd: Path, env: dict[str, str], port: int) -> RunningServer | str:
    launched = spawn._launch_child(argv, cwd, env, time.monotonic())
    if isinstance(launched, spawn.SpawnResult):
        return launched.failure_reason or "the server could not be started"
    return RunningServer(launched.process, launched.pgid, launched.job, port)


def _reported_url(line: str) -> str | None:
    try:
        data: Any = json.loads(line)
    except ValueError:
        return None
    url = data.get("url") if isinstance(data, dict) else None
    return url if isinstance(url, str) else None


def start(
    argv: list[str],
    cwd: Path,
    env: dict[str, str],
    port: int,
    *,
    name: str = "opencode",
    ready_timeout_s: float = READY_TIMEOUT_S,
    abort_event: threading.Event | None = None,
) -> RunningServer | StartFailure:
    """Launch the server and wait for its readiness line; a StartFailure
    (the server already stopped) when it does not come up as asked."""
    running = _launch(argv, cwd, env, port)
    if isinstance(running, str):
        return StartFailure(f"{name} server failed to start: {running}")
    process = running.process
    assert process.stdout is not None and process.stderr is not None
    running._threads = [
        _pump(running, process.stdout, running._stdout, _STDOUT_LIMIT),
        _pump(running, process.stderr, running._stderr, _STDERR_LIMIT),
    ]
    for thread in running._threads:
        thread.start()
    deadline = time.monotonic() + ready_timeout_s
    problem: str | None = None
    while (first := running.first_line()) is None:
        time.sleep(_POLL_S)
        if abort_event is not None and abort_event.is_set():
            problem = f"the run was aborted while the {name} server was starting"
            break
        if time.monotonic() >= deadline:
            problem = f"{name} server failed to start: not ready after {ready_timeout_s:g}s"
            break
    if problem is None:
        reported = _reported_url(first) if first else None
        if reported == url_for(port):
            return running
        if reported is not None:
            problem = (
                f"{name} server failed to start: it reported {reported}, expected {url_for(port)}"
            )
        elif first and first.strip():
            line = first.strip()[:200]
            problem = f"{name} server failed to start: unexpected first line {line!r}"
    leaked = stop(running)
    if problem is None:
        tail = running.stderr_tail()
        problem = (
            f"{name} server failed to start: exited with code {process.returncode} "
            "before it was ready" + (f": {tail}" if tail else "")
        )
    if leaked:
        problem += "; stopping it may have left processes running"
    return StartFailure(problem, leaked)


def launch(
    server: Plan | None,
    argv_for: Callable[[int], list[str]],
    cwd: Path,
    env: dict[str, str],
    *,
    timeout_s: float,
    abort_event: threading.Event | None,
) -> tuple[RunningServer | StartFailure | None, int | None]:
    """`start` for a dispatch, and the port the server got: (None, None)
    when the adapter declares no server.

    `argv_for(port)` builds the server's argv for one port -- sandboxed by a
    policy built for that port. A server that dies before it is ready while
    another process now holds its port lost a race for it (`free_port`
    released it before the server bound it), so a fresh port is tried, up to
    ATTEMPTS in all. Any other failure ends the launch at once -- and so
    does one whose teardown may have leaked: a survivor of that server could
    be what holds the port, so it is not blamed on someone else.
    """
    if server is None:
        return None, None
    taken: list[int] = []
    for _ in range(ATTEMPTS):
        port = free_port()
        result = start(
            argv_for(port),
            cwd,
            env,
            port,
            name=server.name,
            ready_timeout_s=min(READY_TIMEOUT_S, timeout_s),
            abort_event=abort_event,
        )
        aborted = abort_event is not None and abort_event.is_set()
        if (
            isinstance(result, StartFailure)
            and not result.leaked
            and not aborted
            and port_taken(port)
        ):
            taken.append(port)
            continue
        return result, port
    ports = ", ".join(str(port) for port in taken)
    return (
        StartFailure(
            f"{server.name} server failed to start: another process took each of the "
            f"{ATTEMPTS} ports it was given ({ports})"
        ),
        None,
    )


def exit_note(running: RunningServer) -> str | None:
    """Why a friend may have failed: its server was already gone."""
    code = running.process.poll()
    if code is None:
        return None
    tail = running.stderr_tail()
    return f"the server had exited with code {code}" + (f": {tail}" if tail else "")


def stop(running: RunningServer) -> bool:
    """Close stdin, give the server a moment, then sweep its whole group.

    Returns True when something may have survived (the same contract as
    spawn's orphans_suspected)."""
    process = running.process
    if process.stdin is not None:
        with contextlib.suppress(OSError):
            process.stdin.close()
    with contextlib.suppress(subprocess.TimeoutExpired):
        process.wait(timeout=STOP_GRACE_S)
    if sys.platform == "win32":
        if running.job is not None:
            leaked = wingroup.terminate(running.job, grace_seconds=spawn.KILL_GRACE_SECONDS)
            wingroup.close(running.job)
        else:
            leaked = wingroup.taskkill_tree(process.pid, timeout=spawn.KILL_GRACE_SECONDS)
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=spawn.KILL_GRACE_SECONDS)
    else:
        leaked = procgroup._terminate_group(process, running.pgid)
    escaped = _join_pumps(running)
    return leaked or escaped or process.returncode is None


def _join_pumps(running: RunningServer) -> bool:
    """Join the output pumps after the sweep; True when one was still
    blocked -- something outside the swept group (a `setsid()` descendant)
    still holds the pipe, the evidence spawn.py uses too.

    A stream is closed here only once its pump has exited: closing it under
    a reader still inside it could wait on that reader forever."""
    for thread in running._threads:
        thread.join(timeout=procio._DRAIN_JOIN_S)
    escaped = any(thread.is_alive() for thread in running._threads)
    if escaped:
        # The POSIX pumps poll this and return within one interval after
        # their drain window; a Windows pump is unblocked only by its job's
        # termination and, if a handle somehow survived that, stays a
        # parked daemon thread.
        running._stop.set()
        for thread in running._threads:
            thread.join(timeout=procio._DRAIN_JOIN_S + 2 * _POLL_S)
    if not any(thread.is_alive() for thread in running._threads):
        for stream in (running.process.stdout, running.process.stderr):
            if stream is not None:
                with contextlib.suppress(OSError):
                    stream.close()
    return escaped
