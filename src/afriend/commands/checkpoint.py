"""Strict normalization for attacker-editable resume checkpoint metadata."""

from pathlib import Path
from typing import Any

from ..errors import UsageError
from ..outcomes import MAX_JSON_SAFE_INTEGER
from ..runmeta_contract import (
    _success_status as _success_status,
    _validate_status as _validate_status,
    any_friend_succeeded as any_friend_succeeded,
    normalize_friend_rows as normalize_friend_rows,
    successful_friend_ids_from_audit as successful_friend_ids_from_audit,
)
from ..snapshots import SnapshotIdentity, history_from_meta
from ..verdicts import CONTESTED, INCOMPLETE, TERMINAL_STATES, UNPROVEN

_CLAIM_STATES = TERMINAL_STATES | {CONTESTED, UNPROVEN, INCOMPLETE}
MAX_AUDIT_TEXT_CHARS = 8192


def normalize_resume_report_state(meta: dict[str, Any]) -> dict[str, object]:
    """Validate saved values consumed by carry-over and its eventual report."""
    normalized: dict[str, object] = {}
    if "downgrades" in meta:
        downgrades = meta["downgrades"]
        if type(downgrades) is not list or any(
            type(note) is not str or len(note) > MAX_AUDIT_TEXT_CHARS for note in downgrades
        ):
            raise UsageError("cannot resume: saved downgrades must be a bounded list of strings")
        seen: set[str] = set()
        unique: list[str] = []
        for note in downgrades:
            if note not in seen:
                seen.add(note)
                unique.append(note)
        normalized["downgrades"] = unique
    if "claim_states" in meta:
        states = meta["claim_states"]
        if type(states) is not dict or any(
            type(claim_id) is not str
            or not claim_id
            or type(state) is not str
            or state not in _CLAIM_STATES
            for claim_id, state in states.items()
        ):
            raise UsageError(
                "cannot resume: saved claim_states must map claim ids to recognized states"
            )
        normalized["claim_states"] = dict(states)
    if "amendment_notes" in meta:
        notes = meta["amendment_notes"]
        if type(notes) is not list or any(type(note) is not str for note in notes):
            raise UsageError("cannot resume: saved amendment_notes must be a list of strings")
        normalized["amendment_notes"] = list(notes)
    for field in (
        "incomplete",
        "halted_round_dry",
        "halted_round_failed",
        "halted_critique_incomplete",
    ):
        if field in meta:
            if type(meta[field]) is not bool:
                raise UsageError(f"cannot resume: saved {field} must be a boolean")
            normalized[field] = meta[field]
    return normalized


def normalize_repeat_tracker(value: object) -> dict[str, object]:
    if type(value) is not dict or set(value) - {"last", "count", "disabled"}:
        raise UsageError("cannot resume: saved repeat_tracker has an invalid shape")
    normalized: dict[str, object] = {}
    for section in ("last", "disabled"):
        entries = value.get(section, {})
        if type(entries) is not dict or any(
            type(key) is not str or type(item) is not str for key, item in entries.items()
        ):
            raise UsageError(
                f"cannot resume: saved repeat_tracker.{section} must map strings to strings"
            )
        normalized[section] = dict(entries)
    counts = value.get("count", {})
    if type(counts) is not dict or any(
        type(key) is not str or type(item) is not int or not 0 <= item <= MAX_JSON_SAFE_INTEGER
        for key, item in counts.items()
    ):
        raise UsageError(
            "cannot resume: saved repeat_tracker.count must map strings to nonnegative integers"
        )
    normalized["count"] = dict(counts)
    return normalized


# The saved lifecycle states `afriend run --resume` accepts: a halt waiting for
# the orchestrator, or a response that was being (or had been) applied when the
# process died. `afriend status` reads this too, so it never suggests a resume
# that this check would refuse.
RESUMABLE_LIFECYCLES = frozenset(
    {"waiting-for-orchestrator", "response-applying", "response-applied"}
)


def is_resumable(meta: dict[str, Any]) -> bool:
    """Whether a run.json's lifecycle is one `run --resume` would accept."""
    lifecycle = meta.get("lifecycle_state")
    return isinstance(lifecycle, str) and lifecycle in RESUMABLE_LIFECYCLES


def interrupted_next_step(run_id: str, resumable: bool) -> str:
    """What to do about a run whose writer died before finishing."""
    if resumable:
        return f"next action: afriend run --resume {run_id}"
    return (
        "next action: run the review again with `afriend run` (it left no checkpoint "
        "`afriend run --resume` accepts); `afriend doctor --gc` removes the abandoned run"
    )


def validate_lifecycle_and_snapshot(meta: dict[str, Any], *, run_dir: Path) -> None:
    lifecycle = meta.get("lifecycle_state")
    # `in` against a set raises TypeError on an unhashable value, and this
    # reads a hostile run.json, so the type is checked before membership: a
    # saved `lifecycle_state` of `[]` must be refused, not crash.
    if not isinstance(lifecycle, str) or lifecycle not in RESUMABLE_LIFECYCLES:
        raise UsageError(
            "cannot resume: saved lifecycle_state must be waiting-for-orchestrator "
            "or a response-applying/response-applied recovery state"
        )
    current = SnapshotIdentity.from_meta(meta)
    history_from_meta(meta, current)
