"""Every git call made around a round is bounded and abortable.

A stuck `git` (a stalled network filesystem, a wedged child) used to block
`dispatch_round` before the pool existed, where SIGTERM only sets an event
nobody was polling and `--max-wall-clock` was never consulted.
"""

import contextlib
import os
from pathlib import Path
import threading
import time
from types import SimpleNamespace

import pytest

from afriend import gitproc, isolation
from afriend.errors import AfError

pytestmark = pytest.mark.posix_only(reason="fake git is a POSIX shell script")


def _hanging_git(tmp_path: Path, monkeypatch) -> Path:
    """A `git` that records its own pid and a grandchild's, then waits forever."""
    piddir = tmp_path / "pids"
    piddir.mkdir()
    script = tmp_path / "bin" / "git"
    script.parent.mkdir()
    script.write_text(
        "#!/bin/sh\n"
        f'echo $$ > "{piddir}/git.pid"\n'
        f'echo "$@" > "{piddir}/argv"\n'
        "sleep 1000 &\n"
        f'echo $! > "{piddir}/child.pid"\n'
        "wait\n",
        encoding="utf-8",
    )
    script.chmod(0o755)
    monkeypatch.setattr(gitproc.execresolve, "git_executable", lambda: str(script))
    return piddir


def _hanging(piddir: Path) -> bool:
    """Whether the fake git has written its last file, `child.pid`."""
    with contextlib.suppress(OSError):
        return bool((piddir / "child.pid").read_text().strip())
    return False


# A fixed 0.3s timer used to race the script's own startup. On a loaded
# runner the kill could land before the script wrote its pids, so the test
# failed without having checked the reaping. Both helpers below act only once
# git and its child are running. The cap turns a script that never starts into
# a failure instead of a hang.
_START_CAP_S = 30


def _abort_once_hanging(piddir: Path, abort: threading.Event) -> list[float]:
    """Set `abort` once git hangs; the list receives the time it was set."""
    fired: list[float] = []

    def watch() -> None:
        deadline = time.monotonic() + _START_CAP_S
        while time.monotonic() < deadline and not _hanging(piddir):
            time.sleep(0.02)
        fired.append(time.monotonic())
        abort.set()

    threading.Thread(target=watch, daemon=True).start()
    return fired


def _expire_once_hanging(piddir: Path, monkeypatch) -> list[float]:
    """Make gitproc's clock pass any deadline while git hangs.

    Every read jumps further than the last. git can already be hanging when
    `run_git` computes its deadline, and a fixed jump would move that deadline
    too, leaving the full limit to pass in real time. The list receives the
    real time of each such read.
    """
    expired: list[float] = []

    def monotonic() -> float:
        now = time.monotonic()
        if not _hanging(piddir):
            return now
        expired.append(now)
        return now + 2 * _START_CAP_S * len(expired)

    monkeypatch.setattr(gitproc, "time", SimpleNamespace(monotonic=monotonic))
    return expired


def _wait_for(path: Path) -> int:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if path.is_file() and path.read_text().strip():
            return int(path.read_text())
        time.sleep(0.02)
    raise AssertionError(f"{path} never written")


def _gone(pid: int) -> bool:
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        # A reaped-by-init orphan disappears shortly; a zombie of ours would
        # never, so give it a bounded moment.
        time.sleep(0.05)
    return False


def _assert_no_children(piddir: Path) -> None:
    for name in ("git.pid", "child.pid"):
        pid = _wait_for(piddir / name)
        assert _gone(pid), f"{name} ({pid}) survived"


def test_a_hung_git_times_out_and_leaves_no_process(tmp_path, monkeypatch):
    piddir = _hanging_git(tmp_path, monkeypatch)
    expired = _expire_once_hanging(piddir, monkeypatch)
    with pytest.raises(AfError, match="timed out"):
        gitproc.run_git(tmp_path, "status", timeout_s=_START_CAP_S)
    assert time.monotonic() - expired[0] < 5
    _assert_no_children(piddir)


