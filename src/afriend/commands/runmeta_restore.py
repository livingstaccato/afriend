"""Restore a halted run's frozen invocation and checkpoint state."""

import argparse
import dataclasses
from pathlib import Path

from .. import grants
from ..adapters import FriendSpec, load_adapters, validate_roster_entry_uniqueness
from ..authority import GRANT_SOURCE_RUN_FLAG, AuthorityPolicy
from ..errors import UsageError
from ..jsonio import load_json_object
from ..paths import ADAPTER_DIR
from ..readiness import can_be_host_provider
from ..runmeta_contract import (
    _RESUMABLE_ARGS,
    _SECURITY_GRANTS,
    JUDGING_MODES,
    _frozen_host_context,
    _normalize_saved_grants,
    _validate_saved_grant,
    _validate_saved_setting,
    _validated_roster_entries,
    any_friend_succeeded,
)
from ..runstore import default_root
from ..themes import ThemeProposal
from . import resumevalidation
from .checkpoint import (
    normalize_repeat_tracker,
    validate_lifecycle_and_snapshot,
)
from .runmeta_checkpoint import _normalized_checkpoint
from .runmeta_schema import validated_meta


def _find_run_dir(run_id: str, out: str | None) -> Path:
    """Accept a run id or the directory path `afriend run` printed."""
    candidate = Path(run_id)
    if candidate.is_dir():
        return candidate
    root = Path(out) if out else default_root()
    resolved = root / run_id
    if not resolved.is_dir():
        raise UsageError(f"cannot resume: no such run: {run_id!r} (looked in {root})")
    return resolved


def _check_grant_audit(meta: dict[str, object], saved_flags: list[str]) -> dict[str, str]:
    """The audited grants must agree with the saved invocation's flags.

    Returns every recorded grant and its source. A resume restores exactly
    these (grants.resumed_grants), each standing one only while its source
    still holds it; run.json never confers a grant by itself.
    """
    saved = meta.get("external_tool_grants", [])
    sources = meta.get("external_tool_grant_sources")
    if (
        isinstance(saved, list)
        and "*" in saved
        and isinstance(sources, dict)
        and sources.get("*") == GRANT_SOURCE_RUN_FLAG
    ):
        # Runs recorded the standing grants beside a global '*' before it
        # was recorded alone; '*' already covers them.
        saved, sources = ["*"], {"*": GRANT_SOURCE_RUN_FLAG}
    audit = _normalize_saved_grants(saved)
    if sources is None:
        # Written before standing grants existed: every grant was a flag.
        if audit != saved_flags:
            raise UsageError(
                "cannot resume: external_tool_grants disagrees with the saved invocation"
            )
        return dict.fromkeys(audit, GRANT_SOURCE_RUN_FLAG)
    if not isinstance(sources, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in sources.items()
    ):
        raise UsageError("cannot resume: external_tool_grant_sources must map names to sources")
    flagged = sorted(name for name, source in sources.items() if source == GRANT_SOURCE_RUN_FLAG)
    if flagged != saved_flags or sorted(sources) != audit:
        raise UsageError("cannot resume: external_tool_grants disagrees with the saved invocation")
    return dict(sources)


