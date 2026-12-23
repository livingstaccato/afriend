"""`afriend run --mode report`: dispatch an artifact to every resolved
friend in parallel and merge their claims into one report.

Split out of cli.py.
"""

import argparse
import dataclasses
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
import signal
import time
from typing import Any
import uuid

from ..adapters import FriendSpec
from ..authority import AuthorityPolicy, ExternalToolPolicy
from ..ceilings import Budget, derive_max_calls, warn_if_unreachable
from ..claimschema import schema_path
from ..errors import AfError
from ..estimate import roster_estimates
from ..failures import RepeatTracker
from ..orchestrator import NeedsOrchestrator, write_request
from ..reviewstate import ReviewState
from ..runstore import RunStore, default_root
from ..snapshots import (
    history_from_meta,
    record_snapshot,
    resume_frozen_artifact,
    select_snapshot,
)
from ..tokenbudget import TokenLedger
from .critique import run_critique
from .crossexam import run_rounds
from .environment import (
    clock_offset,
    extend_unique,
    freeze_revision,
    reconcile_snapshot_scope,
)
from .haltstate import write_halt
from .resume import resume_iteration
from .reviewcontext import (
    REVIEW_CONTEXT_MANIFEST_PATH as _REVIEW_CONTEXT_MANIFEST_PATH,
    CapturedReviewContext,
    capture_artifact_input,
    doc_scope_note as _review_context_doc_scope_note,
    read_artifact_text as _read_artifact_text,
    resume_review_context as _resume_review_context,
)
from .run_loop import (
    RunContext,
    RunHooks,
    RunLoopState,
    _dispatch_error_detail as _dispatch_error_detail,
    _execute_iteration,
    _finalize_run,
    _handle_iteration_halt,
    _init_loop_state,
)
from .runmeta import finish_run, validate_run_args
from .runwarnings import warn_doc_scope
from .scopeanchor import _validate_repository_scope_anchor, resolve_repository_scope
from .setup import RunSetup, prepare_run


def _current_hooks() -> RunHooks:
    """Bind current module globals so test monkeypatches on `commands.run` apply."""
    return RunHooks(
        freeze_revision=freeze_revision,
        resume_iteration=resume_iteration,
        run_critique=run_critique,
        run_rounds=run_rounds,
        write_request=write_request,
        write_halt=write_halt,
        finish_run=finish_run,
    )


@dataclass
class _StoreInputs:
    """Validated store-level inputs ready for snapshot selection and loop setup."""

    args: argparse.Namespace
    artifact: Path
    resume_dir: Path | None
    resume_meta: dict[str, Any] | None
    specs: list[FriendSpec]
    authority_policy: AuthorityPolicy
    downgrades: list[str]
    invocation_started_at: str
    frozen: Path
    digest: str
    review_context: dict[str, Any] | None


