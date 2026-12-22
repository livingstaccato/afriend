"""Run one friend under a timeout, in its own process group.

Agent CLIs spawn descendants -- MCP servers, shells, language servers -- so
killing only the parent on timeout leaves them running, making network calls
and writing files after the run has been marked incomplete. Hence process
groups: SIGTERM to the whole group, a grace period, then SIGKILL to the whole
group. A friend can also leave a descendant running after exiting 0 (it never
timed out at all), so the same sweep runs after every round, not only after a
timeout -- see `run_process`.

Exit status is not evidence of success either: a friend can exit 0 while
answering an unrelated prompt, or after writing its findings somewhere other
than stdout. A round only counts as succeeded when exit is 0 AND stdout
parsed AND normalize() found at least one claim or an explicit
`{"no_findings": true}` marker. A timeout always takes precedence over
parsing: a killed friend's truncated output never enters the repair path, it
is simply a failed round.

Two more things worth calling out because they are easy to miss:

`subprocess.Popen.communicate()` does not return once the process we spawned
has exited -- it returns once the process has exited *and* both its stdout
and stderr pipes have hit EOF. Any subprocess call that does not explicitly
redirect stdio inherits fds 0/1/2 from its parent regardless of `close_fds`
(that only governs fds >= 3), so a descendant the friend spawned and never
waited on can hold our stdout/stderr pipes open long after the friend itself
has finished and printed its answer -- built on `communicate()`, that would
misreport a real, fast success as a timeout. This module avoids
`communicate()` for exactly that reason: stdin is written and stdout/stderr
are drained on background threads, while the main flow polls `process.poll()`
directly to learn when *our* child is done, independent of whether any pipe
has reached EOF.

A descendant that leaves the process group entirely (calling its own
`os.setsid()` before this module can intervene -- see `test_setsid_escapee_is_not_reaped`)
can hold a stdout/stderr pipe open forever; nothing this process does can
force it closed. A pump thread blocked in a plain, buffered `readline()`
cannot be reliably unblocked from another thread either -- verified directly
on this runtime: closing the file object from a different thread while a
`readline()` call is blocked inside it does not make that call return.
Reading is therefore done through a non-blocking fd polled with `selectors`,
so a pump thread is never stuck in a syscall it can't get back out of: it is
always back at a `stop_event` check within one `_POLL_INTERVAL_S`.
"""

import contextlib
from dataclasses import dataclass
import errno
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import warnings

from .claimschema import CLAIM_CONTRACT
from .contracts import PayloadContract
from .envelopes import (
    ContextOverflow,
    Envelope,
    answer_is_complete,
    context_overflow,
    envelope_error,
)
from .normalize import NormalizeResult, normalize
from .procio import (
    _DRAIN_JOIN_S,
    _POLL_INTERVAL_S,
    _buffer_looks_finished,
    _pump_output,
    _pump_stdin,
)

_WINDOWS = sys.platform == "win32"

# Branches that call Windows-only APIs test sys.platform itself rather than
# _WINDOWS: mypy skips a sys.platform branch that cannot run on the platform
# it is checking, and would otherwise report those APIs missing on POSIX.
if sys.platform == "win32":
    from . import wingroup

    # CREATE_SUSPENDED: the process runs no code of its own until
    # wingroup.resume() is called, which happens only after wingroup.assign()
    # has been attempted -- closing the pre-assignment escape window
    # documented in wingroup.py's module docstring and assign()'s own.
    _CREATIONFLAGS = subprocess.CREATE_NEW_PROCESS_GROUP | wingroup.CREATE_SUSPENDED
else:
    from .procgroup import _terminate_group

    _CREATIONFLAGS = 0


def _child_exited(process: subprocess.Popen[bytes]) -> bool:
    """Return whether `process` has exited without reaping it on Linux.

    Keeping our direct child as an unreaped zombie via `waitid(WNOWAIT)` until
    `_terminate_group` finishes prevents Linux from recycling its PID/PGID
    before we signal the group. macOS XNU returns EPERM from `killpg` when the
    only process remaining in a group is a zombie, which would falsely flag
    `orphans_suspected` on every clean exit, so non-Linux POSIX reaps via
    `process.poll()`.
    """
    if process.returncode is not None:
        return True
    if sys.platform.startswith("linux") and hasattr(os, "waitid"):
        try:
            result = os.waitid(
                os.P_PID,
                process.pid,
                os.WEXITED | os.WNOWAIT | os.WNOHANG,
            )
        except ChildProcessError:
            return True
        except OSError as exc:
            if exc.errno not in (errno.ENOSYS, errno.EPERM, errno.EINVAL):
                raise
            return process.poll() is not None
        return result is not None
    return process.poll() is not None


