"""Phase helpers for `commands/crossexam.py`.

Split out of `crossexam.py` to keep `run_rounds` and each phase helper
focused and below the per-function and per-file SLOC caps.
"""

from __future__ import annotations

from collections.abc import Callable
import concurrent.futures
from dataclasses import dataclass
from pathlib import Path
import threading
from typing import TYPE_CHECKING

from .. import reportedmodel, verdicts as vd
from ..adapters import Adapter, FriendSpec, friend_key
from ..authority import AuthorityPolicy
from ..ceilings import Budget, within_deadline
from ..dispatch import argv_size_warning
from ..errors import UsageError
from ..failures import RepeatTracker
from ..guarantees import effort_report_for
from ..judgeanswer import screen_judge_answer
from ..judgebatch import (
    RecoveredJudgeBatch,
    persist_judging_batch,
    recover_judging_batch,
    require_corroborated_verdicts,
)
from ..judgeprompt import build_judge_prompt
from ..ledger import Claim, Verdict
from ..progress import Progress
from ..reviewstate import ReviewState
from ..rounds import (
    DispatchRoundOutcome,
    RoundResult,
    SkippedFriend,
    partition_dispatchable,
    persist_result,
    persist_skip,
    prune_undispatched_prompts,
    recover_result_audit,
)
from ..runstore import RunStore
from ..usage import spec_for
from ..verdictschema import VERDICT_CONTRACT
from .judging import (
    _never_reported,
    _prior_verdicts_by_claim,
    _slice_for,
)

if TYPE_CHECKING:
    from .crossexam import CrossexamOutcome

VerdictIdentity = tuple[str, str, int]
DispatchRoundFn = Callable[..., DispatchRoundOutcome]
SettleRoundFn = Callable[
    [
        "CrossexamOutcome",
        list[Claim],
        list[FriendSpec],
        RunStore,
        ReviewState,
        int,
        int,
        dict[str, set[str]],
        bool,
    ],
    None,
]


@dataclass
class RoundRecovery:
    """Recovered round state and the remaining judges that still need dispatch."""

    active: list[FriendSpec]
    judge_specs: list[FriendSpec]
    pending_for: dict[str, list[Claim]]
    prompt_for: dict[str, Path]
    prompt_text_for: dict[str, str]
    prompt_downgrades_for: dict[str, list[str]]
    recovered_missing: dict[str, set[str]]


@dataclass
class RoundDispatch:
    """The judges actually dispatched for a round and their batch outcome."""

    judge_specs: list[FriendSpec]
    results: list[RoundResult]
    auth_abort: str | None


def _verdict_identity(verdict: Verdict) -> VerdictIdentity:
    return verdict.claim_id, verdict.judge, verdict.round


def _durable_verdict_index(review: ReviewState, first_round: int) -> dict[VerdictIdentity, Verdict]:
    """Index replayable votes without making future rounds visible early."""
    indexed: dict[VerdictIdentity, Verdict] = {}
    for verdict in review.verdicts:
        # Earlier rounds belong to the saved `prior` block. In particular,
        # an artifact revision deliberately passes prior=None to reset its
        # conclusions; seeding pre-revision votes here would undo that reset.
        if verdict.round < first_round:
            continue
        identity = _verdict_identity(verdict)
        prior = indexed.get(identity)
        if prior is not None and prior != verdict:
            raise UsageError(
                "cannot recover judging: ledger has conflicting verdicts for "
                f"{verdict.claim_id} from {verdict.judge} in round {verdict.round}"
            )
        indexed[identity] = verdict
    return indexed


