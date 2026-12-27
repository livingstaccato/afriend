"""run.json's shape, and rebuilding a halted run's configuration from it.

Split from commands/run.py because its metadata contract is a separate concern.

**A resumed run restores deterministic configuration from the run directory.**
Security grants are the deliberate exception: metadata records them but can never confer
them, so the resuming command line must repeat each prior grant exactly.
"""

import argparse
import dataclasses
from datetime import UTC, datetime
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .. import stopadvice
from ..adapters import FriendSpec, independent_friend_keys
from ..authority import AuthorityPolicy
from ..ceilings import Budget
from ..errors import AfError, UsageError
from ..failures import RepeatTracker
from ..ledger import Claim
from ..qualification import DEFAULT_QUALIFICATION_POLICY, QUALIFICATION_POLICIES, Qualification
from ..report import render
from ..reviewcompleteness import from_friends
from ..reviewprofiles import names as review_profile_names, resolve as resolve_review_profile
from ..reviewstate import ReviewState
from ..runmeta_contract import (
    _RESUMABLE_ARGS as _RESUMABLE_ARGS,
    _SECURITY_GRANTS as _SECURITY_GRANTS,
    CURRENT_SCHEMA_VERSION as CURRENT_SCHEMA_VERSION,
    IMPLEMENTED_MODES as IMPLEMENTED_MODES,
    JUDGING_MODES as JUDGING_MODES,
    _frozen_host_context as _frozen_host_context,
    _normalize_saved_grants as _normalize_saved_grants,
    _validate_saved_grant as _validate_saved_grant,
    _validate_saved_setting as _validate_saved_setting,
    _validated_roster_entries as _validated_roster_entries,
)
from ..runstore import RunStore
from ..sessionconfig import load as load_session_config
from ..snapshots import SnapshotIdentity, record_snapshot
from ..themes import MAX_THEME_PROPOSALS, ThemeProposal, bounded_theme_metadata
from ..trust import MODEL_RE
from ..usage import summarize as summarize_usage
from ..verdicts import judges_for, loop_should_terminate
from .exits import decide_exit
from .runmeta_checkpoint import _checkpoint_themes as _checkpoint_themes
from .runmeta_outcome import (
    _terminal_event_summary,
    build_terminal_outcome,
    finalize_meta,
    run_summary,
)
from .runmeta_restore import restore_args as _restore_args
from .runmeta_schema import validated_meta as validated_meta

if TYPE_CHECKING:
    from ..progress import Progress
    from .crossexam import CrossexamOutcome