# Wait windows for group escalation: this long for the group to exit after
# SIGTERM, then (if anything is still alive) this long for it to actually
# disappear after SIGKILL. SIGKILL cannot be blocked or ignored, so anything
# still a *member* of the group cannot survive it -- only a descendant that
# has left the group entirely (e.g. via its own os.setsid()) can outlast
# this, and that is a real, accepted limitation, not a bug here.
GRACE_SECONDS = 10
KILL_GRACE_SECONDS = 5
# The exit code this runner deliberately sets when it terminates a friend's
# Job Object on Windows after its answer already looked complete. Both
# platforms primarily record whether the runner initiated the stop
# (`killed_by_runner`); on POSIX that alone decides it, because a CLI that
# handles SIGTERM exits with a code of its own choosing (143, 130, 1), so the
# sign of the returncode cannot. On Windows `TerminateJobObject`'s exit code
# is whatever this process chooses to pass, and Python reports exactly that
# once `process.wait()` is called. This value is picked to be one no real
# CLI plausibly exits with on its own, so `killed_after_answering` below can
# match on it as a second, independent signal.
WINDOWS_KILLED_AFTER_ANSWER_EXIT_CODE = 0x2F1A5EED
# Per-stream ceiling on what one friend may make this process hold. The
# timeout bounds how LONG a friend runs; without this, nothing bounds how
# much memory it costs.
#
# Per STREAM, per FRIEND -- the run-level figure is larger and worth stating
# rather than leaving a reader to multiply: with ceilings.DEFAULT_MAX_CONCURRENCY
# friends in flight and two streams each, the accumulation bound is
# concurrency x 2 x this number. At the defaults that is 512MiB of captured
# text before the joins below. An earlier version of this comment called
# 32MiB "far below anything that threatens the host" while the sentence above
# it noted friends run concurrently, which is the multiplication it skipped.
#
# In practice a real critique is tens of KB and nothing approaches this; the
# ceiling exists for the friend that loops, and one looping friend costs
# 64MiB, not 512.
MAX_OUTPUT_BYTES = 32 * 1024 * 1024
# The largest persisted capture a stream under MAX_OUTPUT_BYTES can produce.
# The pumps decode with errors="replace", so every invalid input byte becomes
# U+FFFD -- three bytes once re-encoded as UTF-8. A friend emitting ~11 MiB
# of non-UTF-8 output therefore persists a ~33 MiB capture, and any re-read
# of a capture bounded by the raw-byte ceiling rejects a file this module
# legitimately produced.
MAX_CAPTURE_BYTES = 3 * MAX_OUTPUT_BYTES


@dataclass
class SpawnResult:
    argv: list[str]
    exit_code: int | None
    stdout: str
    stderr: str
    duration_s: float
    timed_out: bool
    result: NormalizeResult
    failure_reason: str | None
    orphans_suspected: bool
    # The friend had already written its whole answer and had not exited.
    # Recorded because the run stopped it deliberately, and a reader
    # comparing durations should not have to guess why one friend's wall
    # clock is shorter than the CLI's own report of itself.
    stopped_after_answer: bool = False
    # The friend produced more than MAX_OUTPUT_BYTES on a stream and was cut
    # off. Recorded rather than inferred from the failure text, because a
    # reader comparing a short stdout against a long duration otherwise has
    # no way to tell truncation from a friend that simply said little.
    output_truncated: bool = False
    # What the CLI itself said went wrong, taken from its declared envelope
    # rather than from stderr. A provider that fails for a reason it states
    # plainly -- a quota, a rejected model -- states it in its structured
    # output, and the audit row used to fold in the stderr tail instead and
    # leave the actual reason readable only in the raw capture.
    provider_error: str | None = None
    # True only when dispatch successfully wrapped this executable in an OS
    # confinement command. Read-only CLI flags are a separate guarantee.
    os_confined: bool = False
    # How an OS-confined friend's network was filtered (netpolicy's
    # `network_egress` values) and the TCP ports it could connect to.
    # Recorded per friend because the ports depend on its own proxy and
    # provider configuration.
    network_egress: str | None = None
    allowed_ports: tuple[int, ...] = ()
    allowed_port_ranges: tuple[tuple[int, int], ...] = ()
    # What the launcher's seccomp filter did to non-TCP sockets on Linux
    # (netpolicy's `non_tcp_egress` values); None off bwrap.
    non_tcp_egress: str | None = None
    # Ports outside that set which a FAILED filtered friend's own error names
    # as refused (egresshint). Advice for the report; it widens nothing.
    blocked_ports: tuple[int, ...] = ()
    # "config" when blocked_ports is the configured endpoint's port standing
    # in for an error that named none (egresshint.from_config); else "".
    blocked_ports_source: str = ""
    # The provider's own configured ports at dispatch, so the hint's
    # `providers set-ports` (which replaces the list) can keep them.
    provider_ports: tuple[int, ...] = ()
    # Token-usage events the CLI wrote somewhere other than stdout -- kimi's
    # session log (see sessionusage) -- collected before its home is removed.
    usage_log: str = ""
    # Why reading that log failed, when it did: recorded as the row's
    # usage/reported-model reason instead of costing the friend its answer.
    usage_log_error: str | None = None
    # Why the friend likely read only part of its prompt (an ollama context
    # window that cut it), or None. Recorded as a run downgrade.
    input_truncated: str | None = None
    # The effort this call was dispatched at when a round control changed it
    # (roundcontrols: a judging round's lower effort), else None. The friend's
    # spec keeps its own effort, which is its ledger identity.
    dispatched_effort: str | None = None
    # Set when this failure is a property of the PROMPT, so the same prompt
    # -- or a larger one, which is what every judging round sends -- fails
    # the same way: one of the DETERMINISTIC_* values below. The repeat
    # tracker disables such a friend after one round instead of two.
    deterministic: str | None = None

    def network_row(self) -> dict[str, object]:
        """The run.json fields saying how this friend's network was filtered;
        empty for a friend that was not OS-confined."""
        if self.network_egress is None:
            return {}
        row: dict[str, object] = {
            "network_egress": self.network_egress,
            "allowed_ports": list(self.allowed_ports),
            "allowed_port_ranges": [list(span) for span in self.allowed_port_ranges],
        }
        if self.non_tcp_egress is not None:
            row["non_tcp_egress"] = self.non_tcp_egress
        return row


