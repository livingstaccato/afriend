"""Classifying why a friend failed, and noticing when it will keep failing.

Auth gets its own failure class because auth is **deterministic**: a
friend that cannot authenticate now cannot authenticate on the next round
either. The run therefore aborts rather than "burning the remaining
rounds and iterations" -- with `--mode loop` at its defaults that is up to
five iterations of three rounds each, every one of them a dispatch that
cannot possibly succeed.

Two mechanisms here, and the difference between them matters:

**Classification is by adapter-declared marker, never by inference.**
The reason is concrete: gemini emits extension-loader errors, a
true-color warning and a ripgrep notice to stderr on *every* invocation, so
matching "auth" or "unauthorized" against stderr has a real false-positive
rate. A false auth classification is expensive -- it aborts the whole run.

The original design went one step further and forbade stderr entirely,
requiring the marker in the CLI's structured output. That was relaxed when
the first real capture arrived and lived nowhere else: agy on a lapsed login exits 1 -- a status it shares with unrelated
errors -- prints nothing to stdout, and says on stderr exactly

    Error: authentication required. Run 'agy' to log in, then retry.

So a stderr marker is allowed, on the condition that keeps that
reasoning intact: it must be that CLI's own sentence, captured verbatim
from a real failure, not a word the CLI might plausibly use. Anything
unrecognised is still `UNKNOWN` rather than guessed at.

**Repeat detection needs no markers at all.** A friend that failed the same
way on two consecutive rounds is not going to succeed on the third, whatever
the cause -- a missing binary, a revoked token, a model name the provider
retired. That rule covers auth without needing to recognise it, and covers
failures nobody has captured a marker for. It disables the friend for the
rest of the run instead of aborting it, because unlike auth it is inferred
rather than declared, and inference should cost less when it is wrong.

agy is the only adapter with a populated marker, captured from a real
failure during a crossexam whose other two friends broke for unrelated
reasons. The others stay empty until someone captures theirs; inventing one
would be exactly the guessing this module rejects.

One trap, found while probing whether the CLIs honor HTTPS_PROXY: with the
network unreachable, agy prints

    Error: authentication timed out.
    Error: authentication failed or timed out

That reads like the missing marker and must NOT be adopted as one. It is
what agy says when it cannot REACH the auth endpoint, so a marker matching
it would classify every network-denied run as an auth failure -- aborting
the whole run, since auth is treated as declared rather than inferred. A
usable marker has to come from a run with working network and bad
credentials, which is the capture nobody has made yet.
"""

import dataclasses
import json

from .adapters import Adapter, AuthMarkers
from .envelopes import strip_ansi
from .spawn import SpawnResult

AUTH = "auth"
# An exhausted allowance, which is not a broken credential. Re-running fixes
# nothing and neither does logging in; a different model on a separate quota,
# or a different provider, may. Deliberately not AUTH: auth aborts the whole
# run, and one friend running out must not stop the friends that have not.
QUOTA = "quota"
UNKNOWN = "unknown"

# How many consecutive identical failures before a friend is considered
# deterministically broken. Two, not three: the second identical failure is
# already evidence, and a third costs another full fan-out to learn nothing.
REPEAT_LIMIT = 2


def _dotted(payload: object, path: str) -> object:
    current = payload
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def classify(outcome: SpawnResult, adapter: Adapter | None) -> str:
    """`AUTH` or `UNKNOWN` -- never a guess.

    A timeout is deliberately never classified as auth even if a marker
    somehow matched: timeout takes precedence over output inspection,
    because a killed friend's truncated output must not enter any
    interpretation path.
    """
    if outcome.failure_reason is None or outcome.timed_out:
        return UNKNOWN
    # Quota first: it is the more specific verdict, and a CLI that declares
    # both would otherwise have an exhausted allowance read as a credential
    # problem and abort the run.
    if adapter is not None and _matches(outcome, adapter.quota):
        return QUOTA
    if adapter is not None and _matches(outcome, adapter.auth):
        return AUTH
    return UNKNOWN