def _seed_outcome(
    outcome: CrossexamOutcome,
    review: ReviewState,
    first_round: int,
    prior: CrossexamOutcome | None,
) -> tuple[dict[VerdictIdentity, Verdict], dict[VerdictIdentity, Verdict]]:
    """Seed `outcome` from `prior` and validate against replayable ledger votes."""
    durable_verdicts = _durable_verdict_index(review, first_round)
    if prior is not None:
        # Everything the next block needs to keep telling the truth about
        # what already happened: the arguments themselves, the notes, the
        # discard fingerprints, and whether a required friend has already
        # failed somewhere in this run.
        outcome.verdicts = list(prior.verdicts)
        outcome.notes = list(prior.notes)
        outcome.signatures = dict(prior.signatures)
        outcome.incomplete = prior.incomplete
    seeded = {_verdict_identity(verdict): verdict for verdict in outcome.verdicts}
    for identity, verdict in durable_verdicts.items():
        prior_verdict = seeded.get(identity)
        if prior_verdict is not None and prior_verdict != verdict:
            raise UsageError(
                "cannot recover judging: saved progress conflicts with the durable ledger"
            )

    # A claim starts unjudged. `contested` is the non-terminal set, so
    # seeding every claim as contested is what puts it in round 2's slice.
    carried = prior.states if prior is not None else {}
    outcome.states = {claim.id: carried.get(claim.id, vd.CONTESTED) for claim in outcome.claims}
    # Seeded from the previous block so a loop announces a disabled friend
    # once per RUN, not once per iteration.
    outcome.dropped = set(prior.dropped) if prior is not None else set()
    return durable_verdicts, seeded


def _apply_captured_batches(
    *,
    outcome: CrossexamOutcome,
    active: list[FriendSpec],
    captured_batches: dict[str, RecoveredJudgeBatch],
    prompt_downgrades_for: dict[str, list[str]],
    durable_verdicts: dict[VerdictIdentity, Verdict],
    recovered_for_round: dict[VerdictIdentity, Verdict],
    recovered_missing: dict[str, set[str]],
    store: RunStore,
    review: ReviewState,
    round_no: int,
) -> None:
    """Restore verdicts and omissions from complete captured judge batches."""
    # Complete sidecars are the transaction boundary: restore every
    # verdict they captured before considering redispatch, including the
    # suffix missing after a crash in the middle of ledger appends.
    for spec in active:
        captured = captured_batches.get(spec.name)
        if captured is None:
            continue
        outcome.downgrades.extend(prompt_downgrades_for.get(spec.name, []))
        outcome.downgrades.extend(captured.downgrades)
        for verdict in captured.verdicts:
            identity = _verdict_identity(verdict)
            durable = durable_verdicts.get(identity)
            if durable is not None and durable != verdict:
                raise UsageError("cannot recover judging: captured batch conflicts with ledger")
            if durable is None:
                refusal = store.ledger.rejection_reason(verdict)
                if refusal is not None:
                    if spec.independent:
                        outcome.incomplete = True
                    recovered_missing.setdefault(verdict.claim_id, set()).add(friend_key(spec))
                    outcome.downgrades.append(
                        f"round {round_no}: {spec.name}'s verdict on {verdict.claim_id} "
                        f"was dropped and is not in the ledger or the report -- {refusal}"
                    )
                    continue
                store.ledger.append(verdict)
                review.apply(verdict)
                durable_verdicts[identity] = verdict
            recovered_for_round[identity] = verdict
        omitted = list(captured.omitted_claim_ids)
        if captured.refused:
            # A refused batch reports every shown claim omitted, but verdicts
            # appended before the crash are already in the append-only
            # ledger: they stand, and only the rest go unjudged.
            standing = [
                claim_id
                for claim_id in omitted
                if (claim_id, friend_key(spec), round_no) in durable_verdicts
            ]
            omitted = [claim_id for claim_id in omitted if claim_id not in standing]
            if standing:
                outcome.downgrades.append(
                    f"round {round_no}: {spec.name}'s verdicts on {', '.join(standing)} "
                    "were already in the ledger before its batch was refused, so they stand."
                )
        if omitted:
            if spec.independent:
                outcome.incomplete = True
            failed_batch = str(captured.row.get("status", "")).startswith("failed: ")
            for claim_id in omitted:
                if (claim_id, friend_key(spec), round_no) in durable_verdicts:
                    raise UsageError("cannot recover judging: captured batch conflicts with ledger")
                recovered_missing.setdefault(claim_id, set()).add(friend_key(spec))
                if not failed_batch:
                    outcome.downgrades.append(
                        f"round {round_no}: {spec.name} returned no verdict on {claim_id}; "
                        "the captured batch records that claim as not judged."
                    )