def _initialize_store_inputs(
    *,
    raw_args: argparse.Namespace,
    args: argparse.Namespace,
    artifact: Path,
    store: RunStore,
    setup: RunSetup,
    resume_dir: Path | None,
    captured_review_context: CapturedReviewContext | None,
    downgrades: list[str],
    invocation_started_at: str,
) -> _StoreInputs:
    """Re-validate resumed state under lock or freeze fresh artifact bytes before locking."""
    specs = setup.specs
    authority_policy = setup.authority_policy
    resume_meta = getattr(args, "_resume_meta", None) if resume_dir is not None else None
    if resume_dir is not None:
        # Re-read and re-validate run.json while holding the exclusive
        # lock so concurrent resumers cannot execute against stale
        # pre-lock state (such as a run that already transitioned to
        # terminal).
        args, artifact = validate_run_args(raw_args)
        resume_dir = getattr(args, "_resume_dir", None)
        resume_meta = getattr(args, "_resume_meta", None)
        assert resume_dir is not None and resume_meta is not None
        saved_downgrades = list(getattr(args, "_resume_downgrades", []))
        downgrades = []
        extend_unique(downgrades, [*saved_downgrades, *setup.downgrades])
        specs = list(getattr(args, "_resume_roster", specs))
        # The grants re-validated under the lock, keeping setup's ports.
        resumed = args._resume_authority_policy
        authority_policy = dataclasses.replace(
            authority_policy,
            allowed_providers=resumed.allowed_providers,
            standing_grants=resumed.standing_grants,
        )
        if isinstance(resume_meta.get("started_at"), str):
            invocation_started_at = str(resume_meta["started_at"])
        frozen = resume_frozen_artifact(resume_dir)
        review_context = _resume_review_context(store, resume_meta, frozen)
        # Resume selection below takes the hash from the validated saved
        # identity. This placeholder is never trusted or persisted.
        digest = ""
    else:
        review_context = None
        if captured_review_context is not None:
            review_context = captured_review_context.meta
            store.create_owned_bytes(
                store.run_dir / _REVIEW_CONTEXT_MANIFEST_PATH,
                captured_review_context.manifest_bytes,
            )
            frozen, digest = store.artifact_copy_bytes(
                artifact, captured_review_context.artifact_bytes
            )
        else:
            frozen, digest = store.artifact_copy(artifact)
        store.lock()
    return _StoreInputs(
        args=args,
        artifact=artifact,
        resume_dir=resume_dir,
        resume_meta=resume_meta,
        specs=specs,
        authority_policy=authority_policy,
        downgrades=downgrades,
        invocation_started_at=invocation_started_at,
        frozen=frozen,
        digest=digest,
        review_context=review_context,
    )


def _announce_estimates(
    setup: RunSetup,
    specs: list[FriendSpec],
    artifact_text: str,
    store: RunStore,
    *,
    budgeted: bool = False,
) -> dict[str, int]:
    """Print each friend's predicted token usage (#7), and return the
    estimates a token budget checks the critique round against (#22).

    Skipped when progress is off and no budget needs it, so a quiet,
    unbudgeted run does not scan history.
    """
    if not (setup.reporter.enabled or budgeted):
        return {}
    estimates = roster_estimates(
        specs, len(artifact_text.encode("utf-8")), store.root, exclude=store.run_dir.name
    )
    if setup.reporter.enabled:
        setup.reporter.token_estimates(estimates)
    return {e.name: e.tokens for e in estimates if e.tokens is not None}


def _token_ledger(
    args: argparse.Namespace, estimates: dict[str, int], resume_meta: dict[str, Any] | None
) -> TokenLedger:
    """The run's token budget, charged with what a halted process already spent."""
    ledger = TokenLedger(
        max_tokens=getattr(args, "max_tokens", None),
        source=getattr(args, "max_tokens_source", None),
        provider_caps=dict(getattr(args, "provider_max_tokens", None) or {}),
        critique_estimates=estimates,
    )
    if resume_meta is not None:
        ledger.spend(row for row in resume_meta.get("friends", []) if isinstance(row, dict))
    return ledger