# The exec refused the argv as too large (E2BIG, or WinError 206 on Windows):
# no process started and no model was called (issue #12).
DETERMINISTIC_ARGV_LIMIT = "argv-limit"
# The CLI reported that the prompt overflowed the model's context window and
# that its own recovery failed (issue #11).
DETERMINISTIC_CONTEXT_OVERFLOW = "context-overflow"
# ERROR_FILENAME_EXCED_RANGE: CreateProcess's answer to a command line over
# 32,767 characters.
_WINERROR_COMMAND_LINE_TOO_LONG = 206


def overflow_reason(overflow: ContextOverflow) -> str:
    """The failure reason for a prompt the model's context could not hold.

    The CLI's own sentence is not repeated here: it is the result's
    `provider_error`, which the friend row already shows beside this.
    """
    size = f" (input {overflow.input_tokens} tokens)" if overflow.input_tokens else ""
    return f"prompt exceeded the model's context window{size}"


def _argv_too_long(exc: OSError) -> bool:
    return (
        exc.errno == errno.E2BIG
        or getattr(exc, "winerror", None) == _WINERROR_COMMAND_LINE_TOO_LONG
    )


def _early_failure(
    argv: list[str],
    duration: float,
    reason: str,
    *,
    orphans_suspected: bool = False,
    deterministic: str | None = None,
) -> SpawnResult:
    """Build a SpawnResult for a friend that never actually started (the
    binary is missing or not executable). run_process's signature promises
    a SpawnResult, not an exception: Task 12 calls this inside a thread
    pool, where an escaping FileNotFoundError/PermissionError from Popen()
    would take down the whole dispatch instead of marking one friend
    failed.

    `orphans_suspected` defaults to False for the ordinary case this
    function was written for: Popen() itself never returned a process, so
    there is nothing that could have been left running. A caller that DID
    spawn something -- Windows' resume-failure path, which cleans up a
    process it may or may not have actually killed -- must pass the real
    outcome through rather than accepting this default, or a leak that
    cleanup could not confirm gets reported as a clean sweep.
    """
    return SpawnResult(
        argv,
        None,
        "",
        "",
        duration,
        False,
        NormalizeResult(None, [reason], False),
        reason,
        orphans_suspected,
        deterministic=deterministic,
    )


@dataclass(frozen=True)
class _LaunchedProcess:
    process: subprocess.Popen[bytes]
    pgid: int
    job: int | None


@dataclass
class _PumpState:
    stdout_chunks: list[str]
    stderr_chunks: list[str]
    stdout_overflow: threading.Event
    stderr_overflow: threading.Event
    stdout_failed: threading.Event
    stderr_failed: threading.Event
    stop_event: threading.Event
    threads: tuple[threading.Thread, threading.Thread, threading.Thread]
    started_threads: list[threading.Thread]


@dataclass(frozen=True)
class _MonitorOutcome:
    timed_out: bool
    aborted: bool
    answered: bool


@dataclass(frozen=True)
class _ReapOutcome:
    orphans_suspected: bool
    killed_by_runner: bool