def _base_meta(
    args: argparse.Namespace,
    artifact: Path,
    digest: str,
    friends_meta: list[dict[str, Any]],
    downgrades: list[str],
    specs: list[FriendSpec],
    snapshot: SnapshotIdentity,
    snapshot_history: list[SnapshotIdentity],
    authority_policy: AuthorityPolicy,
    preset: str = "inherit",
    roster_source: str | None = None,
    env_withheld: list[str] | None = None,
    started_at: str | None = None,
    theme_proposals: list[ThemeProposal] | None = None,
    produced_new_themes: bool = False,
    detected_host: str | None = None,
    effective_include_self: bool | None = None,
    repository_scope_mode: str | None = "automatic",
    qualification: Qualification | None = None,
    snapshot_first_rounds: list[int | None] | None = None,
) -> dict[str, Any]:
    """run.json's common fields.

    `invocation` and `roster` exist for --resume: deterministic settings are
    rebuilt from here because a resume has to produce the same run from the
    same response. Invocation-local security grants are only audited here; resume
    validates them against an exact, explicit command-line re-assertion.
    """
    meta: dict[str, Any] = {
        "schema_version": CURRENT_SCHEMA_VERSION,
        "lifecycle_state": "running",
        "started_at": started_at or _finished_at(),
        "mode": args.mode,
        "profile": getattr(args, "profile", None),
        # The preset ACTUALLY used, not the flag: it defaults per mode (gate
        # defaults to thorough), so printing the flag would report
        # `None` for a run that emitted high-effort flags everywhere.
        "preset": preset,
        "roster_source": roster_source,
        "merge": args.merge,
        "artifact": artifact.name,
        "artifact_path": str(stable_artifact_path(artifact)),
        "artifact_hash": digest,
        "friends": friends_meta,
        "external_tool_policy": authority_policy.audit_summary,
        # Every effective grant, and where each came from: this run's flag,
        # the user provider configuration, or a review profile. The flag
        # grants alone are `invocation.allow_external_tools`.
        "external_tool_grants": list(authority_policy.effective_grants),
        "external_tool_grant_sources": authority_policy.grant_sources(),
        "downgrades": downgrades,
        "invocation": {
            "artifact": str(artifact),
            "friend": list(args.friend),
            **{name: getattr(args, name, None) for name in _RESUMABLE_ARGS},
            **{
                name: (
                    list(authority_policy.allowed_providers)
                    if name == "allow_external_tools"
                    else getattr(args, name, default)
                )
                for name, (_type, default) in _SECURITY_GRANTS.items()
            },
        },
        "roster": [dataclasses.asdict(s) for s in specs],
        # Names of environment variables withheld from confined friends.
        # NAMES ONLY -- a run directory that recorded the values to prove
        # they were protected would be the leak it exists to prevent.
        "env_withheld": env_withheld or [],
        "theme_proposals": [
            proposal.to_dict() for proposal in (theme_proposals or [])[:MAX_THEME_PROPOSALS]
        ],
        "produced_new_themes": produced_new_themes,
    }
    if qualification is not None:
        meta["qualification"] = {
            "policy": qualification.policy,
            "qualified": qualification.qualified,
            "qualifying_names": list(qualification.qualifying_names),
            "provider_families": list(qualification.provider_families),
            "reason": qualification.reason,
        }
    if repository_scope_mode is not None:
        meta["repository_scope_mode"] = repository_scope_mode
    if effective_include_self is not None:
        meta["detected_host"] = detected_host
        meta["effective_include_self"] = effective_include_self
    # The nested form is authoritative. The final two fields written by
    # record_snapshot remain for v0.2 readers such as `afriend resolve`.
    record_snapshot(meta, snapshot, snapshot_history, snapshot_first_rounds)
    return bounded_theme_metadata(meta)


def stable_artifact_path(artifact: Path) -> Path:
    """Return an absolute invocation path without following the final symlink."""
    return artifact.parent.resolve() / artifact.name


def _validate_positive(name: str, value: object) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        option = name.replace("_", "-")
        raise UsageError(f"--{option}={value!r}: expected a positive integer")


def _resolve_fresh_profile(args: argparse.Namespace) -> None:
    """Apply the safe profile default before any run state can be created."""
    requested = getattr(args, "profile", None)
    config = load_session_config()
    profile_name = requested if requested is not None else config.default_profile
    profile = resolve_review_profile(profile_name, config.profiles)
    if profile is None:
        known = ", ".join(review_profile_names())
        raise UsageError(f"unknown review profile {profile_name!r}; known profiles: {known}")
    args.profile = profile.name
    # Parser-created namespaces carry this false default. Library callers
    # that construct a Namespace themselves already supplied ``mode`` and
    # retain that explicit setting for backward compatibility.
    if not getattr(args, "_mode_explicit", True):
        args.mode = profile.mode
    explicit: set[str] = set(getattr(args, "_profile_settings_explicit", set()))
    for field, value in profile.settings.items():
        if field == "allow_external_tools":
            # A standing grant, kept apart from this run's own flags so
            # run.json can say which one granted (see grants.py).
            assert isinstance(value, (list, tuple))
            args._profile_external_tools = tuple(value)
            continue
        target = "lens" if field == "lenses" else field
        if field == "max_tokens" and target not in explicit:
            # Recorded so run.json can say which setting the budget came from.
            args.max_tokens_source = f"profile {profile.name}"
        if target not in explicit:
            if field == "lenses":
                assert isinstance(value, (list, tuple))
                setattr(args, target, list(value))
            else:
                setattr(args, target, value)


