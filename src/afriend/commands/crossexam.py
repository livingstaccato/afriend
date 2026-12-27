"""`afriend run --mode crossexam`: rounds 2..N, friends judging each other.

Round 1 is a critique round and belongs to commands/run.py, which calls
`run_rounds` once it has claims. From here on every round is a judging
round: each friend receives the still-contested claims it did not write,
rendered blind, and returns one verdict each.

The decisions this file makes are all IO and bookkeeping. Every rule that
decides an outcome -- who may judge, what settles, what deadlocks, what is
discarded, what an amendment becomes -- lives in verdicts.py as pure
functions, and is tested there without a subprocess in sight.
"""

from collections.abc import Callable
import concurrent.futures
from dataclasses import dataclass, field
from pathlib import Path
import threading
import time
from typing import Any

from .. import telemetry, verdicts as vd
from ..adapters import Adapter, FriendSpec, independent_friend_keys
from ..authority import DENY_ALL, AuthorityPolicy
from ..ceilings import BUDGET_EXHAUSTED, Budget
from ..errors import UsageError
from ..failures import RepeatTracker
from ..ledger import Claim, Verdict
from ..progress import Progress
from ..reviewstate import ReviewState
from ..rounds import dispatch_round
from ..runstore import RunStore
from .crossexam_phases import (
    _apply_round_results,
    _charge_recovered,
    _prepare_and_dispatch_judges,
    _recover_round_state,
    _seed_outcome,
)
from .judging import (
    _prior_verdicts_by_claim as _prior_verdicts_by_claim,
    _slice_for,
)


@dataclass
class CrossexamOutcome:
    """Everything rounds 2..N produced, for the report and the exit code.

    In `loop` mode this accumulates across iterations rather than starting
    fresh: `run_rounds` seeds a block from the previous one (`prior`). It
    carried only claim states at first, and a review of that found four
    things wrong with it at once -- a claim deadlocked in an earlier
    iteration printed under "Unsettled" with no verdicts beneath it; later
    blocks' judges never saw earlier arguments; a required friend's failure
    in an earlier iteration was forgotten; and the discard rule, which
    needs two consecutive rounds, could never fire in a loop whose blocks
    hold one judging round each.
    """

    verdicts: list[Verdict] = field(default_factory=list)
    states: dict[str, str] = field(default_factory=dict)
    claims: list[Claim] = field(default_factory=list)
    friends_meta: list[dict[str, Any]] = field(default_factory=list)
    downgrades: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    rounds_run: int = 1
    ceiling_hit: str | None = None
    incomplete: bool = False
    # Per-claim discard fingerprints, on the outcome rather than
    # local to `run_rounds` so a loop's next block can go on comparing
    # against the last round that actually happened.
    signatures: dict[str, "vd._Signature"] = field(default_factory=dict)
    # Friends already announced as disabled. On the outcome rather than local
    # to `run_rounds` for the same reason `signatures` is: a loop calls
    # run_rounds once per iteration, so a per-call set re-announced the same
    # friend every iteration, when it should be announced once per run.
    dropped: set[str] = field(default_factory=set)
    # Set when a judging round hit a deterministic auth failure. The round
    # that found it is still settled and its verdicts kept -- only further
    # rounds are skipped.
    auth_abort: str | None = None
    dispatch_error: BaseException | None = None