def _launch_child(
    argv: list[str],
    cwd: Path,
    env: dict[str, str] | None,
    started: float,
) -> _LaunchedProcess | SpawnResult:
    """Spawn the child process and attach platform process-group tracking.

    On POSIX, `start_new_session=True` places the child in its own session and
    process group (pgid == pid). On Windows, the child starts suspended so it
    can be assigned to a Job Object before running any code of its own, then
    resumed; any failure in that window tears down the suspended process.
    """
    try:
        process = subprocess.Popen(
            argv,
            cwd=str(cwd),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            creationflags=_CREATIONFLAGS,
            # None inherits, which is what an unconfined friend gets. A
            # confined one is handed an allowlisted environment instead --
            # see childenv, and dispatch._dispatch for who gets which.
            env=env,
        )
    except FileNotFoundError:
        # Popen raises the same error for a missing executable and a missing
        # working directory, and reporting both as "binary not found" sends
        # a reader hunting for a CLI that is installed. A missing agent CLI
        # is this tool's most common setup problem, so the message has to
        # name the right thing.
        missing = (
            f"binary not found: {argv[0]}"
            if cwd is not None and Path(cwd).is_dir()
            else f"working directory not found: {cwd}"
        )
        return _early_failure(argv, time.monotonic() - started, missing)
    except PermissionError:
        return _early_failure(argv, time.monotonic() - started, f"binary not executable: {argv[0]}")
    except ValueError as exc:
        # An argv element with a NUL byte: an argv-prompt friend handed an
        # artifact containing U+0000. One friend's bad input, not a crash.
        return _early_failure(argv, time.monotonic() - started, f"failed to start {argv[0]}: {exc}")
    except OSError as exc:
        if cwd is not None and not Path(cwd).is_dir():
            # Windows reports a missing working directory as a generic OSError
            # (WinError 267), not the FileNotFoundError handled above.
            return _early_failure(
                argv, time.monotonic() - started, f"working directory not found: {cwd}"
            )
        # The path is named explicitly rather than trusted to `exc`'s own
        # string form: verified on Windows, `OSError.filename` is None and
        # `str(exc)` omits the path entirely for this failure (e.g. WinError
        # 193, "%1 is not a valid Win32 application") -- unlike POSIX, where
        # Popen sets `.filename` and it appears in `str(exc)` on its own.
        return _early_failure(
            argv,
            time.monotonic() - started,
            f"failed to start {argv[0]}: {exc}",
            deterministic=DETERMINISTIC_ARGV_LIMIT if _argv_too_long(exc) else None,
        )

    # start_new_session=True runs setsid() in the child before exec, which
    # makes it both a new session leader and a new process group leader --
    # its pgid is therefore always its own pid. Capturing that now means
    # later cleanup never has to call os.getpgid() on a pid that may
    # already have been reaped (and, at least in principle, recycled). Has
    # no effect on Windows (verified: accepted there as a harmless no-op),
    # which uses a Job Object instead -- see the `sys.platform == "win32"`
    # branch below.
    pgid = process.pid
    job: int | None = None
    if sys.platform == "win32":
        # The whole Popen-to-resume window is one try/except BaseException,
        # not just OSError: a second code review found that catching only
        # OSError (the first review's own fix) still let anything else --
        # MemoryError allocating the ctypes structures, a KeyboardInterrupt
        # delivered on the main thread, a future refactor raising something
        # unrelated -- escape with `process` created but never resumed. It
        # has run no code of its own, so it consumes no CPU and does not
        # look like a runaway; it simply sits suspended, holding three pipe
        # handles and (if assignment succeeded) a Job Object membership,
        # until the machine is rebooted. This handler cleans up for any
        # exception and only degrades to an ordinary SpawnResult for the
        # specific, anticipated OSError case; anything else re-raises,
        # matching this function's existing exception-safety contract (see
        # the module docstring) rather than mislabeling a genuinely
        # unexpected failure as a mundane "resume failed".
        try:
            try:
                job = wingroup.create_job()
                wingroup.assign(job, process.pid)
            except OSError:
                # Job Object setup failed for a reason nobody chose. Falls
                # back to `wingroup.taskkill_tree` on this one process at
                # cleanup time (see `_reap_and_drain`) rather than losing
                # group tracking silently.
                if job is not None:
                    wingroup.close(job)
                job = None
            # Resume only after assignment has been attempted, successfully
            # or not: `process` was created with CREATE_SUSPENDED and has
            # run no code of its own yet, so nothing it might spawn can
            # exist -- see wingroup.py's module docstring. Unconditional: a
            # friend whose Job Object setup failed must still run, or it
            # would simply hang forever, suspended, instead of degrading to
            # the taskkill-based fallback in `_reap_and_drain`.
            wingroup.resume(process.pid)
        except BaseException as exc:
            # A leaked-orphan signal, not a discarded one: an earlier fix
            # for this same window called terminate()/taskkill_tree() for
            # effect only and always reported orphans_suspected=False,
            # which a code review caught -- a process this cleanup could not
            # actually kill was reported as a clean sweep, the one thing
            # this signal exists to never do.
            leaked = (
                wingroup.terminate(job, grace_seconds=KILL_GRACE_SECONDS)
                if job is not None
                else wingroup.taskkill_tree(process.pid, timeout=KILL_GRACE_SECONDS)
            )
            if job is not None:
                wingroup.close(job)
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(timeout=KILL_GRACE_SECONDS)
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream is not None:
                    stream.close()
            if not isinstance(exc, OSError):
                raise
            return _early_failure(
                argv,
                time.monotonic() - started,
                f"failed to resume suspended process: {exc}",
                orphans_suspected=leaked,
            )

    return _LaunchedProcess(process=process, pgid=pgid, job=job)


