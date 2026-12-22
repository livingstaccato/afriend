"""Loop state and iteration/halt/finalization helpers for `commands/run.py`.

Split out of `run.py` so `cmd_run` and each lifecycle phase remain focused
and well within the per-function and per-file SLOC caps.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
import concurrent.futures
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..adapters import FriendSpec, independent_friend_keys
from ..authority import AuthorityPolicy
from ..ceilings import Budget, within_deadline
from ..dispatch import failure_summary
from ..failures import RepeatTracker
from ..ledger import Claim
from ..orchestrator import NeedsOrchestrator
from ..reviewstate import ReviewState
from ..rounds import partition_dispatchable
from ..runmeta_contract import JUDGING_MODES, any_friend_succeeded
from ..runstore import RunStore
from ..snapshots import SnapshotIdentity, history_first_rounds
from ..themes import ThemeProposal
from ..verdicts import next_streak, round_is_dry
from ..verdictschema import schema_path as verdict_schema_path
from .critique import CritiqueOutcome
from .crossexam import CrossexamOutcome
from .environment import Revision, extend_unique, reconcile_snapshot_scope
from .haltstate import loop_position
from .resume import ResumedStep
from .runmeta import _base_meta, loop_is_done
from .runwarnings import warn_doc_scope
from .setup import RunSetup


def _dispatch_error_detail(error: BaseException) -> str:
    """One bounded representation for fresh and resumed dispatch stops."""
    return f"{type(error).__name__}: {failure_summary(str(error))}"


@dataclass(frozen=True)
class RunHooks:
    """Module-level run callables captured at `cmd_run` entry for test monkeypatching."""

    freeze_revision: Callable[..., Revision]
    resume_iteration: Callable[..., ResumedStep]
    run_critique: Callable[..., tuple[CritiqueOutcome, list[Claim], int]]
    run_rounds: Callable[..., CrossexamOutcome]
    write_request: Callable[..., Path]
    write_halt: Callable[..., Any]
    finish_run: Callable[..., int]


@dataclass
class RunContext:
    """Immutable run-scoped configuration established before entering the loop."""

    args: argparse.Namespace
    artifact: Path
    run_id: str
    store: RunStore
    review: ReviewState
    setup: RunSetup
    authority_policy: AuthorityPolicy
    schema_file: Path
    invocation_started_at: str
    repository_scope_mode: str | None
    repository_scope_audit: str | None
    review_context: dict[str, Any] | None
    max_iterations: int
    first_iteration: int
    budget: Budget
    tracker: RepeatTracker
    now: Callable[[], float]

    def track_pool(self, pool: concurrent.futures.ThreadPoolExecutor | None) -> None:
        self.setup.active_pool[0] = pool


@dataclass
class RunLoopState:
    """Mutable accumulators carried across loop iterations and into halt/finalization."""

    specs: list[FriendSpec]
    repo_root: Path | None
    frozen: Path
    digest: str
    artifact_text: str
    snapshot: SnapshotIdentity
    snapshot_history: list[SnapshotIdentity]
    snapshot_sha: str | None
    warning_seen: bool
    resume_dir: Path | None
    downgrades: list[str]
    all_claims: list[Claim] = field(default_factory=list)
    friends_meta: list[dict[str, Any]] = field(default_factory=list)
    counter: int = 0
    successful_friend_ids: list[str] = field(default_factory=list)
    theme_proposals: list[ThemeProposal] = field(default_factory=list)
    produced_new_themes: bool = False
    # The reviewed artifact's size when round 1 ran: the denominator the
    # token estimate (#7) divides round-1 usage by. Fixed at start, because
    # a loop's later revisions are not what round 1 reviewed.
    artifact_bytes: int = 0
    any_success: bool = False
    succeeded_friends: int | None = None
    auth_abort: str | None = None
    dispatch_error: str | None = None
    cross: CrossexamOutcome | None = None
    carry_over: CrossexamOutcome | None = None
    last_digest: str | None = None
    streak: int = 0
    iterations_run: int = 0
    halted_dry: bool = False
    halted_failed: bool = True
    # Whether the most recent critique round lacked a complete independent
    # review. Unlike halted_failed (loop streaks only), crossexam and gate
    # carry this into the terminal outcome, claims or no claims.
    critique_incomplete: bool = False
    announced_skips: set[str] = field(default_factory=set)
    rounds_reached: int = 0
    loop_converged: bool = False
    loop_exhausted: bool = False
    current_iteration: int = 1
    current_base_round: int = 1
    # The global round that first reviewed each snapshot_history entry, so a
    # finding's round maps to the revision it reviewed (None: not recorded).
    snapshot_first_rounds: list[int | None] = field(default_factory=list)

    def begin_iteration(self, iteration: int, base_round: int) -> None:
        """Reset per-iteration halt defaults and record current loop coordinates."""
        self.current_iteration = iteration
        self.current_base_round = base_round
        self.halted_dry = False
        self.halted_failed = True

    def build_meta(self, ctx: RunContext) -> dict[str, Any]:
        """Build the run.json metadata payload consistently for halt and completion."""
        meta = _base_meta(
            ctx.args,
            ctx.artifact,
            self.digest,
            self.friends_meta,
            self.downgrades,
            self.specs,
            self.snapshot,
            self.snapshot_history,
            ctx.authority_policy,
            preset=ctx.setup.resolved.preset,
            roster_source=ctx.setup.resolved.source,
            env_withheld=ctx.setup.env_withheld,
            started_at=ctx.invocation_started_at,
            theme_proposals=self.theme_proposals,
            produced_new_themes=self.produced_new_themes,
            detected_host=ctx.setup.resolved.detected_host,
            effective_include_self=ctx.setup.resolved.effective_include_self,
            repository_scope_mode=ctx.repository_scope_mode,
            qualification=ctx.setup.resolved.qualification,
            snapshot_first_rounds=self.snapshot_first_rounds,
        )
        meta["artifact_bytes"] = self.artifact_bytes
        ctx.budget.tokens.spend(self.friends_meta)
        meta["token_budget"] = ctx.budget.tokens.payload()
        if ctx.review_context is not None:
            meta["review_context"] = ctx.review_context
        if ctx.repository_scope_audit is not None:
            meta["repository_scope_audit"] = ctx.repository_scope_audit
        return meta


def _init_loop_state(
    *,
    args: argparse.Namespace,
    review: ReviewState,
    specs: list[FriendSpec],
    repo_root: Path | None,
    frozen: Path,
    digest: str,
    artifact_text: str,
    snapshot: SnapshotIdentity,
    snapshot_history: list[SnapshotIdentity],
    warning_seen: bool,
    resume_dir: Path | None,
    resume_meta: dict[str, Any] | None,
    downgrades: list[str],
) -> tuple[int, RunLoopState]:
    """Initialize mutable loop accumulators and compute the loop re-entry position."""
    first_iteration, streak, carry_over = loop_position(args, review, resume_dir is not None)
    announced_skips = {
        str(row["name"])
        for row in (resume_meta or {}).get("friends", [])
        if isinstance(row, dict)
        and isinstance(row.get("name"), str)
        and str(row.get("status", "")).startswith("skipped: ")
    }
    if carry_over is not None:
        announced_skips.update(carry_over.dropped)
    state = RunLoopState(
        specs=specs,
        repo_root=repo_root,
        frozen=frozen,
        digest=digest,
        artifact_text=artifact_text,
        artifact_bytes=len(artifact_text.encode("utf-8")),
        snapshot=snapshot,
        snapshot_history=snapshot_history,
        snapshot_sha=snapshot.commit,
        warning_seen=warning_seen,
        resume_dir=resume_dir,
        downgrades=downgrades,
        successful_friend_ids=list(getattr(args, "_resume_successful_friend_ids", [])),
        theme_proposals=list(getattr(args, "_resume_theme_proposals", [])),
        produced_new_themes=bool(getattr(args, "_resume_produced_new_themes", False)),
        any_success=bool(getattr(args, "_resume_any_success", False)),
        succeeded_friends=(
            int(getattr(args, "_resume_succeeded_friends", 0)) if resume_dir is not None else None
        ),
        carry_over=carry_over,
        streak=streak,
        iterations_run=int(getattr(args, "_resume_iterations_run", 0)),
        announced_skips=announced_skips,
        rounds_reached=int(getattr(args, "_resume_rounds_run", 0)),
        current_iteration=first_iteration,
        current_base_round=(first_iteration - 1) * args.max_rounds + 1,
        snapshot_first_rounds=(
            history_first_rounds(resume_meta, snapshot_history)
            if resume_meta is not None
            else [1] * len(snapshot_history)
        ),
    )
    return first_iteration, state


def _prepare_iteration_specs_and_revision(
    ctx: RunContext,
    state: RunLoopState,
    hooks: RunHooks,
    iteration: int,
    resuming_iteration: bool,
) -> list[FriendSpec] | None:
    """Check iteration ceilings, cap friend deadlines, and freeze the artifact revision."""
    # A friend that has used its per-friend token cap is disabled first, so
    # neither ceiling below counts a friend that will not be dispatched.
    ctx.budget.tokens.spend(state.friends_meta)
    ctx.budget.tokens.disable_capped(state.specs, ctx.tracker)
    dispatchable, _skipped = partition_dispatchable(state.specs, ctx.tracker)
    if not resuming_iteration and ctx.budget.would_exceed_calls(len(dispatchable)):
        ctx.budget.exhaust(
            f"--max-calls={ctx.budget.max_calls} reached before iteration "
            f"{iteration}'s critique round"
        )
        return None
    if not resuming_iteration and ctx.budget.would_exceed_tokens(
        dispatchable, f"round {state.current_base_round} (critique)", critique=True
    ):
        return None
    if not resuming_iteration and ctx.budget.out_of_time(ctx.now()):
        ctx.budget.exhaust(f"--max-wall-clock reached before iteration {iteration}")
        return None
    # A friend may not outlive the ceiling it was dispatched under.
    round_specs = (
        state.specs
        if resuming_iteration
        else within_deadline(state.specs, ctx.budget.seconds_left(ctx.now()))
    )
    if not round_specs:
        ctx.budget.exhaust(f"--max-wall-clock leaves no usable time for iteration {iteration}")
        return None

    revision = hooks.freeze_revision(
        ctx.store,
        ctx.artifact,
        state.frozen,
        state.digest,
        state.resume_dir is not None or ctx.review_context is not None,
        state.last_digest,
        state.snapshot,
        iteration,
        artifact_bound_to_snapshot=ctx.repository_scope_mode != "explicit",
        predecessor_uses_artifact_hash=ctx.repository_scope_mode == "explicit",
        abort_event=ctx.setup.abort_event,
    )
    state.frozen, state.digest = revision.frozen, revision.digest
    state.artifact_text = revision.text
    if revision.identity != state.snapshot:
        state.snapshot = revision.identity
        state.snapshot_history.append(state.snapshot)
        state.snapshot_first_rounds.append(state.current_base_round)
    state.repo_root, state.specs = reconcile_snapshot_scope(
        ctx.artifact, state.snapshot, state.specs, state.downgrades
    )
    _, round_specs = reconcile_snapshot_scope(
        ctx.artifact, state.snapshot, round_specs, state.downgrades
    )
    state.warning_seen = warn_doc_scope(ctx.artifact, state.downgrades, state.warning_seen)
    state.snapshot_sha = state.snapshot.commit
    if revision.downgrade is not None:
        state.downgrades.append(revision.downgrade)
        state.carry_over = None
    state.last_digest = revision.digest
    return round_specs


def _execute_resumed_iteration(
    ctx: RunContext,
    state: RunLoopState,
    hooks: RunHooks,
    iteration: int,
    base_round: int,
    round_specs: list[FriendSpec],
) -> bool:
    """Resume a halted iteration; return True to continue loop, False to break."""
    step = hooks.resume_iteration(
        ctx.args,
        ctx.store,
        ctx.review,
        round_specs,
        ctx.setup.registry,
        ctx.setup.fake_cmd,
        state.frozen,
        state.artifact_text,
        state.repo_root,
        state.snapshot_sha,
        ctx.setup.abort_event,
        ctx.budget,
        base_round,
        ctx.track_pool,
        state.streak,
        prior=state.carry_over,
        tracker=ctx.tracker,
        keep=ctx.args.keep,
        extra_args=ctx.setup.extra_args,
        pass_env=tuple(ctx.args.pass_env),
        reporter=ctx.setup.reporter,
        final_block=(ctx.args.mode != "loop" or iteration == ctx.max_iterations),
        authority_policy=ctx.authority_policy,
        announced_skips=state.announced_skips,
        now=ctx.now,
    )
    resumed = step.resumed
    state.all_claims = resumed.claims
    state.friends_meta.extend(resumed.friends_meta)
    extend_unique(state.downgrades, resumed.downgrades)
    state.cross = resumed.cross or state.carry_over
    state.carry_over = state.cross
    # From the ledger, not from len(all_claims): canonical reconstruction
    # drops claims a merge retired, so counting the live set re-issues ids.
    state.counter = resumed.counter
    state.any_success = (
        state.any_success
        or bool(state.successful_friend_ids)
        or bool(resumed.extracted_claims)
        or (resumed.cross is not None and any_friend_succeeded(resumed.cross.friends_meta))
    )
    state.succeeded_friends = int(getattr(ctx.args, "_resume_succeeded_friends", 0))
    resume_meta = getattr(ctx.args, "_resume_meta", {}) or {}
    state.critique_incomplete = bool(resume_meta.get("halted_critique_incomplete", False))
    state.iterations_run = iteration
    state.rounds_reached = max(state.rounds_reached, base_round)
    state.streak = step.streak
    if resumed.cross is not None and resumed.cross.dispatch_error is not None:
        state.dispatch_error = _dispatch_error_detail(resumed.cross.dispatch_error)
        return False
    if resumed.cross is not None and resumed.cross.auth_abort is not None:
        state.auth_abort = resumed.cross.auth_abort
        return False
    if ctx.budget.out_of_time(ctx.now()):
        ctx.budget.exhaust(f"--max-wall-clock reached after resuming iteration {iteration}")
        return False
    if step.done or loop_is_done(
        state.streak,
        state.all_claims,
        state.cross,
        independent_friend_keys(partition_dispatchable(state.specs, ctx.tracker)[0]),
    ):
        state.loop_converged = True
        return False
    state.resume_dir = None
    return True


def _execute_fresh_iteration(
    ctx: RunContext,
    state: RunLoopState,
    hooks: RunHooks,
    iteration: int,
    base_round: int,
    round_specs: list[FriendSpec],
) -> bool:
    """Run one fresh critique + optional judging block; return True to continue loop."""
    critique, state.all_claims, state.counter = hooks.run_critique(
        round_specs,
        base_round,
        state.all_claims,
        state.counter,
        state.artifact_text,
        ctx.store,
        ctx.review,
        ctx.setup.registry,
        ctx.setup.fake_cmd,
        ctx.schema_file,
        state.frozen,
        state.repo_root,
        state.snapshot_sha,
        ctx.setup.abort_event,
        on_pool=ctx.track_pool,
        allow_unsandboxed=ctx.args.allow_unsandboxed_friend,
        tracker=ctx.tracker,
        keep=ctx.args.keep,
        extra_args=ctx.setup.extra_args,
        pass_env=tuple(ctx.args.pass_env),
        merge=ctx.args.merge,
        run_id=ctx.run_id,
        reporter=ctx.setup.reporter,
        authority_policy=ctx.authority_policy,
        announced_skips=state.announced_skips,
    )
    ctx.budget.spend(critique.calls)
    ctx.budget.tokens.spend(critique.friends_meta)
    state.iterations_run = iteration
    state.rounds_reached = max(state.rounds_reached, base_round)
    state.friends_meta.extend(critique.friends_meta)
    extend_unique(state.downgrades, critique.downgrades)
    state.any_success = state.any_success or critique.any_success
    # The most recent fresh critique round's count, not a running total.
    state.succeeded_friends = critique.succeeded_friends
    state.successful_friend_ids = list(critique.successful_friend_ids)
    state.theme_proposals.extend(critique.theme_proposals)
    state.produced_new_themes = critique.produced_new_themes
    state.halted_dry = round_is_dry(
        not critique.produced_new_independent_themes,
        critique.independent_any_success and not critique.independent_any_failed,
    )
    state.halted_failed = critique.independent_any_failed or not critique.independent_any_success
    state.critique_incomplete = critique.independent_incomplete

    if critique.dispatch_error is not None:
        state.dispatch_error = _dispatch_error_detail(critique.dispatch_error)
        return False

    if critique.auth_abort is not None:
        # Deterministic: stop rather than ask for orchestrator
        # adjudication or judge with a broken roster.
        state.auth_abort = critique.auth_abort
        return False

    if ctx.args.merge == "orchestrator" and state.all_claims:
        # Stop and ask for judgment the runner cannot make.
        request = hooks.write_request(
            ctx.store.round_dir(base_round),
            ctx.run_id,
            base_round,
            state.all_claims,
            store=ctx.store,
        )
        raise NeedsOrchestrator(
            f"waiting for merge adjudication. Fill in {request}, save "
            "it as RESPONSE.json beside it, then re-run with --resume."
        )

    if ctx.args.mode in JUDGING_MODES and state.all_claims:
        cross = hooks.run_rounds(
            round_specs,
            state.all_claims,
            ctx.store,
            ctx.review,
            ctx.setup.registry,
            ctx.setup.fake_cmd,
            verdict_schema_path(ctx.store.run_dir),
            state.frozen,
            state.artifact_text,
            state.repo_root,
            state.snapshot_sha,
            ctx.setup.abort_event,
            ctx.budget,
            base_round + ctx.args.max_rounds - 1,
            attributed=ctx.args.attributed,
            on_pool=ctx.track_pool,
            now=ctx.now,
            first_round=base_round + 1,
            allow_unsandboxed=ctx.args.allow_unsandboxed_friend,
            tracker=ctx.tracker,
            keep=ctx.args.keep,
            extra_args=ctx.setup.extra_args,
            pass_env=tuple(ctx.args.pass_env),
            prior=state.carry_over,
            final_block=(ctx.args.mode != "loop" or iteration == ctx.max_iterations),
            reporter=ctx.setup.reporter,
            authority_policy=ctx.authority_policy,
            announced_skips=state.announced_skips,
        )
        state.cross = cross
        state.all_claims = cross.claims
        state.carry_over = cross
        state.rounds_reached = max(state.rounds_reached, cross.rounds_run)
        state.friends_meta.extend(cross.friends_meta)
        extend_unique(state.downgrades, cross.downgrades)
        if cross.dispatch_error is not None:
            state.dispatch_error = _dispatch_error_detail(cross.dispatch_error)
            return False
        if cross.auth_abort is not None:
            state.auth_abort = cross.auth_abort
            return False

    if ctx.args.mode != "loop":
        return False

    # The streak arithmetic. A failed round resets rather than counting.
    state.streak = next_streak(state.streak, failed=state.halted_failed, dry=state.halted_dry)
    active_specs, _policy_skips = partition_dispatchable(state.specs, ctx.tracker)
    if loop_is_done(
        state.streak, state.all_claims, state.cross, independent_friend_keys(active_specs)
    ):
        state.loop_converged = True
        return False
    return not ctx.budget.exhausted_by


def _execute_iteration(
    ctx: RunContext,
    state: RunLoopState,
    hooks: RunHooks,
    iteration: int,
) -> bool:
    """Execute one loop iteration; return True to continue, False to stop."""
    base_round = (iteration - 1) * ctx.args.max_rounds + 1
    state.begin_iteration(iteration, base_round)
    if ctx.setup.abort_event.is_set():
        return False
    resuming_iteration = state.resume_dir is not None and iteration == ctx.first_iteration
    round_specs = _prepare_iteration_specs_and_revision(
        ctx, state, hooks, iteration, resuming_iteration
    )
    if round_specs is None:
        return False
    if resuming_iteration:
        return _execute_resumed_iteration(ctx, state, hooks, iteration, base_round, round_specs)
    return _execute_fresh_iteration(ctx, state, hooks, iteration, base_round, round_specs)


def _handle_iteration_halt(
    ctx: RunContext,
    state: RunLoopState,
    hooks: RunHooks,
    halt: NeedsOrchestrator,
) -> None:
    """Persist resumable halt state when an iteration pauses for orchestrator input."""
    extraction_halt = halt.calls > 0
    if extraction_halt:
        ctx.budget.spend(halt.calls)
        state.rounds_reached = max(state.rounds_reached, state.current_base_round)
        state.friends_meta.extend(halt.friends_meta)
        extend_unique(state.downgrades, halt.downgrades)
        state.successful_friend_ids = list(halt.successful_friend_ids)
        state.theme_proposals.extend(halt.theme_proposals)
        state.produced_new_themes = halt.produced_new_themes
        state.any_success = state.any_success or any_friend_succeeded(halt.friends_meta)
        state.succeeded_friends = halt.succeeded_friends
        state.critique_incomplete = halt.critique_incomplete
    hooks.write_halt(
        ctx.args,
        ctx.store,
        state.build_meta(ctx),
        ctx.review,
        state.current_iteration,
        state.streak,
        state.carry_over,
        round_dry=state.halted_dry,
        round_failed=state.halted_failed,
        critique_incomplete=state.critique_incomplete,
        budget=ctx.budget,
        tracker=ctx.tracker,
        rounds_run=state.rounds_reached,
        active_elapsed_s=ctx.budget.elapsed(ctx.now()),
        successful_friend_ids=state.successful_friend_ids,
        succeeded_friends=state.succeeded_friends or 0,
        iteration_completed=not extraction_halt,
    )
    ctx.setup.reporter.run_finished("halted", "resume", duration_s=ctx.budget.elapsed(ctx.now()))


def _finalize_run(
    ctx: RunContext,
    state: RunLoopState,
    hooks: RunHooks,
    *,
    runtime_error: str | None,
) -> int:
    """Write terminal run artifacts and return the process exit code."""
    meta = state.build_meta(ctx)
    # Every mode, fresh or resumed, ends here: reconcile what was actually
    # spent, since no pre-round check follows the last round.
    if ctx.budget.settle_tokens(f"round {state.rounds_reached}"):
        meta["token_budget"] = ctx.budget.tokens.payload()
    return hooks.finish_run(
        ctx.args,
        ctx.store,
        meta,
        state.cross,
        ctx.setup.abort_signum["value"],
        state.any_success,
        state.succeeded_friends,
        state.successful_friend_ids,
        state.iterations_run,
        state.streak,
        state.downgrades,
        ctx.budget,
        state.rounds_reached,
        ctx.tracker,
        state.loop_converged,
        state.loop_exhausted,
        ctx.budget.elapsed(ctx.now()),
        auth_abort=state.auth_abort,
        runtime_error=runtime_error,
        reporter=ctx.setup.reporter,
        critique_incomplete=state.critique_incomplete,
    )