def test_a_hung_git_stops_promptly_when_the_run_is_aborted(tmp_path, monkeypatch):
    piddir = _hanging_git(tmp_path, monkeypatch)
    abort = threading.Event()
    fired = _abort_once_hanging(piddir, abort)
    with pytest.raises(AfError, match="aborted"):
        gitproc.run_git(tmp_path, "status", timeout_s=2 * _START_CAP_S, abort_event=abort)
    assert time.monotonic() - fired[0] < 10
    _assert_no_children(piddir)


def test_every_isolation_entry_point_goes_through_the_bounded_helper(tmp_path, monkeypatch):
    piddir = _hanging_git(tmp_path, monkeypatch)
    _expire_once_hanging(piddir, monkeypatch)
    monkeypatch.setattr(gitproc, "DEFAULT_GIT_TIMEOUT_S", _START_CAP_S)
    monkeypatch.setattr(gitproc, "SETUP_GIT_TIMEOUT_S", _START_CAP_S)
    calls = [
        lambda: isolation._git(tmp_path, "status"),
        lambda: isolation._require_repo_root(tmp_path),
        lambda: isolation._resolve_head(tmp_path),
        lambda: isolation.snapshot_commit(tmp_path),
        lambda: isolation.add_worktree(tmp_path, "a" * 40, tmp_path / "wt"),
        lambda: isolation.remove_worktree(tmp_path, tmp_path / "wt"),
    ]
    for call in calls:
        for stale in piddir.iterdir():
            stale.unlink()
        with pytest.raises(AfError, match="timed out"):
            call()
        argv = (piddir / "argv").read_text()
        for flag in isolation.SAFE_GIT_CONFIG:
            assert flag in argv
        _assert_no_children(piddir)


def test_add_worktree_honours_abort(tmp_path, monkeypatch):
    _hanging_git(tmp_path, monkeypatch)
    abort = threading.Event()
    abort.set()
    started = time.monotonic()
    with pytest.raises(AfError, match="aborted"):
        isolation.add_worktree(tmp_path, "a" * 40, tmp_path / "wt", abort_event=abort, timeout_s=60)
    assert time.monotonic() - started < 10


def test_round_setup_deadline_respects_the_round_budget():
    assert gitproc.round_setup_deadline(None).total_s == gitproc.SETUP_GIT_TIMEOUT_S
    assert gitproc.round_setup_deadline(9000).total_s == gitproc.SETUP_GIT_TIMEOUT_S
    assert gitproc.round_setup_deadline(7).total_s == 7
    assert gitproc.round_setup_deadline(0).total_s == 1


def test_a_spent_setup_deadline_starts_no_more_git():
    deadline = gitproc.SetupDeadline(1)
    deadline._end = time.monotonic() - 1
    with pytest.raises(AfError, match="git setup timed out"):
        deadline.left()


def _slow_git(tmp_path: Path, monkeypatch, delay: float) -> Path:
    """A `git` that answers every call with the repo path after `delay`s."""
    calls = tmp_path / "calls"
    script = tmp_path / "bin" / "git"
    script.parent.mkdir()
    script.write_text(
        f'#!/bin/sh\necho x >> "{calls}"\nsleep {delay}\necho "{tmp_path.resolve()}"\n',
        encoding="utf-8",
    )
    script.chmod(0o755)
    monkeypatch.setattr(gitproc.execresolve, "git_executable", lambda: str(script))
    return calls


def test_the_snapshot_sequence_shares_one_deadline(tmp_path, monkeypatch):
    """Each git call used to get the whole budget afresh, so seven calls
    could take seven times the ceiling."""
    calls = _slow_git(tmp_path, monkeypatch, 0.6)
    started = time.monotonic()
    with pytest.raises(AfError, match="timed out"):
        isolation.snapshot_commit_with_base(tmp_path, 1.5)
    assert time.monotonic() - started < 3
    assert len(calls.read_text().split()) < 5


def test_snapshot_creation_honours_abort(tmp_path, monkeypatch):
    _hanging_git(tmp_path, monkeypatch)
    abort = threading.Event()
    threading.Timer(0.3, abort.set).start()
    started = time.monotonic()
    with pytest.raises(AfError, match="aborted"):
        isolation.snapshot_commit_with_base(tmp_path, 60, abort_event=abort)
    assert time.monotonic() - started < 10