def _prepare_run_context(
    *,
    raw_args: argparse.Namespace,
    args: argparse.Namespace,
    artifact: Path,
    run_id: str,
    store: RunStore,
    setup: RunSetup,
    resume_dir: Path | None,
    captured_review_context: CapturedReviewContext | None,
    downgrades: list[str],
    run_started: float,
    invocation_started_at: str,
) -> tuple[RunContext, RunLoopState]:
    """Finalize store initialization, snapshot selection, and initial loop state."""
    init = _initialize_store_inputs(
        raw_args=raw_args,
        args=args,
        artifact=artifact,
        store=store,
        setup=setup,
        resume_dir=resume_dir,
        captured_review_context=captured_review_context,
        downgrades=downgrades,
        invocation_started_at=invocation_started_at,
    )
    args = init.args
    artifact = init.artifact
    resume_dir = init.resume_dir
    resume_meta = init.resume_meta
    downgrades = init.downgrades

    repo_root, explicit_repo, repository_scope_mode, repository_scope_audit = (
        resolve_repository_scope(resume_meta, artifact, args.repo)
    )
    offset = clock_offset(downgrades)

    def now() -> float:
        return time.monotonic() + offset

    if resume_meta is not None:
        _validate_repository_scope_anchor(store, repository_scope_mode)
    setup.reporter.event_writer = store.events_writer()
    snapshot = select_snapshot(
        repo_root,
        init.frozen,
        init.digest,
        resume_meta,
        source_artifact=artifact if resume_meta is None and not explicit_repo else None,
        abort_event=setup.abort_event,
    )
    if (
        resume_meta is None
        and not explicit_repo
        and snapshot.repo_root is not None
        and not snapshot.artifact_bound_to_snapshot
    ):
        # An artifact reached through a link whose final target lies
        # outside its invocation repository has no Git blob to bind.
        # Preserve automatic doc-scope selection; only an explicit
        # `--repo` can intentionally create an unbound repo snapshot.
        snapshot = select_snapshot(None, init.frozen, init.digest, None)
    digest = snapshot.artifact_hash
    snapshot_history = (
        history_from_meta(resume_meta, snapshot) if resume_meta is not None else [snapshot]
    )
    if resume_meta is not None:
        # Hold verified snapshot metadata in memory until the normal
        # halt/completion write so read-only resume validation failures
        # never mutate saved state.
        verified_meta = dict(resume_meta)
        record_snapshot(verified_meta, snapshot, snapshot_history)
        if verified_meta != resume_meta:
            resume_meta = verified_meta
            args._resume_meta = verified_meta
    review = ReviewState.replay(store.ledger.records())
    review.copy_transition_warnings(downgrades)
    schema_file = schema_path(store.run_dir)
    artifact_text = _read_artifact_text(init.frozen)
    if init.review_context is not None and snapshot.repo_root is None:
        note = _review_context_doc_scope_note(init.review_context)
        if note not in downgrades:
            downgrades.append(note)

    repo_root, specs = reconcile_snapshot_scope(artifact, snapshot, init.specs, downgrades)
    setup.reporter.resolved_roster(
        specs,
        codex_user_config_may_apply=(
            init.authority_policy.for_provider("codex") is ExternalToolPolicy.ALLOW
        ),
        qualification=setup.resolved.qualification,
    )
    estimates = _announce_estimates(
        setup, specs, artifact_text, store, budgeted=getattr(args, "max_tokens", None) is not None
    )
    setup.reporter.run_started(
        args.mode,
        str(getattr(args, "profile", None) or "none"),
        "repo" if any(spec.scope == "repo" for spec in specs) else "doc",
        repository_scope_mode=repository_scope_mode,
        required=resume_meta is None,
    )
    setup.reporter.watch_command(run_id, store.root if args.out else None)
    warning_seen = warn_doc_scope(artifact, downgrades, False)

    # The ceilings, shared across every iteration of a `loop`.
    max_iterations = args.max_loop_iterations if args.mode == "loop" else 1
    budget = Budget(
        max_calls=(
            args.max_calls
            if args.max_calls is not None
            else derive_max_calls(len(specs), args.max_rounds, max_iterations)
        ),
        max_rounds=args.max_rounds,
        max_wall_clock_s=args.max_wall_clock,
        calls=int(getattr(args, "_resume_spent_calls", 0)),
        started=run_started,
        prior_elapsed_s=float(getattr(args, "_resume_active_elapsed_s", 0.0)),
        tokens=_token_ledger(args, estimates, resume_meta),
    )
    unreachable = warn_if_unreachable(len(specs), args.max_rounds, budget.max_calls, max_iterations)
    if unreachable:
        downgrades.append(unreachable)

    tracker = (
        RepeatTracker.restore(getattr(args, "_resume_meta", {}).get("repeat_tracker") or {})
        if resume_dir is not None
        else RepeatTracker()
    )
    first_iteration, state = _init_loop_state(
        args=args,
        review=review,
        specs=specs,
        repo_root=repo_root,
        frozen=init.frozen,
        digest=digest,
        artifact_text=artifact_text,
        snapshot=snapshot,
        snapshot_history=snapshot_history,
        warning_seen=warning_seen,
        resume_dir=resume_dir,
        resume_meta=resume_meta,
        downgrades=downgrades,
    )
    ctx = RunContext(
        args=args,
        artifact=artifact,
        run_id=run_id,
        store=store,
        review=review,
        setup=setup,
        authority_policy=init.authority_policy,
        schema_file=schema_file,
        invocation_started_at=init.invocation_started_at,
        repository_scope_mode=repository_scope_mode,
        repository_scope_audit=repository_scope_audit,
        review_context=init.review_context,
        max_iterations=max_iterations,
        first_iteration=first_iteration,
        budget=budget,
        tracker=tracker,
        now=now,
    )
    return ctx, state