def _charge_recovered(
    outcome: CrossexamOutcome,
    recovery: RoundRecovery,
    specs: list[FriendSpec],
    store: RunStore,
    round_no: int,
    budget: Budget,
    tracker: RepeatTracker | None,
    announced: set[str],
    durable_verdicts: dict[VerdictIdentity, Verdict],
) -> None:
    """Charge the judges recovery restored, then withdraw every pending judge
    that charge capped.

    The recovered rows carry what those judges spent before the crash, so the
    run ceiling and the shared provider caps must see them before the round's
    remaining judges are checked. A withdrawn judge is skipped and audited
    like one disabled before the round. One that already cast durable votes
    this round keeps them and stays a judge of it; only the claims it had
    left are recorded as not judged.
    """
    budget.tokens.spend(outcome.friends_meta)
    budget.tokens.disable_capped(specs, tracker)
    if tracker is None:
        return
    for spec in [spec for spec in recovery.judge_specs if tracker.is_disabled(spec.name)]:
        recovery.judge_specs.remove(spec)
        left = recovery.pending_for.pop(spec.name, [])
        judge = friend_key(spec)
        if any(key[1:] == (judge, round_no) for key in durable_verdicts):
            for claim in left:
                recovery.recovered_missing.setdefault(claim.id, set()).add(judge)
        else:
            recovery.active.remove(spec)
            skipped = SkippedFriend(spec, tracker.note(spec.name))
            outcome.friends_meta.append(persist_skip(store, round_no, skipped))
            outcome.dropped.add(spec.name)
        if spec.name not in announced:
            outcome.downgrades.append(
                f"round {round_no}: {tracker.note(spec.name)} It is no longer counted as "
                "one of the judges a claim needs."
            )
            announced.add(spec.name)


