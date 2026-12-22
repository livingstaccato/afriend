"""Run git with a deadline, an abort check, and a process group to reap.

Isolation setup and teardown call git synchronously on the main thread,
before the dispatch pool exists and after it is gone. A bare
`subprocess.run` there had no timeout: a git stuck on a stalled network
filesystem or a wedged child blocked the run indefinitely, the SIGTERM
handler only set an event nobody was polling, and `--max-wall-clock` was
never consulted. Every such call now goes through `run_git`, which polls
both a deadline and the run's abort event and, on either, reaps git's whole
process group (POSIX) or process tree (Windows) the way a friend is reaped.

The hardened config flags live here, not in isolation.py, so that the one
runner every caller shares is also the one place that prepends them.
"""

import contextlib
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

from . import childenv, execresolve
from .errors import AfError

# Suppress post-checkout hooks on worktree add. Hooks are not transferred by
# git clone, so this is defense in depth rather than a live hole -- but a
# committed .husky/ plus a previously configured core.hooksPath would
# otherwise execute repository-controlled code on every run.
_DEVNULL_HOOKS = "NUL" if sys.platform == "win32" else "/dev/null"
NO_HOOKS = ["-c", f"core.hooksPath={_DEVNULL_HOOKS}"]

# Hardened config flags prepended to every git invocation on untrusted repos:
# disable hooks, fsmonitor daemons, ext:: transport helpers, and clean/smudge
# filters so inspecting or snapshotting a checkout cannot execute repo code.
SAFE_GIT_CONFIG = [
    *NO_HOOKS,
    "-c",
    "core.fsmonitor=false",
    "-c",
    "protocol.ext.allow=never",
    "-c",
    "filter.lfs.smudge=",
    "-c",
    "filter.lfs.clean=",
    "-c",
    "filter.lfs.process=",
]

# Generous for any single local git operation; short enough that a wedged
# git cannot outlive an operator's patience by much. Teardown (`worktree
# remove`) gets this per worktree whatever the friends' budget was.
DEFAULT_GIT_TIMEOUT_S = 120.0
# One whole setup sequence -- the snapshot (rev-parse, config, read-tree,
# `add -A`, write-tree, commit-tree), or a round's `worktree add`s -- shares
# one deadline this long (see `SetupDeadline`). Larger than a single call's,
# since `add -A` into a fresh index re-hashes every file of a large checkout.
SETUP_GIT_TIMEOUT_S = 600.0
_POLL_S = 0.05

if sys.platform == "win32":
    from . import wingroup

    NEW_GROUP_FLAGS = subprocess.CREATE_NEW_PROCESS_GROUP
else:
    from .procgroup import KILL_GRACE_SECONDS, _terminate_group

    NEW_GROUP_FLAGS = 0


class SetupDeadline:
    """One deadline shared by a sequence of git calls.

    Each call is handed `left()`, so the sequence as a whole, not each call
    afresh, is bounded; once it has passed, `left()` raises instead of
    starting another git.
    """

    def __init__(self, total_s: float | None = None) -> None:
        self.total_s = SETUP_GIT_TIMEOUT_S if total_s is None else max(1.0, float(total_s))
        self._end = time.monotonic() + self.total_s

    def left(self) -> float:
        remaining = self._end - time.monotonic()
        if remaining <= 0:
            raise AfError(f"git setup timed out after {self.total_s:g}s")
        return remaining


def round_setup_deadline(budget_s: float | None) -> SetupDeadline:
    """The deadline for a round's `worktree add`s, friends running `budget_s`.

    Friend timeouts are already capped at what remains of the run's
    wall-clock ceiling (`ceilings.within_deadline`), so the largest of them
    bounds the round's git setup too, at most `SETUP_GIT_TIMEOUT_S`. It
    bounds setup only: teardown must finish even when the budget is spent.
    """
    if budget_s is None:
        return SetupDeadline()
    return SetupDeadline(min(SETUP_GIT_TIMEOUT_S, float(budget_s)))


def reap_tree(process: "subprocess.Popen[bytes] | subprocess.Popen[str]") -> None:
    """Terminate git and everything it started, then drain its pipes."""
    if sys.platform == "win32":
        wingroup.taskkill_tree(process.pid, timeout=5)
        grace = 5.0
    else:
        # SIGTERM first: git removes its own lock files on SIGTERM, which a
        # straight SIGKILL would leave behind in the operator's repository.
        _terminate_group(process, process.pid)
        grace = float(KILL_GRACE_SECONDS)
    with contextlib.suppress(subprocess.TimeoutExpired, OSError, ValueError):
        process.communicate(timeout=grace)
    for stream in (process.stdout, process.stderr):
        if stream is not None:
            with contextlib.suppress(OSError):
                stream.close()


def run_git(
    repo: Path,
    *args: str,
    env: dict[str, str] | None = None,
    timeout_s: float | None = None,
    abort_event: threading.Event | None = None,
) -> subprocess.CompletedProcess[str]:
    """`run_git_bytes`, with stdout and stderr decoded as text."""
    raw = run_git_bytes(repo, *args, env=env, timeout_s=timeout_s, abort_event=abort_event)
    return subprocess.CompletedProcess(
        raw.args,
        raw.returncode,
        raw.stdout.decode(errors="replace"),
        raw.stderr.decode(errors="replace"),
    )


def run_git_bytes(
    repo: Path,
    *args: str,
    env: dict[str, str] | None = None,
    timeout_s: float | None = None,
    abort_event: threading.Event | None = None,
) -> subprocess.CompletedProcess[bytes]:
    """Run `git <SAFE_GIT_CONFIG> <args>` in `repo`; never block forever.

    Returns the completed process whatever its exit status -- callers decide
    what a non-zero status means. Raises AfError if `timeout_s` (default
    `DEFAULT_GIT_TIMEOUT_S`) elapses or `abort_event` is set first, after
    git's whole process group has been reaped. `OSError` from starting git
    propagates unchanged, as it did from `subprocess.run`.
    """
    limit = DEFAULT_GIT_TIMEOUT_S if timeout_s is None else timeout_s
    argv = [execresolve.git_executable(), *SAFE_GIT_CONFIG, *args]
    process = subprocess.Popen(
        argv,
        cwd=str(repo),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=childenv.protect_executable_search(os.environ if env is None else env),
        start_new_session=True,
        creationflags=NEW_GROUP_FLAGS,
    )
    deadline = time.monotonic() + limit
    while True:
        wait = max(0.0, min(_POLL_S, deadline - time.monotonic()))
        try:
            stdout, stderr = process.communicate(timeout=wait)
            break
        except subprocess.TimeoutExpired:
            pass
        if abort_event is not None and abort_event.is_set():
            reason = "aborted"
        elif time.monotonic() >= deadline:
            reason = f"timed out after {limit:g}s"
        else:
            continue
        reap_tree(process)
        raise AfError(f"git {' '.join(args)} {reason}")
    return subprocess.CompletedProcess(argv, process.returncode, stdout, stderr)