def _build_io_pumps(
    process: subprocess.Popen[bytes],
    stdin_text: str | None,
    max_output_bytes: int,
) -> _PumpState:
    """Create the background stdin/stdout/stderr pump threads and shared state."""
    stdout_chunks: list[str] = []
    stderr_chunks: list[str] = []
    stdout_overflow = threading.Event()
    stderr_overflow = threading.Event()
    stdout_failed = threading.Event()
    stderr_failed = threading.Event()
    stop_event = threading.Event()
    stdin_thread = threading.Thread(
        target=_pump_stdin, args=(process, stdin_text, stop_event), daemon=True, name="stdin"
    )
    stdout_thread = threading.Thread(
        target=_pump_output,
        args=(
            process.stdout,
            stdout_chunks,
            stop_event,
            max_output_bytes,
            stdout_overflow,
            stdout_failed,
        ),
        daemon=True,
        name="stdout",
    )
    stderr_thread = threading.Thread(
        target=_pump_output,
        args=(
            process.stderr,
            stderr_chunks,
            stop_event,
            max_output_bytes,
            stderr_overflow,
            stderr_failed,
        ),
        daemon=True,
        name="stderr",
    )
    return _PumpState(
        stdout_chunks=stdout_chunks,
        stderr_chunks=stderr_chunks,
        stdout_overflow=stdout_overflow,
        stderr_overflow=stderr_overflow,
        stdout_failed=stdout_failed,
        stderr_failed=stderr_failed,
        stop_event=stop_event,
        threads=(stdin_thread, stdout_thread, stderr_thread),
        started_threads=[],
    )


def _start_io_pumps(pumps: _PumpState) -> None:
    """Start each pump thread and record it immediately so partial starts drain."""
    for thread in pumps.threads:
        thread.start()
        pumps.started_threads.append(thread)


def _monitor_child(
    process: subprocess.Popen[bytes],
    started: float,
    timeout_s: int,
    abort_event: threading.Event | None,
    envelope: Envelope | None,
    stdout_chunks: list[str],
    stdout_overflow: threading.Event,
) -> _MonitorOutcome:
    """Poll the running child until exit, timeout, abort, overflow, or full answer."""
    # Hoisted out of the loop. An envelope that cannot answer "has it
    # finished?" must not reach the guard below: `_buffer_looks_finished`
    # is TRUE on almost every NDJSON poll, since each line ends with
    # `}`, so the whole buffer would be joined ~20 times a second to
    # answer a question the envelope kind had already settled.
    #
    # An ndjson envelope qualifies only once it declares the event that
    # ends its stream. Then the check is real and cheap: only the last
    # line is parsed.
    early_envelope = (
        envelope
        if envelope is not None
        and (
            envelope.kind == "json_path" or (envelope.kind == "ndjson" and envelope.terminal_event)
        )
        else None
    )

    deadline = started + timeout_s
    timed_out = False
    aborted = False
    answered = False
    while not _child_exited(process):
        if time.monotonic() >= deadline:
            timed_out = True
            break
        if abort_event is not None and abort_event.is_set():
            aborted = True
            break
        if stdout_overflow.is_set():
            # Only stdout ends the wait. A friend flooding stderr is
            # noisy, not unanswerable.
            break
        if (
            early_envelope is not None
            and _buffer_looks_finished(stdout_chunks)
            and answer_is_complete("".join(stdout_chunks), early_envelope)
        ):
            answered = True
            break
        time.sleep(_POLL_INTERVAL_S)
    return _MonitorOutcome(timed_out=timed_out, aborted=aborted, answered=answered)


