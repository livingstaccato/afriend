"""Build the data a code-review host needs to post a finished run's findings.

`build_export` reads a terminal run's ``run.json`` and ``claims.jsonl`` (absent
when no friend wrote a claim, which reads as an empty ledger) and returns the ``afriend.review-export/1`` document: one entry per final claim,
ordered for a reader, with the friends who raised it, its recorded state and
where on the diff it could go. It reads only those two files: it runs no git
or subprocess and writes nothing, inside the run directory or anywhere else.

The markdown fields (``summary_markdown`` and each ``body_markdown``) are left
empty here; rendering them is a separate step.
"""

from collections import Counter
from collections.abc import Iterable
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
from typing import Any

from . import __version__, reportedmodel
from .claimschema import SEVERITIES
from .commands import status
from .errors import UsageError
from .ledger import Claim, Resolution
from .locationparse import parse_location
from .reviewstate import ReviewState
from .secureio import secure_regular_exists
from .snapshots import FIRST_ROUND
from .verdicts import (
    CONTESTED,
    DEADLOCKED,
    DISCARDED,
    INCOMPLETE,
    SETTLED_REFUTED,
    SETTLED_UPHELD,
    UNPROVEN,
    latest_per_judge,
)

SCHEMA = "afriend.review-export/1"
REPORTED = "reported"
UNASSESSED = "unassessed"
ORCHESTRATOR_ORIGIN = "orchestrator"
ORCHESTRATOR_LABEL = "afriend merge"

# The order a reader works through: what the judges agreed is real first,
# what they rejected last. Report mode's `reported` sits with `upheld`.
_STATE_RANK = {
    SETTLED_UPHELD: 0,
    REPORTED: 0,
    UNPROVEN: 1,
    DEADLOCKED: 2,
    CONTESTED: 3,
    INCOMPLETE: 3,
    UNASSESSED: 3,
    SETTLED_REFUTED: 4,
}
_UNRANKED_STATE = 3
_SEVERITY_RANK = {severity: rank for rank, severity in enumerate(SEVERITIES)}
_INLINE_STATES = frozenset({SETTLED_UPHELD, REPORTED, UNPROVEN, DEADLOCKED})


class ExportUnavailable(UsageError):
    """The run cannot be exported: it is missing a file or has not finished."""


def _terminal_meta(run_dir: Path, *, root: Path) -> dict[str, Any]:
    # claims.jsonl is created by the first claim written, so a finished run in
    # which every friend found nothing has none: it is read as an empty ledger.
    try:
        present = secure_regular_exists(run_dir / "run.json", root=root)
    except OSError as exc:
        raise ExportUnavailable(f"cannot export {run_dir.name}: run.json: {exc}") from exc
    if not present:
        raise ExportUnavailable(
            f"cannot export {run_dir.name}: no run.json (a run is exportable once it has finished)"
        )
    meta = status._read_json(run_dir / "run.json", root=root, label="saved run metadata")
    lifecycle = meta.get("lifecycle_state")
    if lifecycle != "terminal":
        raise ExportUnavailable(
            f"cannot export {run_dir.name}: the run has not finished "
            f"(run.json lifecycle_state is {lifecycle!r}, not 'terminal')"
        )
    return meta


def _relative_path(value: str) -> bool:
    if not value or "\\" in value:
        return False
    posix, windows = PurePosixPath(value), PureWindowsPath(value)
    return not (posix.is_absolute() or windows.drive or ".." in posix.parts)


def _artifact(meta: dict[str, Any]) -> str | None:
    """The reviewed file as the repository names it, else its bare file name."""
    snapshot = meta.get("snapshot")
    source = snapshot.get("source_path") if isinstance(snapshot, dict) else None
    if isinstance(source, str) and _relative_path(source):
        return source
    for key in ("artifact", "artifact_path"):
        value = meta.get(key)
        if isinstance(value, str):
            name = PureWindowsPath(value).name
            if name and name not in {".", ".."}:
                return name
    return None


