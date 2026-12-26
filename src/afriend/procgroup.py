"""Reaping a friend's whole process group.

Agent CLIs spawn descendants -- MCP servers, shells, language servers -- so
killing only the parent leaves them running, making network calls and writing
files after the round has been marked incomplete. Hence process groups:
SIGTERM to the group, a grace period, then SIGKILL to the group.

A descendant that leaves the group entirely (its own `os.setsid()`, see
`test_setsid_escapee_is_not_reaped`) cannot be reached by any of this. That is
a real, accepted limitation rather than a bug: pgid membership is the only
handle these functions have.

Split out of spawn.py, which had grown past the then-current line cap.
"""

import contextlib
import os
import signal
import subprocess
import time

# Wait windows for group escalation: this long for the group to exit after
# SIGTERM, then (if anything is still alive) this long for it to actually
# disappear after SIGKILL. SIGKILL cannot be blocked or ignored, so anything
# still a *member* of the group cannot survive it.
GRACE_SECONDS = 10
KILL_GRACE_SECONDS = 5
_POLL_INTERVAL_S = 0.05

# What one killpg attempt did. EPERM and ESRCH mean opposite things and must
# not be collapsed into a single bool: "nothing has that pgid" is a clean
# no-op, while "the kernel refused" means the group was never reaped and an
# orphan is exactly what should be suspected.
SENT = "sent"
GONE = "gone"
DENIED = "denied"


def _signal_group(pgid: int, sig: int) -> str:
    """Send sig to every process in pgid; report SENT, GONE or DENIED.

    This returned a bool and caught only ProcessLookupError, so a
    PermissionError from killpg propagated out of `_terminate_group` and out
    of `run_process` itself -- killing the round rather than the process, and
    in the reported case discarding an answer that had already been written
    and parsed. Observed as `PermissionError: [Errno 1] Operation not
    permitted`.

    EPERM is not "already gone": something holds that pgid and the kernel
    refused us. Returning GONE for it would claim a cleanup that never
    happened, which is the one thing the orphan reporting must not do.
    `_group_alive` already drew this distinction correctly -- it treats EPERM
    as alive -- so only this function was wrong.
    """
    try:
        os.killpg(pgid, sig)
        return SENT
    except ProcessLookupError:
        return GONE
    except PermissionError:
        return DENIED


def _group_alive(pgid: int) -> bool:
    """Best-effort membership check via the null signal: it does nothing to
    the target but still requires the kernel to confirm something with that
    pgid exists. A zombie member still counts as "alive" here -- it only
    disappears once its actual parent (or, once orphaned, the OS's reaper)
    calls wait() on it, which is exactly the condition callers are polling
    for."""
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _reap_direct_child(process: subprocess.Popen[bytes]) -> bool:
    """Ensure our direct child is killed and reaped when group signaling did not do so."""
    if process.poll() is not None:
        return False
    with contextlib.suppress(OSError):
        process.kill()
    try:
        process.wait(timeout=KILL_GRACE_SECONDS)
        return False
    except subprocess.TimeoutExpired:
        return True


def _reap_after_signal(process: subprocess.Popen[bytes], pgid: int, grace_seconds: float) -> None:
    """Wait up to grace_seconds for the group to empty out.

    Two different things need to happen here, not one. `process` is *our*
    direct child: the kernel keeps it as a zombie until we call wait() on it
    ourselves -- polling `_group_alive` alone would spin for the full grace
    window every time, since the kernel never stops reporting a zombie we
    haven't reaped. Other descendants are not our children (they may even be
    reparented to the OS's reaper after their own parent dies); we cannot
    wait() on those, only poll for them to vanish once whichever process is
    responsible for them reaps them.
    """
    deadline = time.monotonic() + grace_seconds
    remaining = max(0.0, deadline - time.monotonic())
    with contextlib.suppress(subprocess.TimeoutExpired):
        process.wait(timeout=remaining)
    while time.monotonic() < deadline and _group_alive(pgid):
        time.sleep(_POLL_INTERVAL_S)


def _survived_refusal(process: subprocess.Popen[bytes], pgid: int) -> bool:
    """Whether a group that refused our signal (DENIED) is still there after
    the kill grace.

    A refusal alone does not prove a survivor: macOS returns EPERM while a
    group's last member is still exiting. Escalating would only be refused
    again, so kill and reap our direct child, then watch the group.
    """
    child_stuck = _reap_direct_child(process)
    _reap_after_signal(process, pgid, KILL_GRACE_SECONDS)
    return _group_alive(pgid) or child_stuck


def _terminate_group(process: subprocess.Popen[bytes], pgid: int) -> bool:
    """Escalate SIGTERM -> grace period -> SIGKILL against the whole process
    group. Called both after a timeout and after every ordinary completion
    (see `run_process`): a friend that exits 0 can still leave a descendant
    alive in its group, and that descendant deserves the same cleanup a
    timed-out one gets. When nothing is left in the group, the first
    `_signal_group` call returns False immediately and this is a no-op --
    the common case (a friend with no children) pays for one syscall, not a
    wait.

    Returns True if the group still has a member after the full escalation.
    SIGKILL cannot be blocked or ignored, so this should be False in
    practice every time -- anything actually still a *member* of the group
    at that point cannot survive it. It is kept as a defensive, independent
    signal into run_process's orphans_suspected anyway, in case a future
    platform or edge case breaks that assumption.

    Note what this does *not* catch: a descendant that calls its own
    os.setsid() leaves this group entirely, by definition, the moment it
    does so (see test_setsid_escapee_is_not_reaped) -- pgid membership can
    never observe it, before or after this runs. run_process detects that
    case separately, from whether the stdout/stderr pump threads reach
    natural EOF once this sweep is done.
    """
    first = _signal_group(pgid, signal.SIGTERM)
    if first == GONE:
        return _reap_direct_child(process)
    if first == DENIED:
        return _survived_refusal(process, pgid)
    _reap_after_signal(process, pgid, GRACE_SECONDS)
    if not _group_alive(pgid):
        return _reap_direct_child(process)
    second = _signal_group(pgid, signal.SIGKILL)
    if second == GONE:
        return _reap_direct_child(process)
    if second == DENIED:
        return _survived_refusal(process, pgid)
    _reap_after_signal(process, pgid, KILL_GRACE_SECONDS)
    still_alive = _group_alive(pgid)
    child_stuck = _reap_direct_child(process)
    return still_alive or child_stuck