def restore_args(args: argparse.Namespace) -> argparse.Namespace:
    """Rebuild the original invocation's settings from its run directory."""
    run_dir = _find_run_dir(args.resume, args.out)
    meta_path = run_dir / "run.json"
    if not meta_path.is_file():
        raise UsageError(f"cannot resume: {run_dir} has no run.json")
    try:
        meta = load_json_object(meta_path, label="saved run metadata")
    except UsageError as exc:
        raise UsageError(f"cannot resume: {exc}") from exc
    meta = validated_meta(meta)
    resumevalidation.validate_metadata_bound(meta)
    saved = meta.get("invocation")
    if not isinstance(saved, dict):
        raise UsageError(
            f"cannot resume: {meta_path} has no valid invocation; it may predate "
            "resume support and does not record how the run was invoked."
        )
    normalize_repeat_tracker(meta.get("repeat_tracker", {}))
    resume_authority_policy = AuthorityPolicy.deny_all()
    for name in _RESUMABLE_ARGS:
        if name in saved:
            _validate_saved_setting(name, saved[name])
    resumevalidation.validate_saved_invocation(saved)
    artifact = saved["artifact"]
    friends = saved.get("friend", [])
    if not isinstance(friends, list) or not all(isinstance(item, str) for item in friends):
        raise UsageError("cannot resume: saved friend flags must be a list of strings")
    for name, (expected_type, default) in _SECURITY_GRANTS.items():
        saved_value = saved.get(name, default)
        _validate_saved_grant(name, saved_value, expected_type)
        current_value = getattr(args, name, default)
        _validate_saved_grant(name, current_value, expected_type)
        if name == "allow_external_tools":
            saved_grants = _normalize_saved_grants(saved_value)
            current_grants = _normalize_saved_grants(current_value)
            if current_grants != saved_grants:
                raise UsageError(
                    f"cannot resume: prior --{name.replace('_', '-')} authority must be "
                    "repeated exactly on the resume command line"
                )
            try:
                resume_authority_policy = AuthorityPolicy(tuple(current_grants))
            except UsageError as exc:
                raise UsageError(f"cannot resume: {exc}") from exc
            continue
        if current_value != saved_value:
            raise UsageError(
                f"cannot resume: prior --{name.replace('_', '-')} authority must be "
                "repeated exactly on the resume command line"
            )
    recorded = _check_grant_audit(
        meta, _normalize_saved_grants(saved.get("allow_external_tools", []))
    )
    resume_authority_policy = dataclasses.replace(
        resume_authority_policy,
        standing_grants=grants.resumed_grants(recorded, load_adapters(ADAPTER_DIR)),
    )
    host_context_known, detected_host, effective_include_self = _frozen_host_context(meta, saved)
    raw_roster = meta.get("roster", [])
    roster_entries = _validated_roster_entries(
        raw_roster,
        detected_host=detected_host,
        host_context_known=host_context_known,
    )
    validate_roster_entry_uniqueness(
        roster_entries, judging=saved.get("mode", "report") != "report"
    )
    # Not a version check. The current schema always serializes both role
    # fields, so a roster entry missing them is malformed rather than old,
    # and resume treats run.json as hostile input. Failing closed here keeps
    # an advisory host from being read as an independent judge.
    #
    # This does not depend on whether the frozen host is known. When it is,
    # the roles can be *derived* for a row that omits them -- but the
    # authority state saved alongside that row was computed by whatever wrote
    # it, under a host-role model this version cannot confirm. Deriving the
    # roles and carrying that state forward is how an advisory host reaches a
    # judging verdict.
    ambiguous_host_entries = isinstance(raw_roster, list) and any(
        isinstance(entry, dict)
        and can_be_host_provider(entry.get("cli"))
        and ("independent" not in entry or "host_self_review" not in entry)
        for entry in raw_roster
    )
    if saved.get("mode", "report") in JUDGING_MODES and ambiguous_host_entries:
        raise UsageError(
            "cannot resume judging: a roster entry omits its host-role fields, "
            "so an advisory host could be mistaken for an independent judge. "
            "rerun the review rather than editing run.json."
        )
    roster_roles = {
        entry["name"]: (entry["independent"], entry["host_self_review"]) for entry in roster_entries
    }
    meta = _normalized_checkpoint(
        meta,
        roster_names={entry["name"] for entry in roster_entries},
        roster_roles=roster_roles,
        max_calls=saved.get("max_calls"),
        max_rounds=saved.get("max_rounds", 1),
        require_friends=saved.get("require_friends"),
        mode=saved.get("mode", "report"),
        max_loop_iterations=saved.get("max_loop_iterations"),
    )
    # The normalized metadata is the sole input to carried_outcome and the
    # resumed report. Keeping only _resume_roster normalized would let those
    # readers reconstruct omitted role fields with FriendSpec's independent
    # default and silently restore the host's judging authority.
    meta["roster"] = [dict(entry) for entry in roster_entries]
    validate_lifecycle_and_snapshot(meta, run_dir=run_dir)
    if host_context_known:
        meta["detected_host"] = detected_host
        meta["effective_include_self"] = effective_include_self
    restored = argparse.Namespace(**vars(args))
    for name in _RESUMABLE_ARGS:
        if name in saved:
            setattr(restored, name, saved[name])
    # A profile is descriptive provenance, never a current-session input on
    # resume. Older metadata predates the field, so retain that absence
    # rather than consulting a changed user default or a resume CLI flag.
    restored.profile = saved.get("profile")
    restored.artifact = artifact
    restored.friend = friends
    # Restore the frozen concrete roster; re-resolving its mutable inputs
    # could change quorum or ledger identities.
    restored._resume_roster = [FriendSpec(**entry) for entry in roster_entries]
    restored.out = str(run_dir.parent)
    restored._resume_dir = run_dir
    restored._resume_meta = meta
    restored._resume_authority_policy = resume_authority_policy
    # Resume the loop iteration that halted instead of restarting at one.
    restored._resume_iteration = meta["resume_iteration"]
    restored._resume_streak = meta["dry_streak"]
    restored._resume_attempted_calls = meta["attempted_calls"]
    restored._resume_spent_calls = meta["spent_calls"]
    restored._resume_iterations_run = meta["iterations_run"]
    restored._resume_rounds_run = meta["rounds_run"]
    restored._resume_active_elapsed_s = meta["active_elapsed_s"]
    restored._resume_successful_friend_ids = meta["successful_friend_ids"]
    restored._resume_succeeded_friends = meta["succeeded_friends"]
    restored._resume_any_success = any_friend_succeeded(meta["friends"])
    restored._resume_theme_proposals = [
        ThemeProposal.from_dict(value) for value in meta["theme_proposals"]
    ]
    restored._resume_produced_new_themes = meta["produced_new_themes"]
    restored._resume_downgrades = list(meta.get("downgrades", []))
    return restored