def _snapshot_entry(raw: object) -> dict[str, object] | None:
    """A repository snapshot's commits, or None for a document-scope run."""
    if not isinstance(raw, dict) or not isinstance(raw.get("commit"), str):
        return None
    base_commit, base_dirty = raw.get("base_commit"), raw.get("base_dirty")
    return {
        "commit": raw["commit"],
        "base_commit": base_commit if isinstance(base_commit, str) else None,
        "base_dirty": base_dirty if isinstance(base_dirty, bool) else None,
    }


def _history_entry(raw: object) -> dict[str, object] | None:
    """A history entry: a repository snapshot, or a null-commit document one.

    A loop whose reviewed file moves out of the repository records an entry
    with no commit. It stays in the timeline so its rounds do not fall back to
    an earlier repository snapshot.
    """
    entry = _snapshot_entry(raw)
    if entry is not None:
        return entry
    if isinstance(raw, dict) and raw.get("commit") is None:
        return {"commit": None, "base_commit": None, "base_dirty": None}
    return None


def _snapshots(meta: dict[str, Any]) -> tuple[dict[str, object] | None, list[dict[str, object]]]:
    """The current snapshot, and each distinct revision reviewed, in order.

    A history entry carries `first_round`, the first global round that
    reviewed it, when the run recorded one; older runs did not. An entry whose
    `commit` is null is a document-scope iteration; a history with no
    repository snapshot at all is a document-scope run and lists none.
    """
    snapshot = _snapshot_entry(meta.get("snapshot"))
    history = meta.get("snapshot_history")
    if not isinstance(history, list):
        return snapshot, [{**snapshot, FIRST_ROUND: None}] if snapshot is not None else []
    snapshots: list[dict[str, object]] = []
    for raw in history:
        entry = _history_entry(raw)
        if entry is not None:
            first_round = raw.get(FIRST_ROUND)
            valid = type(first_round) is int and first_round >= 1
            snapshots.append({**entry, FIRST_ROUND: first_round if valid else None})
    if all(entry["commit"] is None for entry in snapshots):
        return snapshot, []
    return snapshot, snapshots


def _snapshot_index(round_no: int, snapshots: list[dict[str, object]]) -> int | None:
    """The revision a round reviewed: the latest one first reviewed by then."""
    first_rounds = [entry[FIRST_ROUND] for entry in snapshots]
    if len(first_rounds) == 1 and round_no >= 1:
        # One revision was reviewed, so it covers every round; an older run
        # that did not record its `first_round` still says so.
        first = first_rounds[0]
        return 0 if first is None or (type(first) is int and first <= round_no) else None
    if not first_rounds or not all(type(first) is int for first in first_rounds):
        return None
    reviewed = [
        index
        for index, first in enumerate(first_rounds)
        if isinstance(first, int) and first <= round_no
    ]
    return reviewed[-1] if reviewed else None


def _repository_round(index: int | None, snapshots: list[dict[str, object]]) -> bool:
    """False when the round may have reviewed a document, not a repository.

    Without a document-scope entry in the timeline every round is a repository
    round. With one, only a round known to map to a commit is.
    """
    if all(entry["commit"] is not None for entry in snapshots):
        return True
    return index is not None and snapshots[index]["commit"] is not None