def run_rounds(
    specs: list[FriendSpec],
    claims: list[Claim],
    store: RunStore,
    review: ReviewState,
    registry: dict[str, Adapter],
    fake_cmd: list[str] | None,
    schema_file: Path,
    artifact: Path,
    artifact_text: str,
    repo_root: Path | None,
    snapshot_sha: str | None,
    abort_event: threading.Event,
    budget: Budget,
    max_rounds: int,
    attributed: bool = False,
    on_pool: Callable[[concurrent.futures.ThreadPoolExecutor | None], None] = lambda _pool: None,
    now: Callable[[], float] = time.monotonic,
    first_round: int = 2,
    allow_unsandboxed: bool = False,
    tracker: RepeatTracker | None = None,
    keep: bool = False,
    extra_args: list[str] | None = None,
    pass_env: tuple[str, ...] = (),
    prior: CrossexamOutcome | None = None,
    final_block: bool = True,
    reporter: Progress | None = None,
    authority_policy: AuthorityPolicy = DENY_ALL,
    announced_skips: set[str] | None = None,
) -> CrossexamOutcome:
    """Judge `claims` over rounds `first_round`..`max_rounds`.

    `first_round` is 2 for a plain crossexam -- round 1 is the critique. A
    `loop` iteration passes a higher number: each iteration owns a distinct
    block of round numbers so its rounds never collide with an earlier
    iteration's in the run directory or the ledger.

    `prior` is the previous block's outcome, and carries what an earlier
    loop iteration decided AND what it heard -- states, verdicts, notes and
    discard signatures (see `CrossexamOutcome`).
    Terminal is terminal: without it every iteration re-seeded every
    claim `contested` and re-judged claims it had already settled -- and a
    claim re-amended each iteration produced a successor with the SAME id
    each time, since `bump_claim_id` counts versions rather than records.
    A three-iteration loop wrote `c-0002@2` into the ledger three times.

    `final_block` says this is the last block of rounds the run will
    schedule. It is False for every loop iteration but the last, where
    another iteration will judge what this one leaves contested.
    """
    # A replayed ReviewState may already contain successors from later
    # durable rounds even though run.json points us at an earlier one. Only
    # claims that existed before this block are visible initially; each
    # current-round successor is authenticated and injected by _settle_round.
    outcome = CrossexamOutcome(
        claims=[claim for claim in claims if claim.supersedes is None or claim.round < first_round]
    )
    announced = announced_skips if announced_skips is not None else set()
    durable_verdicts, seeded = _seed_outcome(outcome, review, first_round, prior)

    round_no = first_round
    while round_no <= max_rounds:
        if abort_event.is_set():
            break
        contested = [
            c for c in outcome.claims if outcome.states.get(c.id) not in vd.TERMINAL_STATES
        ]
        if not contested:
            break
        # Charge this block's judging rows so far, then disable any friend
        # that has used its per-friend token cap before judges are chosen.
        budget.tokens.spend(outcome.friends_meta)
        budget.tokens.disable_capped(specs, tracker)

        recovery = _recover_round_state(
            outcome=outcome,
            specs=specs,
            contested=contested,
            store=store,
            review=review,
            registry=registry,
            artifact_text=artifact_text,
            round_no=round_no,
            attributed=attributed,
            tracker=tracker,
            budget=budget,
            announced=announced,
            durable_verdicts=durable_verdicts,
            seeded=seeded,
        )
        _charge_recovered(
            outcome, recovery, specs, store, round_no, budget, tracker, announced, durable_verdicts
        )

        if not recovery.judge_specs:
            # Every remaining claim was written by every friend. Nothing is
            # left that anyone is independent enough to judge, so further
            # rounds would cost a fan-out and decide nothing.
            had_independent_work = any(_slice_for(spec, contested) for spec in recovery.active)
            if recovery.active and not had_independent_work:
                outcome.downgrades.append(
                    f"round {round_no}: no friend is independent of any remaining "
                    "claim, so no judging round could be run."
                )
            _settle_round(
                outcome,
                contested,
                recovery.active,
                store,
                review,
                round_no,
                max_rounds,
                recovery.recovered_missing,
                final_block,
            )
            if had_independent_work:
                outcome.rounds_run = round_no
                round_no += 1
                continue
            break

        dispatched_round = _prepare_and_dispatch_judges(
            outcome=outcome,
            recovery=recovery,
            round_no=round_no,
            store=store,
            registry=registry,
            fake_cmd=fake_cmd,
            schema_file=schema_file,
            artifact=artifact,
            repo_root=repo_root,
            snapshot_sha=snapshot_sha,
            abort_event=abort_event,
            budget=budget,
            on_pool=on_pool,
            now=now,
            allow_unsandboxed=allow_unsandboxed,
            tracker=tracker,
            keep=keep,
            extra_args=extra_args,
            pass_env=pass_env,
            reporter=reporter,
            authority_policy=authority_policy,
            dispatch_fn=dispatch_round,
        )
        if dispatched_round is None:
            break

        should_stop = _apply_round_results(
            outcome=outcome,
            contested=contested,
            recovery=recovery,
            dispatched_round=dispatched_round,
            store=store,
            review=review,
            registry=registry,
            round_no=round_no,
            max_rounds=max_rounds,
            abort_event=abort_event,
            final_block=final_block,
            settle_fn=_settle_round,
        )
        if should_stop:
            break
        if dispatched_round.auth_abort is not None:
            outcome.auth_abort = dispatched_round.auth_abort
            break
        if outcome.dispatch_error is not None:
            break
        telemetry.record_round_claims(
            reporter.run_id if reporter is not None else "",
            round_no=round_no,
            kind="judging",
            claims_total=len(outcome.claims),
            severity_added={},
            states_now=_state_counts(outcome.states),
        )
        round_no += 1

    if budget.exhausted_by:
        outcome.ceiling_hit = BUDGET_EXHAUSTED
        outcome.downgrades.append(f"{BUDGET_EXHAUSTED}: {budget.exhausted_by}")
    return outcome