def _recover_round_state(
    *,
    outcome: CrossexamOutcome,
    specs: list[FriendSpec],
    contested: list[Claim],
    store: RunStore,
    review: ReviewState,
    registry: dict[str, Adapter],
    artifact_text: str,
    round_no: int,
    attributed: bool,
    tracker: RepeatTracker | None,
    budget: Budget,
    announced: set[str],
    durable_verdicts: dict[VerdictIdentity, Verdict],
    seeded: dict[VerdictIdentity, Verdict],
) -> RoundRecovery:
    """Audit skips, recover completed judge batches, and prepare prompts for remaining judges."""
    # A friend the repeat tracker disabled stays disabled for the rest
    # of the run, so it is not a judge that happens to be silent this
    # round -- it is not a judge.
    active, skipped = partition_dispatchable(specs, tracker)
    for item in skipped:
        outcome.friends_meta.append(persist_skip(store, round_no, item))
        outcome.dropped.add(item.spec.name)
        if item.spec.name not in announced:
            outcome.downgrades.append(
                f"round {round_no}: {item.reason} It is no longer counted as "
                "one of the judges a claim needs."
            )
            announced.add(item.spec.name)

    judge_specs: list[FriendSpec] = []
    pending_for: dict[str, list[Claim]] = {}
    prompt_for: dict[str, Path] = {}
    prompt_text_for: dict[str, str] = {}
    prompt_downgrades_for: dict[str, list[str]] = {}
    contested_ids = {c.id: c for c in contested}
    recovered_for_round = {
        identity: verdict
        for identity, verdict in durable_verdicts.items()
        if identity[2] == round_no and identity[0] in contested_ids
    }
    captured_batches: dict[str, RecoveredJudgeBatch] = {}
    recovered_missing: dict[str, set[str]] = {}

    for spec in active:
        judge = friend_key(spec)
        full_slice = _slice_for(spec, contested)
        if not full_slice:
            continue
        prior_cast = _prior_verdicts_by_claim(
            outcome.verdicts, set(contested_ids), exclude_judge=judge
        )
        full_prompt, full_note = build_judge_prompt(
            spec, artifact_text, full_slice, prior_cast, attributed
        )
        captured = recover_judging_batch(
            store,
            round_no,
            spec,
            [claim.id for claim in full_slice],
            full_prompt,
            adapter=registry.get(spec.cli),
            verdicts_already_durable=all(
                (claim.id, judge, round_no) in durable_verdicts for claim in full_slice
            ),
        )
        if captured is not None:
            captured_batches[spec.name] = captured
            if full_note:
                prompt_downgrades_for.setdefault(spec.name, []).append(full_note)
            continue
        # No captured batch, so the ledger is the only thing claiming
        # this judge already voted -- and claims.jsonl is not
        # authenticated. See `require_corroborated_verdicts`.
        require_corroborated_verdicts(
            store,
            round_no,
            spec,
            [claim.id for claim in full_slice if (claim.id, judge, round_no) in durable_verdicts],
        )
        slice_ = [
            claim for claim in full_slice if (claim.id, judge, round_no) not in durable_verdicts
        ]
        if not slice_:
            continue
        # Built per judge, not per round: each one must be told what the
        # OTHERS concluded, never what it concluded itself.
        prior_cast = _prior_verdicts_by_claim(
            outcome.verdicts, set(contested_ids), exclude_judge=judge
        )
        prompt_text, note = build_judge_prompt(spec, artifact_text, slice_, prior_cast, attributed)
        if note:
            prompt_downgrades_for.setdefault(spec.name, []).append(note)
        if spec.cli != "fake":
            # The round the original check never covered, and the one
            # more likely to trip it: a judging prompt carries the claims
            # and the prior verdicts on top of the same artifact.
            size_note = argv_size_warning(spec.name, registry[spec.cli], prompt_text)
            if size_note is not None:
                prompt_downgrades_for.setdefault(spec.name, []).append(size_note)
        path = store.friend_prompt_path(round_no, spec.name)
        judge_specs.append(spec)
        pending_for[spec.name] = slice_
        prompt_for[spec.name] = path
        prompt_text_for[spec.name] = prompt_text

    _apply_captured_batches(
        outcome=outcome,
        active=active,
        captured_batches=captured_batches,
        prompt_downgrades_for=prompt_downgrades_for,
        durable_verdicts=durable_verdicts,
        recovered_for_round=recovered_for_round,
        recovered_missing=recovered_missing,
        store=store,
        review=review,
        round_no=round_no,
    )

    recovered_judges = {
        judge
        for claim_id, judge, _recovered_round in recovered_for_round
        if claim_id in contested_ids
    }
    recovered_judges.update(friend_key(spec) for spec in active if spec.name in captured_batches)
    recovered_judges.intersection_update(friend_key(spec) for spec in active)
    if recovered_judges:
        audited = {(row.get("name"), row.get("round")) for row in outcome.friends_meta}
        for spec in active:
            if friend_key(spec) not in recovered_judges:
                continue
            audit_identity = (spec.name, round_no)
            if audit_identity not in audited:
                captured = captured_batches.get(spec.name)
                row = (
                    captured.row
                    if captured is not None
                    else recover_result_audit(store, round_no, spec)
                )
                outcome.friends_meta.append(row)
                audited.add(audit_identity)
        budget.spend(len(recovered_judges))

    # Durable votes from this round become visible only after every
    # missing judge's prompt has been reconstructed. Dispatch was a
    # simultaneous batch originally, so showing a retrying judge a
    # peer's already-fsynced same-round vote would change the run. Future
    # rounds remain invisible until their own turn through the loop.
    for identity, verdict in recovered_for_round.items():
        if identity not in seeded:
            outcome.verdicts.append(verdict)
            seeded[identity] = verdict

    return RoundRecovery(
        active=active,
        judge_specs=judge_specs,
        pending_for=pending_for,
        prompt_for=prompt_for,
        prompt_text_for=prompt_text_for,
        prompt_downgrades_for=prompt_downgrades_for,
        recovered_missing=recovered_missing,
    )