def cmd_run(args: argparse.Namespace) -> int:
    raw_args = args
    args, artifact = validate_run_args(args)
    resume_dir = getattr(args, "_resume_dir", None)
    started_as_resume = resume_dir is not None
    captured_review_context: CapturedReviewContext | None = None
    artifact_text: str | None = None
    if resume_dir is None:
        artifact_text, captured_review_context = capture_artifact_input(artifact)

    setup = prepare_run(args, artifact_text=artifact_text)
    saved_downgrades = list(getattr(args, "_resume_downgrades", []))
    downgrades: list[str] = []
    extend_unique(downgrades, [*saved_downgrades, *setup.downgrades])
    store: RunStore | None = None
    try:
        # Raw, deliberately: the offset represents time that has ALREADY
        # passed, so it must not be added to the start as well or it would
        # cancel out and the ceiling would never be reached.
        run_started = time.monotonic()
        invocation_started_at = datetime.now(UTC).isoformat().replace("+00:00", "Z")
        if resume_dir is not None:
            run_id = resume_dir.name
            store = RunStore(resume_dir.parent, run_id, resume=True)
            store.lock()
        else:
            run_id = f"run-{time.strftime('%Y%m%dT%H%M%S')}-{uuid.uuid4().hex[:8]}"
            store = RunStore(Path(args.out) if args.out else default_root(), run_id)

        ctx, state = _prepare_run_context(
            raw_args=raw_args,
            args=args,
            artifact=artifact,
            run_id=run_id,
            store=store,
            setup=setup,
            resume_dir=resume_dir,
            captured_review_context=captured_review_context,
            downgrades=downgrades,
            run_started=run_started,
            invocation_started_at=invocation_started_at,
        )
        hooks = _current_hooks()

        # Any halt for the orchestrator must leave a resumable run behind.
        try:
            for iteration in range(ctx.first_iteration, ctx.max_iterations + 1):
                if not _execute_iteration(ctx, state, hooks, iteration):
                    break
            else:
                # A `for`-range ending is an observed fact distinct from
                # reaching the same iteration count through resume.
                state.loop_exhausted = (
                    ctx.args.mode == "loop"
                    and not ctx.setup.abort_event.is_set()
                    and state.auth_abort is None
                    and ctx.budget.exhausted_by is None
                )
        except NeedsOrchestrator as halt:
            _handle_iteration_halt(ctx, state, hooks, halt)
            raise
        except Exception as exc:
            if isinstance(exc, AfError):
                raise
            try:
                _finalize_run(ctx, state, hooks, runtime_error=f"{type(exc).__name__}: {exc}")
            except Exception as persistence_error:
                exc.add_note(f"terminal persistence also failed: {persistence_error}")
            raise

        return _finalize_run(ctx, state, hooks, runtime_error=state.dispatch_error)
    except Exception:
        # Initialization failures before a durable run.json exists must not
        # leave a fresh directory that looks resumable but explains nothing.
        # A resumed directory predates this process and is never removed.
        if (
            store is not None
            and not started_as_resume
            and not store.owned_regular_exists(store.run_dir / "run.json")
            and not store.holds_durable_work()
        ):
            store.remove_partial_run()
        raise
    finally:
        if store is not None:
            store.release_lock()
        # Stops the heartbeat thread and restores process-wide signal handlers.
        setup.reporter.close()
        for restored_sig, previous in setup.installed_handlers.items():
            signal.signal(restored_sig, previous)