def validate_run_args(args: argparse.Namespace) -> tuple[argparse.Namespace, Path]:
    """Everything that can be refused before a single friend is dispatched.

    Grouped here so the refusals read as one list. Each exists because the
    alternative is a run that looks like it worked: a crossexam with no
    judging round, a loop that halts per iteration into state this build
    cannot reconstruct, a mode nothing implements.
    """
    if getattr(args, "repo", None) is not None and args.resume is not None:
        raise UsageError(
            "--repo cannot be used with --resume; the saved run fixes repository scope"
        )
    if args.resume:
        # Deterministic configuration comes from the run directory. Security
        # grants are checked against this invocation inside _restore_args and
        # are never restored from metadata.
        args = _restore_args(args)
    else:
        _resolve_fresh_profile(args)
    if getattr(args, "qualification_policy", None) is None:
        args.qualification_policy = DEFAULT_QUALIFICATION_POLICY
    if args.qualification_policy not in QUALIFICATION_POLICIES:
        raise UsageError(f"unknown qualification policy {args.qualification_policy!r}")
    for name in (
        "timeout",
        "max_friends",
        "max_calls",
        "max_wall_clock",
        "max_loop_iterations",
        "max_tokens",
        "require_friends",
    ):
        value = getattr(args, name, None)
        if value is not None:
            _validate_positive(name, value)
    if args.max_rounds < 1:
        raise UsageError("--max-rounds must be at least 1 (a positive integer)")
    if args.model is not None and MODEL_RE.fullmatch(args.model) is None:
        raise UsageError(f"invalid model {args.model!r}: must match {MODEL_RE.pattern!r}")
    if not args.artifact:
        raise UsageError("an artifact path is required (or --resume RUN_ID)")
    artifact = Path(args.artifact)
    if not args.resume and not artifact.is_file():
        raise UsageError(f"artifact not found: {artifact}")
    if args.mode not in IMPLEMENTED_MODES:
        raise UsageError(
            f"mode {args.mode!r} is not implemented yet; "
            f"available: {', '.join(sorted(IMPLEMENTED_MODES))}"
        )
    if args.max_rounds < 2 and args.mode in JUDGING_MODES:
        # Round 1 is the critique round; judging starts at round 2. A
        # crossexam capped at one round is a report with a misleading name.
        raise UsageError(
            f"--max-rounds={args.max_rounds} leaves no judging round for "
            f"--mode {args.mode} (round 1 is the critique round; judging "
            "starts at round 2). Use --mode report, or --max-rounds 2 or more."
        )
    return args, artifact


def unresolved_loop_states(claims: list[Any], cross: Any, roster: list[str]) -> list[str]:
    """Claim states a loop actually terminates on.

    Two kinds of claim are excluded, both for the same reason: a further
    iteration cannot change them, so waiting on them forces every loop to
    its ceiling -- the failure the termination rule exists to prevent,
    arriving through two more doors.

    Advisory claims, because their lens deliberately does not demand a
    failure scenario. And claims with no independent judge on the roster,
    which stay `unproven` however many iterations run.
    """
    if cross is None:
        return []
    advisory = {c.id for c in claims if c.advisory}
    by_id = {c.id: c for c in claims}
    states = []
    for cid, state in cross.states.items():
        if cid in advisory:
            continue
        claim = by_id.get(cid)
        # A claim every friend co-authored has no independent judge, so no
        # further iteration can move it off `unproven` -- waiting for it is
        # waiting forever, and the loop ran to its iteration ceiling doing
        # exactly that. It is still reported, and still blocks a gate; it
        # just cannot be what a loop is waiting for. (An amended claim's
        # successor inherits both the author's and the amenders' origins,
        # which on a two-friend roster is the whole roster.)
        if claim is not None and not judges_for(claim, roster):
            continue
        states.append(state)
    return states