def _reap_and_drain(
    launched: _LaunchedProcess,
    pumps: _PumpState,
    argv: list[str],
) -> _ReapOutcome:
    """Sweep the child's process group/job and drain all started pump threads."""
    # Whether the friend finished on its own, ran long, or the try block
    # raised, sweep its process group. On a timeout this is the kill
    # that hazard #1 exists for. On a clean exit it is just as
    # necessary: a friend can exit 0 while a descendant it spawned (and
    # never waited on) is still alive in the same group -- left alone,
    # that descendant would keep making network calls or writing files
    # after this round has already been decided. This is also what
    # unblocks the output-pump threads when a descendant was holding a
    # pipe open: killing the group closes its copy of the fd.
    process = launched.process
    orphans_suspected = False
    killed_by_runner = False
    if sys.platform == "win32":
        # Captured before either cleanup path runs: whether OUR kill is
        # what stops this process, as opposed to a friend that had
        # already exited (with its own real exit code) before cleanup
        # ever got here. A code review found the taskkill fallback
        # could not tell these apart any other way -- it does not let
        # this process choose the resulting exit code, so a friend that
        # answered and was then killed via taskkill looked identical to
        # one that answered and then genuinely failed with exit 1,
        # discarding an already-normalized answer as `failed: exit 1`.
        killed_by_runner = process.poll() is None
        if launched.job is not None:
            orphans_suspected = wingroup.terminate(
                launched.job,
                WINDOWS_KILLED_AFTER_ANSWER_EXIT_CODE,
                grace_seconds=KILL_GRACE_SECONDS,
            )
            wingroup.close(launched.job)
        else:
            # Job Object setup failed at spawn time; fall back to
            # killing just this process's own tree rather than losing
            # cleanup entirely.
            orphans_suspected = wingroup.taskkill_tree(process.pid, timeout=KILL_GRACE_SECONDS)
        # TerminateJobObject/taskkill change what GetExitCodeProcess
        # reports, but Python's Popen only queries that when told to:
        # unlike POSIX's `_reap_after_signal`, nothing above this point
        # calls wait()/poll() after the kill, so `process.returncode`
        # would otherwise stay None forever -- verified live: a friend
        # correctly stopped after answering was reported as "exit None"
        # and treated as a failure.
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=KILL_GRACE_SECONDS)
        if process.returncode is None:
            # The wait above timed out: this process's own rundown
            # (closing handles, unloading DLLs) outlived KILL_GRACE_
            # SECONDS -- a stalled network share or AV filter driver can
            # do this even though TerminateJobObject already initiated
            # termination. Recorded as its own suspected-orphan signal,
            # independent of wingroup.terminate()'s membership check
            # above; `killed_after_answering` in `_assemble_result` treats
            # it the same as the ordinary sentinel so an answer this runner
            # deliberately stopped is never reported as "exit None"
            # merely because rundown was slow.
            orphans_suspected = True
    else:
        # The same question as the Windows branch above, for the same
        # reason: a CLI that traps the SIGTERM sent below and exits 143,
        # 130 or 1 chooses an exit status that is our signal's doing, not
        # its verdict. poll() also reaps a friend that already exited on
        # its own, so that friend keeps its real code. One window stays
        # open: a friend that exits on its own between this poll() and the
        # group signal below is counted as stopped by the runner. POSIX has
        # no atomic "signal only if still running" (a zombie accepts the
        # signal), so it is bounded rather than closed; it can only matter
        # for a friend whose answer was already complete and validated.
        killed_by_runner = process.poll() is None
        orphans_suspected = _terminate_group(process, launched.pgid)
        if process.returncode is None:
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(timeout=KILL_GRACE_SECONDS)
            if process.returncode is None:
                orphans_suspected = True

    for thread in pumps.started_threads:
        thread.join(timeout=_DRAIN_JOIN_S)
    # A pump thread still alive here, well after the group sweep above
    # has finished, has nothing left it could still be legitimately
    # waiting for -- every process we can reach is dead. It being
    # blocked anyway is itself the evidence: something still holds this
    # pipe's write end open. That is deliberately used as a second,
    # independent source for orphans_suspected, not just the group/job
    # membership check above. A descendant that calls os.setsid() (see
    # test_setsid_escapee_is_not_reaped) leaves the *original* process
    # group by definition, so pgid membership can never observe it --
    # the pipe it forgot to close is the only externally visible trace
    # of it this process has.
    # stdin counts too. It was excluded, so a descendant holding fd 0
    # open without reading it -- while stdout and stderr reached EOF,
    # the shape of a daemon started with its output redirected --
    # produced a stdin pump that was detected (it warns, below) and then
    # never asked to stop. Its non-blocking write loop polls a
    # stop_event nobody set, so the thread and the artifact-sized prompt
    # it pins leaked for the life of the process. It is the same
    # evidence of a surviving descendant as the other two: a setsid()
    # escapee cannot be seen by the pgid check, and the pipe it forgot
    # to close is the only trace left.
    if any(thread.is_alive() for thread in pumps.started_threads):
        orphans_suspected = True
        pumps.stop_event.set()
        for thread in pumps.started_threads:
            thread.join(timeout=_DRAIN_JOIN_S + 2 * _POLL_INTERVAL_S)
    for thread in pumps.started_threads:
        if thread.is_alive():
            # Should not happen given the design above (a selector-
            # polled non-blocking read always returns to check
            # stop_event within _POLL_INTERVAL_S) -- recorded rather
            # than left to leak silently if it ever does.
            warnings.warn(
                f"spawn: {thread.name} pump thread for {argv!r} did not exit",
                RuntimeWarning,
                stacklevel=3,
            )
    return _ReapOutcome(
        orphans_suspected=orphans_suspected,
        killed_by_runner=killed_by_runner,
    )