def own_deadline(
    outcome: SpawnResult, flag: str, timeout_s: int, evidence: str = ""
) -> SpawnResult:
    """A failure at the deadline afriend handed the CLI, named as a timeout.

    An adapter with an `internal_timeout_flag` gets exactly `timeout_s` on
    that flag, and the runner's own kill waits `KILL_GRACE_S` longer so the
    CLI can stop itself cleanly. omp did: under `--max-time 900s` it aborted
    its last turn with "Deadline exceeded" after 902 s and exited 1. afriend
    then reported `failed: exit 1` and nothing else, which reads as a crash
    and gives no hint that rerunning unchanged will most likely time out
    again (#21).

    Lateness alone is not proof: a crash, a signal or a model error can land
    in the window between the CLI's deadline and the runner's kill. So the
    failure is named a timeout only when the CLI said so -- `evidence`, the
    adapter's `internal_timeout_error`, in its provider error or stderr (omp:
    "Deadline exceeded"). A late failure without it keeps its own reason,
    with the elapsed time added. A success is never touched, and neither is
    a runner timeout, which already says so.
    """
    if (
        not flag
        or outcome.failure_reason is None
        or outcome.timed_out
        or outcome.duration_s < timeout_s
    ):
        return outcome
    said = [outcome.provider_error or "", outcome.stderr]
    if not evidence or not any(evidence in text for text in said):
        context = (
            f"{outcome.failure_reason} (after {outcome.duration_s:.0f}s, past its own "
            f"{flag} {timeout_s}s deadline, though it did not report that deadline)"
        )
        return dataclasses.replace(outcome, failure_reason=context)
    reason = (
        f"timeout: the CLI stopped itself at its own {flag} {timeout_s}s deadline "
        f"({outcome.failure_reason}); rerunning unchanged will likely time out "
        "again -- raise --timeout or review a smaller artifact"
    )
    return dataclasses.replace(outcome, timed_out=True, failure_reason=reason)


def _ndjson_objects(raw: str) -> list[dict[str, object]]:
    objects: list[dict[str, object]] = []
    for line in strip_ansi(raw).splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
        except (json.JSONDecodeError, ValueError, RecursionError):
            continue
        if isinstance(parsed, dict):
            objects.append(parsed)
    return objects


def _matches(outcome: SpawnResult, markers: AuthMarkers) -> bool:
    if not markers.declared():
        return False
    if outcome.exit_code is not None and outcome.exit_code in markers.exit_codes:
        return True
    payload = outcome.result.payload
    if markers.paths:
        for path, expected in markers.paths:
            if _dotted(payload, path) == expected:
                return True
        if outcome.stdout:
            for obj in _ndjson_objects(outcome.stdout):
                for path, expected in markers.paths:
                    if _dotted(obj, path) == expected:
                        return True
    for needle in markers.stderr:
        if needle in outcome.stderr:
            return True
    provider_error = outcome.provider_error or ""
    return any(needle in provider_error for needle in markers.provider_error)


def failure_signature(outcome: SpawnResult) -> str | None:
    """A comparable shape for "this friend failed the same way again".

    Deliberately the reason and exit status, not stderr: a CLI that prints a
    timestamp or a request id would otherwise look like a different failure
    every round and never trip the repeat rule.
    """
    if outcome.failure_reason is None:
        return None
    return f"{outcome.exit_code}:{outcome.failure_reason}"


# The reason a friend disabled for using its per-friend token cap carries
# (tokenbudget). It shares the tracker so the skip is audited, announced and
# persisted across a resume exactly like a repeat-failure disable.
TOKEN_CAP_PREFIX = "token budget:"


