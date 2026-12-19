"""Every git call made around a round is bounded and abortable.

A stuck `git` (a stalled network filesystem, a wedged child) used to block
`dispatch_round` before the pool existed, where SIGTERM only sets an event
nobody was polling and `--max-wall-clock` was never consulted.
"""

import os
from pathlib import Path
import threading
import time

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
    started = time.monotonic()
    with pytest.raises(AfError, match="timed out"):
        gitproc.run_git(tmp_path, "status", timeout_s=0.5)
    assert time.monotonic() - started < 5
    _assert_no_children(piddir)


def test_a_hung_git_stops_promptly_when_the_run_is_aborted(tmp_path, monkeypatch):
    piddir = _hanging_git(tmp_path, monkeypatch)
    abort = threading.Event()
    threading.Timer(0.3, abort.set).start()
    started = time.monotonic()
    with pytest.raises(AfError, match="aborted"):
        gitproc.run_git(tmp_path, "status", timeout_s=60, abort_event=abort)
    assert time.monotonic() - started < 10
    _assert_no_children(piddir)


def test_every_isolation_entry_point_goes_through_the_bounded_helper(tmp_path, monkeypatch):
    piddir = _hanging_git(tmp_path, monkeypatch)
    monkeypatch.setattr(gitproc, "DEFAULT_GIT_TIMEOUT_S", 0.3)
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


def test_bounded_timeout_respects_the_round_budget():
    assert gitproc.bounded_timeout(None) == gitproc.DEFAULT_GIT_TIMEOUT_S
    assert gitproc.bounded_timeout(900) == gitproc.DEFAULT_GIT_TIMEOUT_S
    assert gitproc.bounded_timeout(7) == 7
    assert gitproc.bounded_timeout(0) == 1