def _assemble_result(
    argv: list[str],
    process: subprocess.Popen[bytes],
    pumps: _PumpState,
    monitor: _MonitorOutcome,
    reap: _ReapOutcome,
    started: float,
    *,
    envelope: Envelope | None,
    structured_output: bool,
    contract: PayloadContract,
    max_output_bytes: int,
) -> SpawnResult:
    """Finalize captured streams, enforce truncation/timeout rules, and normalize."""
    stdout = "".join(pumps.stdout_chunks)
    stderr = "".join(pumps.stderr_chunks)
    # The joined string and the chunk list hold the same bytes twice, and the
    # lists are dead from here on. Dropping them halves peak footprint at the
    # exact moment it is highest -- which matters most for the flooding friend
    # this ceiling exists for.
    pumps.stdout_chunks.clear()
    pumps.stderr_chunks.clear()
    duration = time.monotonic() - started

    # Output that hit the ceiling is truncated, so it is not a candidate for
    # repair -- the same rule a timeout already follows, and for the same
    # reason: a partial answer that happens to parse would be reported as a
    # whole one. Checked before `timed_out` because a flooding friend often
    # trips both, and the ceiling is the more specific diagnosis.
    # Only a STDOUT overflow discards the answer. One event used to be
    # shared by both pumps, so a friend that answered correctly on stdout and
    # merely chattered on stderr had its valid answer thrown away unparsed --
    # nothing reads stderr for content, so its truncation cannot make the
    # answer wrong. A stderr overflow is recorded and the answer still goes
    # through normalize() below.
    # A stdout pipe that failed mid-stream is truncated for a reason nobody
    # chose, which is exactly the condition the ceiling and the timeout both
    # refuse to parse. Checked with overflow, before any parsing.
    if pumps.stdout_failed.is_set():
        return SpawnResult(
            argv,
            process.returncode,
            stdout,
            stderr,
            duration,
            monitor.timed_out,
            NormalizeResult(None, ["stdout stream failed before it ended"], False),
            "stdout stream failed",
            reap.orphans_suspected,
            stopped_after_answer=monitor.answered,
            output_truncated=True,
        )
    if pumps.stdout_overflow.is_set():
        return SpawnResult(
            argv,
            process.returncode,
            stdout,
            stderr,
            duration,
            monitor.timed_out,
            NormalizeResult(None, ["stdout exceeded the byte ceiling"], False),
            f"stdout exceeded {max_output_bytes} bytes",
            reap.orphans_suspected,
            stopped_after_answer=monitor.answered,
            output_truncated=True,
        )
    # Timeout wins over parsing: truncated output from a killed process is
    # not a candidate for repair, it is simply a failed round.
    if monitor.timed_out:
        return SpawnResult(
            argv,
            process.returncode,
            stdout,
            stderr,
            duration,
            True,
            NormalizeResult(None, ["killed on timeout"], False),
            "timeout",
            reap.orphans_suspected,
            stopped_after_answer=monitor.answered,
        )
    # An abort is not a timeout (timed_out stays False -- nothing here
    # timed out on its own) and, like a timeout, its output is never a
    # candidate for repair: the process was killed mid-run by request, not
    # because it finished and produced something unusable.
    if monitor.aborted:
        return SpawnResult(
            argv,
            process.returncode,
            stdout,
            stderr,
            duration,
            False,
            NormalizeResult(None, ["aborted"], False),
            "aborted",
            reap.orphans_suspected,
            stopped_after_answer=monitor.answered,
        )

    result = normalize(
        stdout, envelope=envelope, structured_output=structured_output, contract=contract
    )
    failure_reason = None
    # A friend we stopped ourselves cannot be judged by its exit code: the
    # code IS our signal. `answered` means the wait loop broke because the
    # answer was already complete, and the group sweep in `_reap_and_drain`
    # then killed a still-running process -- so the resulting code (-15, or
    # 143/130/1 from a CLI that handles SIGTERM) is this module's own doing,
    # not the friend's verdict. Reporting it as `exit -15` discarded a
    # payload that had already normalized successfully, turning agy's
    # answer-then-hang path from a slow success into a fast failure.
    # Restricted to `killed_by_runner` on purpose: a friend that exited
    # nonzero ON ITS OWN before cleanup began is still a failure, and that
    # is a real exit status rather than a signal we sent.
    #
    # Windows has no negative-return-code-means-signalled convention. Its
    # primary signal is `killed_by_runner`, captured in `_reap_and_drain`
    # from whether the process was still running the moment cleanup
    # began: a friend that answered and was then killed via the taskkill
    # fallback does not let this process choose the resulting exit code (it
    # is whatever taskkill produces, commonly 1), so a code review found the
    # exit-code-only version of this check could not tell that case apart
    # from a friend that answered and then genuinely failed with exit 1 --
    # discarding an already-normalized answer as a false failure. The
    # sentinel/None check is kept as a second, independent signal: a friend
    # that had already exited on its own in the same instant keeps ITS code
    # (termination of an empty job changes nothing for it to report), and
    # `returncode is None` covers the post-termination process.wait() in
    # `_reap_and_drain` itself timing out on a rundown slower than
    # KILL_GRACE_SECONDS, which used to leave returncode None forever and
    # report a validly-answered friend as `failed: exit None` -- the exact
    # regression this sentinel exists to prevent. orphans_suspected is
    # already set above for that case, so it is not reported as a silent
    # success either.
    if _WINDOWS:
        killed_after_answering = monitor.answered and (
            reap.killed_by_runner
            or process.returncode in (None, WINDOWS_KILLED_AFTER_ANSWER_EXIT_CODE)
        )
    else:
        # Any status at all once the runner initiated the stop: a CLI that
        # handles SIGTERM exits with a code of its choosing rather than a
        # negative one. A friend that exited nonzero before cleanup began
        # is still judged by its own code (see the one race window noted
        # in `_reap_and_drain`).
        killed_after_answering = monitor.answered and reap.killed_by_runner
    if process.returncode != 0 and not killed_after_answering:
        failure_reason = f"exit {process.returncode}"
    elif not result.succeeded:
        failure_reason = "; ".join(result.errors) or "unusable output"
    # Only on the failure path: envelope_error must never turn a working
    # answer into a failure.
    provider_error = (
        envelope_error(stdout, envelope)
        if failure_reason is not None and envelope is not None
        else None
    )
    deterministic = None
    overflow = (
        context_overflow(stdout, envelope)
        if failure_reason is not None and envelope is not None
        else None
    )
    if overflow is not None:
        # Issue #11: the CLI said the prompt did not fit, so say that, not the
        # normalizer's account of a stream with no answer in it.
        failure_reason = overflow_reason(overflow)
        deterministic = DETERMINISTIC_CONTEXT_OVERFLOW
    return SpawnResult(
        argv,
        process.returncode,
        stdout,
        stderr,
        duration,
        False,
        result,
        failure_reason,
        reap.orphans_suspected,
        stopped_after_answer=monitor.answered,
        provider_error=provider_error,
        output_truncated=pumps.stderr_overflow.is_set() or pumps.stderr_failed.is_set(),
        deterministic=deterministic,
    )