class RepeatTracker:
    """Remembers how a friend has been failing, across rounds.

    A friend is disabled after REPEAT_LIMIT identical consecutive failures.
    A success, or a different failure, resets it -- a friend that failed
    once transiently and then worked has told us the failure was transient,
    which is exactly the case that must not be disabled.
    """

    def __init__(self, limit: int = REPEAT_LIMIT) -> None:
        self.limit = limit
        self._last: dict[str, str] = {}
        self._count: dict[str, int] = {}
        self.disabled: dict[str, str] = {}

    def snapshot(self) -> dict[str, dict[str, str] | dict[str, int]]:
        """This tracker's state, JSON-safe, for `run.json`.

        A tracker lives only in the process that built it, and `--resume`
        is a new process: without persisting this, a friend disabled for
        repeated failure in iteration 1 was silently un-disabled the
        instant that process exited for an orchestrator halt, and iteration
        2's resume re-dispatched and could re-announce it as disabled --
        wasting a call and, worse, letting a broken friend's noise back
        into quorum and `--require-friends` counts that assumed it stayed
        excluded.
        """
        return {
            "last": dict(self._last),
            "count": dict(self._count),
            "disabled": dict(self.disabled),
        }

    @classmethod
    def restore(cls, data: dict[str, object], limit: int = REPEAT_LIMIT) -> "RepeatTracker":
        """The inverse of `snapshot`. `data` is typically absent (a fresh
        run, or a halt written by a version that predates this) -- an empty
        dict restores a tracker identical to a fresh `RepeatTracker()`."""
        tracker = cls(limit=limit)
        last = data.get("last")
        count = data.get("count")
        disabled = data.get("disabled")
        if isinstance(last, dict):
            tracker._last = {str(k): str(v) for k, v in last.items()}
        if isinstance(count, dict):
            tracker._count = {str(k): int(v) for k, v in count.items()}
        if isinstance(disabled, dict):
            tracker.disabled = {str(k): str(v) for k, v in disabled.items()}
        return tracker

    def record(self, friend: str, outcome: SpawnResult) -> None:
        signature = failure_signature(outcome)
        if signature is not None and outcome.deterministic is not None:
            # A failure the prompt itself causes (issues #11 and #12) needs no
            # second round of evidence: the next round's prompt is the same
            # or, for judging, larger. Disabled with a count below `limit`,
            # which is how `note` -- and a resumed tracker -- tell it apart.
            self._count[friend] = 1
            self._last[friend] = signature
            self.disabled[friend] = outcome.failure_reason or outcome.deterministic
            return
        if signature is None or signature != self._last.get(friend):
            self._count[friend] = 1 if signature else 0
            self._last[friend] = signature or ""
            if signature is None:
                self.disabled.pop(friend, None)
            return
        self._count[friend] = self._count.get(friend, 0) + 1
        if self._count[friend] >= self.limit:
            self.disabled[friend] = outcome.failure_reason or "repeated failure"

    def is_disabled(self, friend: str) -> bool:
        return friend in self.disabled

    def disable(self, friend: str, reason: str) -> None:
        """Disable `friend` for a reason other than repeated failure."""
        self.disabled[friend] = reason

    def note(self, friend: str) -> str:
        reason = self.disabled[friend]
        if reason.startswith(TOKEN_CAP_PREFIX):
            return f"{reason}; it will not be dispatched again this run."
        if self._count.get(friend, 0) < self.limit:
            return (
                f"{friend} failed deterministically ({reason}); it will not be "
                "dispatched again this run. The failure is caused by the "
                "prompt's size, and every later round would send the same or "
                "a larger prompt."
            )
        return (
            f"{friend} failed identically {self._count.get(friend, 0)} rounds "
            f"running ({self.disabled[friend]}); it will not be dispatched again "
            "this run. A friend that fails the same way twice is broken, not "
            "unlucky, and re-running it costs a full dispatch to learn nothing."
        )


def quota_downgrade(friend: str, adapter: Adapter | None, alternatives: "list[str]") -> str:
    """What an operator can do about a friend that ran out of allowance.

    Not an abort, and not silence either. The run continues with whoever is
    left -- the other friends have their own quotas -- but the report has to
    say that this one did not review anything and what would let it, or the
    roster silently shrank.

    `alternatives` are model ids this provider itself listed. They are only
    ever offered when the CLI answered; a made-up model name would fail at
    dispatch instead of here.
    """
    base = f"{friend} exhausted its provider quota and reviewed nothing this round."
    remediation = adapter.quota.remediation if adapter else ""
    if remediation:
        base = f"{base} {remediation}."
    if alternatives:
        shown = ", ".join(alternatives[:5])
        more = "" if len(alternatives) <= 5 else f", and {len(alternatives) - 5} more"
        base = f"{base} Models this provider reports: {shown}{more}."
    return base


def auth_abort_message(friend: str, adapter: Adapter | None) -> str:
    """Remediation is a message, not a command.

    gemini's is a product migration behind a URL, not `gemini login` -- so
    the field carries whatever prose that CLI's adapter declared, and says
    nothing at all when it declared none.
    """
    remediation = adapter.auth.remediation if adapter else ""
    base = (
        f"{friend} could not authenticate. This is a deterministic failure: "
        "every remaining round and iteration would fail the same way, so the "
        "run is stopping now rather than spending them."
    )
    return f"{base} {remediation}".strip()
