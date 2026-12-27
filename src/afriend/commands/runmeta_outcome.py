"""Construct terminal run outcomes from completed review state."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from .. import stopadvice
from ..ceilings import BUDGET_EXHAUSTED, Budget
from ..ledger import Claim
from ..outcomes import RunOutcome, terminal_outcome
from ..telemetry import RunSummary
from ..verdicts import TERMINAL_STATES, judges_for

if TYPE_CHECKING:
    from ..reviewstate import ReviewState

# Modes whose terminal outcome claims a complete independent review. Loop is
# excluded: its streak already resets on a failed round, so it cannot converge
# on one, and its last iteration -- not its first -- is what counts.
_CRITIQUE_COMPLETENESS_MODES = frozenset({"crossexam", "gate"})


def finalize_meta(
    meta: dict[str, Any],
    *,
    budget: Budget,
    downgrades: list[str],
    cross: Any,
) -> dict[str, Any]:
    """Fold every mode's completed-run fields into metadata in place."""
    if budget.exhausted_by:
        reason = f"{BUDGET_EXHAUSTED}: {budget.exhausted_by}"
        if reason not in downgrades:
            downgrades.append(reason)
    if cross is not None:
        meta["claim_states"] = cross.states
        meta["amendment_notes"] = cross.notes
        meta["incomplete"] = cross.incomplete
    return meta


def _eligible_claim_states(
    mode: str,
    cross: Any,
    *,
    claims: Sequence[Claim] | None = None,
    roster: Sequence[str] | None = None,
) -> list[str]:
    if cross is None:
        return []
    if claims is None:
        return list(cross.states.values())
    advisory = {claim.id for claim in claims if claim.advisory}
    by_id = {claim.id: claim for claim in claims}
    eligible_roster = list(roster) if roster is not None else None
    exclude_unjudgeable = mode in {"loop", "gate"} and eligible_roster is not None
    states: list[str] = []
    for claim_id, state in cross.states.items():
        if claim_id in advisory:
            continue
        claim = by_id.get(claim_id)
        if exclude_unjudgeable and claim is not None:
            assert eligible_roster is not None
            if not judges_for(claim, eligible_roster):
                continue
        states.append(state)
    return states


def build_terminal_outcome(
    *,
    mode: str,
    cross: Any,
    loop_converged: bool,
    loop_exhausted: bool,
    budget: Budget,
    any_success: bool,
    auth_abort: str | None,
    abort_signum: int | None,
    runtime_error: str | None,
    require_friends: int | None,
    succeeded_friends: int | None,
    blocking_ids: list[str],
    critique_incomplete: bool = False,
    started_at: str,
    finished_at: str,
    active_elapsed_s: float,
    iterations_run: int,
    rounds_reached: int,
    streak: int,
    repeat_tracker: Mapping[str, object],
    claims: Sequence[Claim] | None = None,
    roster: Sequence[str] | None = None,
) -> tuple[RunOutcome, bool]:
    """Return the durable outcome and whether the requested quorum failed."""
    eligible_states = _eligible_claim_states(mode, cross, claims=claims, roster=roster)
    unresolved = bool(
        cross is not None
        and (cross.incomplete or any(state not in TERMINAL_STATES for state in eligible_states))
    ) or (critique_incomplete and mode in _CRITIQUE_COMPLETENESS_MODES)
    quorum_failed = bool(
        require_friends is not None
        and succeeded_friends is not None
        and succeeded_friends < require_friends
    )
    outcome = terminal_outcome(
        mode=mode,
        converged=(
            loop_converged
            if mode == "loop"
            else any_success
            and not unresolved
            and auth_abort is None
            and abort_signum is None
            and budget.exhausted_by is None
            and runtime_error is None
        ),
        loop_exhausted=loop_exhausted,
        budget_reason=budget.exhausted_by,
        blocking_ids=blocking_ids,
        any_success=any_success,
        unresolved=unresolved,
        auth_abort=auth_abort is not None,
        abort_signum=abort_signum,
        runtime_error=runtime_error is not None,
        quorum_failed=quorum_failed,
        started_at=started_at,
        finished_at=finished_at,
        duration_s=active_elapsed_s,
        attempted_calls=budget.calls,
        spent_calls=budget.calls,
        iterations_run=iterations_run,
        rounds_run=max(rounds_reached, cross.rounds_run if cross is not None else 0),
        dry_streak=streak,
        repeat_tracker=repeat_tracker,
    )
    return outcome, quorum_failed


def run_summary(outcome: RunOutcome, review: ReviewState, cross: Any, blocking: int) -> RunSummary:
    """The finished run's gate, ceiling and ledger counts, for telemetry.

    A claim with no state recorded (a plain `report` run judges nothing) is
    not unresolved: it was never up for a decision.
    """
    states = cross.states if cross is not None else {}
    unresolved = sum(
        1
        for claim in review.claims
        if claim.id in states and states[claim.id] not in TERMINAL_STATES
    )
    return RunSummary(
        ceiling_hit=outcome.ceiling_hit,
        gate_decision=outcome.gate_decision,
        blocking_count=blocking,
        rounds_run=outcome.rounds_run,
        claims_total=len(review.claims),
        unresolved_count=unresolved,
    )


def _terminal_event_summary(stop_reason: str) -> tuple[str, str]:
    """Project terminal state into the intentionally small event vocabulary."""
    if stop_reason == "completed":
        return "completed", "inspect_report"
    if stop_reason == "gate-blocked":
        return "blocked", "resolve"
    if stop_reason in stopadvice.FINAL_STOPS:
        # Terminal, so `run --resume` refuses it: the way on is a new run
        # with a higher ceiling, or the same review again (stopadvice).
        return "incomplete", "retry"
    if stop_reason == "auth-abort":
        return "halted", "fix_configuration"
    if stop_reason == "runtime-error":
        return "error", "inspect_report"
    return "incomplete", "inspect_report"