def loop_is_done(streak: int, claims: list[Any], cross: Any, roster: list[str]) -> bool:
    """The termination test, asked the same way from both places a loop
    iteration can end -- a normal one, and one resumed after an orchestrator
    halt. They drifted apart while there was a copy in each."""
    return loop_should_terminate(streak, unresolved_loop_states(claims, cross, roster))


def _finished_at() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def _bound_exceeded(exc: BaseException) -> str:
    """The metadata node bound is deliberate and symmetric with the reader
    (runstore's writers and resumevalidation both enforce it), so a run wide
    enough to exceed it must fail -- but as a diagnosable error naming the
    remedy, not a bare traceback that discards the terminal run.json and
    report.md after the review has been paid for."""
    return (
        f"this run's metadata exceeds the bound run.json is written under: {exc}. "
        "The friend output and ledger on disk are intact; narrow the roster or "
        "lower --max-loop-iterations to write a terminal report for it."
    )


def finish_run(
    args: argparse.Namespace,
    store: RunStore,
    base_meta: dict[str, Any],
    cross: "CrossexamOutcome | None",
    abort_signum: int | None,
    any_success: bool,
    succeeded_friends: int | None,
    successful_friend_ids: list[str],
    iterations_run: int,
    streak: int,
    downgrades: list[str],
    budget: Budget,
    rounds_reached: int,
    tracker: RepeatTracker,
    loop_converged: bool,
    loop_exhausted: bool,
    active_elapsed_s: float,
    auth_abort: str | None = None,
    runtime_error: str | None = None,
    reporter: "Progress | None" = None,
    critique_incomplete: bool = False,
) -> int:
    """Wrap up a completed run: the gate's blocking claims, the finalized
    meta, run.json and report.md on disk, the printed path, and the exit
    code.

    Split out of cmd_run's tail for the same reason `finalize_meta` was:
    the function crossed the then-current line cap, and finishing a run is
    a self-contained concern separate from the loop that produced
    everything it wraps up.
    """
    # Reconstruct once from the durable ledger, then use this exact state for
    # both the gate decision and the report. Process-local accumulators must
    # not be able to disagree with what a resumed reader will observe.
    review = ReviewState.replay(store.ledger.records())
    review.copy_transition_warnings(downgrades)
    blocking: list[Claim] = []
    if args.mode == "gate":
        blocking = review.blocking(cross.states if cross else {})

    if critique_incomplete and args.mode in {"crossexam", "gate"}:
        note = (
            "critique round incomplete: an independent friend failed or none "
            f"answered, so this {args.mode} run cannot complete or clear"
        )
        if note not in downgrades:
            downgrades.append(note)
    meta = finalize_meta(
        base_meta,
        budget=budget,
        downgrades=downgrades,
        cross=cross,
    )
    meta["successful_friend_ids"] = list(successful_friend_ids)
    # The independent count, not len() of the list above -- the list includes
    # an advisory host, quorum does not.
    meta["succeeded_friends"] = succeeded_friends if succeeded_friends is not None else 0
    meta["required_friends"] = args.require_friends
    meta["active_elapsed_s"] = active_elapsed_s
    review_completeness = from_friends(meta.get("friends", []))
    if review_completeness is not None:
        meta["review_completeness"] = review_completeness
    meta["token_usage"] = summarize_usage(meta.get("friends", []))
    finished_at = _finished_at()
    started_at = str(meta.get("started_at", finished_at))
    roster_specs = [
        FriendSpec(**entry) for entry in base_meta.get("roster", []) if isinstance(entry, dict)
    ]
    active_roster_specs = [spec for spec in roster_specs if not tracker.is_disabled(spec.name)]
    eligible_roster = independent_friend_keys(active_roster_specs) if roster_specs else None
    outcome, quorum_failed = build_terminal_outcome(
        mode=args.mode,
        cross=cross,
        loop_exhausted=loop_exhausted,
        loop_converged=loop_converged,
        any_success=any_success,
        auth_abort=auth_abort,
        abort_signum=abort_signum,
        runtime_error=runtime_error,
        require_friends=args.require_friends,
        succeeded_friends=succeeded_friends,
        critique_incomplete=critique_incomplete,
        blocking_ids=[claim.id for claim in blocking],
        started_at=started_at,
        finished_at=finished_at,
        active_elapsed_s=active_elapsed_s,
        iterations_run=iterations_run,
        rounds_reached=rounds_reached,
        streak=streak,
        repeat_tracker=tracker.snapshot(),
        budget=budget,
        claims=review.claims,
        roster=eligible_roster,
    )
    # Finalization adds fields after the fresh base was bounded. Refit both
    # before RunOutcome validates its input and after it adds terminal fields.
    # The metadata node bound is deliberate and symmetric with the reader
    # (runstore's writers and resumevalidation both enforce it), so a run wide
    # enough to exceed it must fail -- but it must fail as a diagnosable error,
    # not as a bare ValueError traceback out of cli.main, which is what
    # discarded the terminal run.json AND report.md after the entire review had
    # already been paid for.
    # `outcome.apply` is deliberately OUTSIDE the bound handler. It runs
    # RunOutcome's own validation -- `_thaw_json(self.repeat_tracker, ...)`
    # and friends -- which raises ValueError/TypeError for a structurally
    # invalid or non-JSON-safe value. That is a defect in how this run's
    # state was assembled, not a size problem, and reporting it as one told
    # the operator to "narrow the roster or lower --max-loop-iterations":
    # the wrong cause and a remedy that cannot work. Both still have to be
    # caught, because a bare traceback out of cli.main discards the terminal
    # run.json AND report.md after the whole review has been paid for.
    try:
        meta = bounded_theme_metadata(meta)
    except (RecursionError, TypeError, ValueError) as exc:
        raise AfError(_bound_exceeded(exc)) from exc
    try:
        applied = outcome.apply(meta)
    except (RecursionError, TypeError, ValueError) as exc:
        raise AfError(
            f"this run's outcome could not be recorded: {exc}. The friend output and "
            "ledger on disk are intact. This is an invalid run state rather than a "
            "size limit, so narrowing the roster or lowering --max-loop-iterations "
            "will not change it."
        ) from exc
    try:
        meta = bounded_theme_metadata(applied)
    except (RecursionError, TypeError, ValueError) as exc:
        raise AfError(_bound_exceeded(exc)) from exc
    report = render(
        review,
        meta,
        states=cross.states if cross else None,
    )
    store.write_terminal_artifacts(meta, report)
    if reporter is not None:
        event_status, next_action = _terminal_event_summary(outcome.stop_reason.value)
        reporter.run_finished(
            event_status,
            next_action,
            duration_s=outcome.duration_s,
            summary=run_summary(outcome, review, cross, len(blocking)),
        )
    if args.json:
        # The path is still what a shell pipeline wants; --json is for a
        # caller that would otherwise have to read run.json itself.
        print(json.dumps(meta, indent=2, sort_keys=True))
    else:
        print(store.run_dir)

    detail = runtime_error or auth_abort
    advice = stopadvice.for_run(meta) if outcome.ceiling_hit is not None else None
    shortfall = (
        f"only {succeeded_friends} of {args.require_friends} required friends "
        "produced a usable answer"
    )
    if detail is None and advice is not None:
        detail = f"{outcome.ceiling_hit} -- {advice[0].lower()}{advice[1:]}"
        if quorum_failed:
            # A higher limit does not bring back a friend that failed.
            detail += f"; {shortfall}"
    elif quorum_failed and outcome.exit_code == 12:
        detail = shortfall
    elif (
        detail is None
        and outcome.ceiling_hit is None
        and getattr(args, "failure_summary", "terminal") == "terminal"
        and review_completeness is not None
    ):
        message = review_completeness["message"]
        assert isinstance(message, str)
        detail = message
    exit_code = decide_exit(outcome, detail=detail)
    return exit_code