def _prepare_and_dispatch_judges(
    *,
    outcome: CrossexamOutcome,
    recovery: RoundRecovery,
    round_no: int,
    store: RunStore,
    registry: dict[str, Adapter],
    fake_cmd: list[str] | None,
    schema_file: Path,
    artifact: Path,
    repo_root: Path | None,
    snapshot_sha: str | None,
    abort_event: threading.Event,
    budget: Budget,
    on_pool: Callable[[concurrent.futures.ThreadPoolExecutor | None], None],
    now: Callable[[], float],
    allow_unsandboxed: bool,
    tracker: RepeatTracker | None,
    keep: bool,
    extra_args: list[str] | None,
    pass_env: tuple[str, ...],
    reporter: Progress | None,
    authority_policy: AuthorityPolicy,
    dispatch_fn: DispatchRoundFn,
) -> RoundDispatch | None:
    """Enforce call/wall-clock ceilings, write prompts, and dispatch judges."""
    judge_specs = recovery.judge_specs
    if budget.would_exceed_calls(len(judge_specs)):
        budget.exhaust(
            f"--max-calls={budget.max_calls} reached before round {round_no} "
            f"({budget.calls} calls spent, {len(judge_specs)} more required)"
        )
        return None
    if budget.would_exceed_tokens(judge_specs, f"round {round_no}"):
        return None
    if budget.out_of_time(now()):
        budget.exhaust(f"--max-wall-clock reached before round {round_no}")
        return None
    # A friend may not outlive the ceiling it was dispatched under.
    judge_specs = within_deadline(judge_specs, budget.seconds_left(now()))
    if not judge_specs:
        budget.exhaust(f"--max-wall-clock leaves no usable time for round {round_no}")
        return None
    try:
        for spec in judge_specs:
            store.write_sensitive(
                recovery.prompt_for[spec.name], recovery.prompt_text_for[spec.name]
            )
    except BaseException:
        prune_undispatched_prompts(judge_specs, recovery.prompt_for, [], store)
        raise

    results: list[RoundResult] = []
    try:
        batch = dispatch_fn(
            judge_specs,
            round_no,
            recovery.prompt_for,
            store,
            registry,
            fake_cmd,
            schema_file,
            artifact,
            repo_root,
            snapshot_sha,
            abort_event,
            on_pool=on_pool,
            contract=VERDICT_CONTRACT,
            allow_unsandboxed=allow_unsandboxed,
            tracker=tracker,
            extra_args=extra_args,
            pass_env=pass_env,
            keep=keep,
            reporter=reporter,
            kind="judging",
            authority_policy=authority_policy,
        )
        results = batch.results
        round_auth_abort = batch.auth_abort
        # Judging prompts are the larger ones and the later ones, so a
        # quota is at least as likely to run out here as in critique.
        outcome.downgrades.extend(batch.quota_notes)
        outcome.dispatch_error = batch.error
    finally:
        prune_undispatched_prompts(judge_specs, recovery.prompt_for, results, store)
    for spec, _capability, _result, _policy in results:
        outcome.downgrades.extend(recovery.prompt_downgrades_for.get(spec.name, []))
    budget.spend(len(results))
    outcome.rounds_run = round_no
    return RoundDispatch(
        judge_specs=judge_specs,
        results=results,
        auth_abort=round_auth_abort,
    )