def _state_counts(states: dict[str, str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for state in states.values():
        counts[state] = counts.get(state, 0) + 1
    return counts


def _settle_round(
    outcome: CrossexamOutcome,
    contested: list[Claim],
    specs: list[FriendSpec],
    store: RunStore,
    review: ReviewState,
    round_no: int,
    max_rounds: int,
    missing: dict[str, set[str]],
    final_block: bool,
) -> None:
    """Recompute every contested claim's state and grow the claim list with
    any successors a unanimous amendment produced. `missing` maps a claim
    id to the judges that never reported on it this round."""
    roster = independent_friend_keys(specs)
    independent_judges = set(roster)
    for claim in contested:
        state = vd.state_for(
            claim,
            [verdict for verdict in outcome.verdicts if verdict.claim_id == claim.id],
            roster,
            round_no,
            max_rounds,
            required_missing=bool(missing.get(claim.id, set()) & independent_judges),
        )

        if state == vd.UNPROVEN:
            # The discard rule. A claim whose evidence names a path that
            # does not exist draws the same non-dispositive verdicts every
            # round, identically, at full cost until max_rounds.
            signature = vd.verdict_set_signature(
                (v for v in outcome.verdicts if v.judge in independent_judges), claim.id
            )
            if vd.should_discard(outcome.signatures.get(claim.id), signature):
                state = vd.DISCARDED
            outcome.signatures[claim.id] = signature
        else:
            # "Two consecutive rounds" means consecutive. A claim that was
            # unproven in round 2, contested in round 3 (judges engaged and
            # split) and unproven again in round 4 was, until this reset,
            # compared against round 2 and discarded -- closing a claim
            # with live disagreement on the record as though nobody had
            # ever been able to look. Raised by codex reviewing this file;
            # reachability confirmed by test_discard_consecutive.
            outcome.signatures.pop(claim.id, None)

        if state == vd.SUPERSEDED:
            # Latest per judge, not every amendment ever cast. `verdicts`
            # accumulates across rounds, so a judge that amended in round 2
            # and changed its mind in round 3 would otherwise still supply
            # wording for the successor -- the same accumulation bug already
            # fixed in state_for and verdict_set_signature, missed here.
            amendments = [
                v
                for v in vd.latest_per_judge(
                    v
                    for v in outcome.verdicts
                    if v.claim_id == claim.id and v.judge in independent_judges
                )
                if v.verdict == "amended"
            ]
            # Every id the ledger already holds, so a re-amended claim in a
            # loop cannot mint a successor id that already exists.
            existing_successors = [
                saved
                for saved in review.claims_by_id.values()
                if saved.supersedes == claim.id and saved.round == round_no
            ]
            if len(existing_successors) > 1:
                raise UsageError(
                    f"cannot recover judging: multiple successors of {claim.id} "
                    f"were persisted for round {round_no}"
                )
            taken = set(review.claims_by_id) | {c.id for c in outcome.claims}
            taken.difference_update(saved.id for saved in existing_successors)
            expected_successor, note = vd.build_successor(claim, amendments, round_no, taken=taken)
            if existing_successors:
                successor = existing_successors[0]
                if successor != expected_successor:
                    raise UsageError(
                        f"cannot recover judging: persisted successor of {claim.id} "
                        "disagrees with the durable verdicts"
                    )
            else:
                successor = expected_successor
            if note:
                outcome.notes.append(note)
            # The successor is a real claim and goes in the ledger like any
            # other, or `supersedes` on it points at a version the ledger
            # records while the successor itself exists nowhere.
            if not existing_successors:
                refusal = store.ledger.rejection_reason(successor)
                if refusal is not None:
                    outcome.downgrades.append(
                        f"round {round_no}: successor {successor.id} for {claim.id} "
                        f"was dropped and is not in the ledger or the report -- {refusal}"
                    )
                    outcome.incomplete = True
                    outcome.states[claim.id] = vd.INCOMPLETE
                    continue
                store.ledger.append(successor)
                review.apply(successor)
                outcome.claims.append(successor)
            elif all(saved.id != successor.id for saved in outcome.claims):
                outcome.claims.append(successor)
            # Created by the run's last judging round, so nothing will judge
            # it: it stays non-terminal and the run says so.
            last_block_round = round_no >= max_rounds and final_block
            outcome.states[successor.id] = vd.INCOMPLETE if last_block_round else vd.CONTESTED
            if last_block_round:
                outcome.downgrades.append(
                    f"{successor.id}: created by an amendment in round {round_no}, "
                    "the last this run will schedule; no round was left to judge "
                    "it. Re-run with a higher --max-rounds to have it judged."
                )
            elif round_no >= max_rounds:
                outcome.downgrades.append(
                    f"{successor.id}: created by an amendment in round {round_no}, "
                    "the last of this iteration; it is judged by the next iteration "
                    "if the loop runs one, and is unjudged if the loop stops here."
                )

        outcome.states[claim.id] = state