def run_process(
    argv: list[str],
    stdin_text: str | None,
    timeout_s: int,
    cwd: Path,
    abort_event: threading.Event | None = None,
    envelope: Envelope | None = None,
    structured_output: bool = False,
    contract: PayloadContract = CLAIM_CONTRACT,
    env: dict[str, str] | None = None,
    max_output_bytes: int = MAX_OUTPUT_BYTES,
) -> SpawnResult:
    """Run one friend; see the module docstring for the process-group and
    pump-thread hazards this guards against.

    `abort_event`, if given, is polled on the same cadence as the timeout
    deadline (every `_POLL_INTERVAL_S`). Setting it from another thread --
    e.g. a signal handler reacting to Ctrl-C or SIGTERM -- terminates this
    process's group through the exact same path a timeout already uses and
    returns promptly with `failure_reason="aborted"`, rather than this call
    blocking for the rest of `timeout_s` regardless of what the caller
    wants. Default `None` means this call behaves exactly as before: no new
    exit condition is checked, so every existing caller and test is
    unaffected.

    `envelope`/`structured_output`/`contract` are passed straight through
    to normalize() -- see its docstring. The defaults (None/False/claims)
    reproduce exactly the prior behavior for every existing caller;
    `contract` is what a cross-examination round overrides so a judge's
    output is read against the verdict schema rather than the claim one.

    Popen() can fail for reasons beyond a missing or non-executable binary:
    `Argument list too long` (E2BIG, when a friend's prompt landed in a
    single argv element and exceeded the kernel's per-argument limit) or
    `Exec format error` (ENOEXEC, a corrupt or non-executable-format file
    that nonetheless has the execute bit set) are both plain OSError, not
    FileNotFoundError/PermissionError. This function's contract is "return a
    SpawnResult naming the cause," full stop -- catching only the two
    specific subclasses let every other OSError escape Popen() and propagate
    out of the worker thread that calls this (see cli.py's dispatch wrapper
    for the second half of that fix: even if something here still slipped
    through, one friend's exception must never end the whole run).
    """
    started = time.monotonic()
    launched = _launch_child(argv, cwd, env, started)
    if isinstance(launched, SpawnResult):
        return launched

    pumps = _build_io_pumps(launched.process, stdin_text, max_output_bytes)
    # Everything from starting the pump threads through the wait loop is
    # wrapped in try/finally: a pump thread failing to start (RuntimeError:
    # can't start new thread) or an exception raised while inspecting a
    # malformed envelope inside the poll loop must still reach the group/job
    # sweep in `_reap_and_drain`. Before this was wrapped, either escaped
    # run_process with the friend's whole process tree (and, on Windows, its
    # Job Object handle) never terminated or closed -- KILL_ON_JOB_CLOSE
    # cannot fire on a handle nothing ever closes.
    try:
        _start_io_pumps(pumps)
        monitor = _monitor_child(
            launched.process,
            started,
            timeout_s,
            abort_event,
            envelope,
            pumps.stdout_chunks,
            pumps.stdout_overflow,
        )
    finally:
        reap = _reap_and_drain(launched, pumps, argv)

    return _assemble_result(
        argv,
        launched.process,
        pumps,
        monitor,
        reap,
        started,
        envelope=envelope,
        structured_output=structured_output,
        contract=contract,
        max_output_bytes=max_output_bytes,
    )