def _apply_round_results(
    *,
    outcome: CrossexamOutcome,
    contested: list[Claim],
    recovery: RoundRecovery,
    dispatched_round: RoundDispatch,
    store: RunStore,
    review: ReviewState,
    registry: dict[str, Adapter],
    round_no: int,
    max_rounds: int,
    abort_event: threading.Event,
    final_block: bool,
    settle_fn: SettleRoundFn,
) -> bool:
    """Persist results and verdicts, settle the round, and return True if loop must stop."""
    results = dispatched_round.results
    judge_specs = dispatched_round.judge_specs
    pending_for = recovery.pending_for
    contested_ids = {c.id: c for c in contested}

    # A judge selected for this round but absent from results never
    # reported -- the same as one that failed. Repeat-disabled
    # judges were partitioned and audited before prompts above; this
    # catches a dispatch that was interrupted during setup instead.
    dispatched = {spec.name for spec, _capability, _result, _policy in results}
    withheld = [s for s in judge_specs if s.name not in dispatched]
    # Per claim: the judges that never reported on it this round.
    missing: dict[str, set[str]] = {
        claim_id: set(judges) for claim_id, judges in recovery.recovered_missing.items()
    }
    for spec in withheld:
        _never_reported(missing, spec, pending_for[spec.name])
    if not results and withheld and not abort_event.is_set():
        names = ", ".join(s.name for s in withheld)
        outcome.downgrades.append(
            f"round {round_no}: every judge with claims left to judge is "
            f"disabled ({names}); no judging round could be run."
        )
        if any(spec.independent for spec in withheld):
            outcome.incomplete = True
        settle_fn(
            outcome,
            contested,
            # `active`, not `specs`: the other two settle paths use the
            # shrunken roster, and counting friends that cannot vote
            # toward quorum is the exact thing the roster shrinking
            # exists to prevent.
            recovery.active,
            store,
            review,
            round_no,
            max_rounds,
            missing,
            final_block,
        )
        return True

    round_verdicts: list[Verdict] = []
    any_failed = any(spec.independent for spec in withheld)
    for spec, capability, result, provider_policy in results:
        transport = "fake" if spec.cli == "fake" else registry[spec.cli].transport
        row = persist_result(
            store,
            round_no,
            spec,
            capability,
            result,
            transport,
            provider_policy,
            usage_spec=spec_for(spec.cli, registry),
            model_spec=reportedmodel.spec_for(spec.cli, registry),
            effort_report=effort_report_for(spec.cli, registry),
        )
        outcome.friends_meta.append(row)
        if result.input_truncated is not None:
            outcome.downgrades.append(f"round {round_no}: {spec.name} {result.input_truncated}")
        if result.failure_reason is not None:
            # A round in which a required friend fails marks
            # the RUN incomplete, regardless of per-claim states.
            any_failed = any_failed or spec.independent
            _never_reported(missing, spec, pending_for[spec.name])
            if result.failure_reason.startswith("review access failure:"):
                for claim in pending_for[spec.name]:
                    outcome.downgrades.append(
                        f"round {round_no}: {claim.id} was not assessed — "
                        f"{spec.name} had {result.failure_reason}."
                    )
            continue
        shown_order = [c.id for c in pending_for[spec.name]]
        screened = screen_judge_answer(
            spec, round_no, result.result, shown_order, store.ledger.rejection_reason
        )
        if screened.salvage_note is not None:
            outcome.downgrades.append(screened.salvage_note)
        if screened.omitted_note is not None:
            outcome.downgrades.append(screened.omitted_note)
        outcome.downgrades.extend(screened.discard_notes)
        unjudged = screened.omitted | screened.dropped
        if unjudged:
            any_failed = any_failed or spec.independent
            _never_reported(missing, spec, [contested_ids[c] for c in sorted(unjudged)])
        accepted = list(screened.accepted)
        persist_judging_batch(
            store,
            round_no,
            spec,
            row,
            shown_order,
            screened.unjudged(shown_order),
            accepted,
        )
        round_verdicts.extend(accepted)
    if any_failed:
        outcome.incomplete = True

    for verdict in round_verdicts:
        store.ledger.append(verdict)
        review.apply(verdict)
    outcome.verdicts.extend(round_verdicts)

    settle_fn(
        outcome,
        contested,
        recovery.active,
        store,
        review,
        round_no,
        max_rounds,
        missing,
        final_block,
    )
    return False