def _friend_rows(meta: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    rows: dict[str, list[dict[str, Any]]] = {}
    saved = meta.get("friends")
    for row in saved if isinstance(saved, list) else []:
        if isinstance(row, dict) and isinstance(row.get("name"), str):
            rows.setdefault(row["name"], []).append(row)
    return rows


def _scope(meta: dict[str, Any], rows: dict[str, list[dict[str, Any]]]) -> str:
    scopes = {row.get("scope") for named in rows.values() for row in named}
    scopes.update(friend.entry.get("scope") for friend in status.roster_identities(meta))
    return "repo" if "repo" in scopes else "doc"


def _friend(
    label: str,
    provider: object,
    lens: str | None,
    entry: dict[str, Any],
    rows: list[dict[str, Any]],
) -> dict[str, object]:
    """One friend's row: its worst outcome in any round (failed > skipped > ok)."""
    outcomes = [(row.get("round"), status._metadata_status(row.get("status"))) for row in rows]
    kinds = {outcome for _round, outcome in outcomes}
    if "failed" in kinds:
        outcome = "failed"
    elif "skipped" in kinds or "succeeded" not in kinds:
        outcome = "skipped"
    else:
        outcome = "ok"
    # The model a friend last ran with, else the one its roster entry named.
    models = [row.get("model") for row in reversed(rows)] + [entry.get("model")]
    # What its CLI said it ran, across the rounds it was dispatched in. A
    # skipped round ran nothing; one executed row without the field (an older
    # afriend) makes the whole answer unknown, never [] or a partial list.
    executed = [row for row in rows if status._metadata_status(row.get("status")) != "skipped"]
    found_per_row = [reportedmodel.models_of(row) for row in executed]
    recorded = (
        [found for found in found_per_row if found is not None]
        if executed and None not in found_per_row
        else None
    )
    return {
        "label": label,
        "provider": provider if isinstance(provider, str) else None,
        "model": next((model for model in models if isinstance(model, str)), None),
        "reported_models": None
        if recorded is None
        else _unique(name for found in recorded for name in found),
        "lens": lens,
        "status": outcome,
        "failed_rounds": sorted(
            {number for number, kind in outcomes if kind == "failed" and type(number) is int}
        ),
        "independent": entry.get("independent") is not False,
        "host_family": any(row.get("fresh_host_worker") is True for row in rows),
    }


def _friends(meta: dict[str, Any]) -> list[dict[str, object]]:
    rows = _friend_rows(meta)
    friends: list[dict[str, object]] = []
    for friend in status.roster_identities(meta):
        label = f"{friend.cli} · {friend.lens}"
        friends.append(
            _friend(label, friend.cli, friend.lens, friend.entry, rows.pop(friend.name, []))
        )
    # A run without a usable roster still names each friend that ran.
    for name, named in rows.items():
        provider = named[-1].get("provider", named[-1].get("cli"))
        friends.append(_friend(name, provider, None, {}, named))
    return friends


def _labels(meta: dict[str, Any]) -> dict[str, str]:
    """Each ledger identity and roster name, mapped to its `cli · lens` label."""
    labels: dict[str, str] = {}
    for friend in status.roster_identities(meta):
        label = f"{friend.cli} · {friend.lens}"
        labels.setdefault(friend.identity, label)
        labels.setdefault(friend.name, label)
    return labels


def _label(origin: str, labels: dict[str, str]) -> str:
    if origin == ORCHESTRATOR_ORIGIN:
        return ORCHESTRATOR_LABEL
    if origin in labels:
        return labels[origin]
    cli, slash, rest = origin.partition("/")
    if slash and cli:
        # A `cli/lens@model+effort` identity no longer on the roster.
        return f"{cli} · {re.split(r'[@+]', rest, maxsplit=1)[0]}"
    return origin


def _unique(values: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(values))


def _authors(
    claim: Claim, state: ReviewState, labels: dict[str, str]
) -> tuple[list[str], list[str]]:
    """Who raised a final claim, and who rewrote it.

    The origins of every claim folded into this one (aliased duplicates and
    the versions it supersedes) are its authors, except the judges whose
    unanimous amendment produced a successor: those rewrote it and are not
    counted as raising it.
    """
    ancestors: set[str] = set()
    current = claim.supersedes
    while current is not None and current not in ancestors and current in state.claims_by_id:
        ancestors.add(current)
        current = state.claims_by_id[current].supersedes
    amenders = {
        verdict.judge
        for verdict in state.verdicts
        if verdict.claim_id in ancestors and verdict.verdict == "amended"
    }
    sources = status._contributing_claims(claim, state.claims_by_id, state.aliases)
    origins = _unique(origin for source in sources for origin in source.origin)
    friends = _unique(_label(origin, labels) for origin in origins if origin not in amenders)
    amended_by = _unique(_label(origin, labels) for origin in origins if origin in amenders)
    return friends, amended_by


def _judges(claim: Claim, state: ReviewState) -> dict[str, int]:
    """The final version's verdicts, one per judge (its latest)."""
    cast = Counter(verdict.verdict for verdict in latest_per_judge(state.verdicts_for(claim.id)))
    return {
        "upheld": cast["upheld"],
        "refuted": cast["refuted"],
        "unproven": cast["unproven"] + cast["out-of-scope"],
    }


def _finding(
    claim: Claim,
    claim_state: str,
    *,
    state: ReviewState,
    labels: dict[str, str],
    judging: bool,
    resolution: Resolution | None,
    snapshots: list[dict[str, object]],
    friend_models: dict[str, list[str]],
) -> dict[str, object]:
    friends, amended_by = _authors(claim, state, labels)
    reported = {label: friend_models[label] for label in friends if friend_models.get(label)}
    location = parse_location(claim.location)
    index = _snapshot_index(claim.round, snapshots)
    placed = (
        location.path is not None
        and location.line is not None
        and _repository_round(index, snapshots)
    )
    return {
        "id": claim.id,
        "friends": friends,
        "friend_models": reported,
        "amended_by": amended_by,
        "round": claim.round,
        "snapshot_index": index,
        "lens": claim.lens,
        "severity": claim.severity,
        "state": claim_state,
        "judges": _judges(claim, state) if judging else None,
        "resolution": None
        if resolution is None
        else {
            "disposition": resolution.disposition,
            "evidence": resolution.evidence,
            "verified": resolution.verified,
        },
        "advisory": claim.advisory,
        "title": claim.claim,
        "path": location.path,
        "line": location.line,
        "end_line": location.end_line,
        "location_raw": claim.location,
        "placement": "inline" if placed and claim_state in _INLINE_STATES else "summary",
        "body_markdown": "",
    }


def _order(finding: dict[str, object]) -> tuple[int, int, str]:
    return (
        _SEVERITY_RANK.get(str(finding["severity"]), len(_SEVERITY_RANK)),
        _STATE_RANK.get(str(finding["state"]), _UNRANKED_STATE),
        str(finding["id"]),
    )


def _ranked(counts: Counter[str], rank: dict[str, int], default: int) -> dict[str, int]:
    return dict(sorted(counts.items(), key=lambda item: (rank.get(item[0], default), item[0])))


def build_export(run_dir: Path, *, root: Path) -> dict[str, object]:
    """Return the ``afriend.review-export/1`` document for a terminal run."""
    meta = _terminal_meta(run_dir, root=root)
    state = ReviewState.replay(status.read_ledger_records(run_dir / "claims.jsonl", root=root))
    mode = meta.get("mode") if isinstance(meta.get("mode"), str) else None
    judging = mode != "report"
    # Judging modes record every claim's state at completion; a claim with
    # none (an old or halted run) was never assessed, which is not `unproven`.
    claim_states = status._claim_states(meta)
    resolutions = {resolution.claim_id: resolution for resolution in state.resolutions}
    labels = _labels(meta)
    friends = _friends(meta)
    friend_models: dict[str, list[str]] = {}
    for friend in friends:
        if isinstance(friend["reported_models"], list) and friend["reported_models"]:
            friend_models.setdefault(str(friend["label"]), friend["reported_models"])
    snapshot, snapshots = _snapshots(meta)
    by_state: Counter[str] = Counter()
    by_severity: Counter[str] = Counter()
    findings: list[dict[str, object]] = []
    for claim in status.final_claims(state.claims_by_id, state.aliased_ids):
        claim_state = claim_states.get(claim.id, UNASSESSED) if judging else REPORTED
        by_state[claim_state] += 1
        by_severity[claim.severity] += 1
        if claim_state == DISCARDED:
            continue
        findings.append(
            _finding(
                claim,
                claim_state,
                state=state,
                labels=labels,
                judging=judging,
                resolution=resolutions.get(claim.id),
                snapshots=snapshots,
                friend_models=friend_models,
            )
        )
    findings.sort(key=_order)
    return {
        "schema": SCHEMA,
        "run": run_dir.name,
        "mode": mode,
        "afriend_version": __version__,
        "scope": _scope(meta, _friend_rows(meta)),
        "snapshot": snapshot,
        "snapshots": snapshots,
        "artifact": _artifact(meta),
        "counts": {
            "total": sum(by_state.values()),
            "by_state": _ranked(by_state, _STATE_RANK, _UNRANKED_STATE + 1),
            "by_severity": _ranked(by_severity, _SEVERITY_RANK, len(_SEVERITY_RANK)),
        },
        "friends": friends,
        "summary_markdown": "",
        "findings": findings,
    }
