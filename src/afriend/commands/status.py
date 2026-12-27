"""Read-only inspection and bounded watching of persisted runs."""

import argparse
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
import json
from pathlib import Path
import sys
import time
from typing import Any, NamedTuple

from .. import egresshint, reportedmodel, stopadvice, termstyle
from ..dispatch import sanitize_display
from ..errors import UsageError
from ..events import EventRecord, read_events
from ..ids import FRIEND_NAME_RE
from ..jsonio import MAX_JSON_FILE_BYTES, decode_json_object
from ..ledger import Alias, Claim, Record, Resolution, record_from_dict
from ..reviewcompleteness import from_friends
from ..runstore import default_root, run_lock_is_held
from ..secureio import secure_read_bytes, secure_regular_exists, secure_validate_directory
from ..verdicts import CONTESTED, INCOMPLETE, SETTLED_REFUTED, TERMINAL_STATES, UNPROVEN
from .checkpoint import is_resumable

STATUS_SCHEMA_VERSION = 4
_POLL_S = 0.25


class WatchInterrupted(Exception):
    """The run's writer released its lock without a terminal event."""


_MAX_LEDGER_BYTES = 128 * 1024 * 1024
_CLAIM_STATES = TERMINAL_STATES | {CONTESTED, UNPROVEN, INCOMPLETE}


def _as_root(value: str | None) -> Path:
    """Return the caller-selected root, resolved the way the writer reaches it.

    `afriend run --out <symlink>` writes through the symlink and prints the
    resolved run path; opening the same root here with secure_open_directory's
    O_NOFOLLOW then failed with `[Errno 20] Not a directory` -- naming a path
    that IS a directory -- so status, --json and --watch were unusable for
    anyone whose --out or ~/.local/state is a link to another volume. The
    reader must reach the root the writer reached. O_NOFOLLOW still guards
    every component BELOW the root, which is where a swapped path would
    matter; the root is the operator's own argument.
    """
    return (Path(value) if value else default_root()).resolve()


def _open_directory(path: Path, *, root: Path) -> None:
    try:
        secure_validate_directory(path, root=root)
    except OSError as exc:
        raise UsageError(f"cannot inspect run directory {path}: {exc}") from exc


def find_run(run_id_or_path: str, out: str | None) -> tuple[Path, Path]:
    """Find a run without accepting paths outside the selected run root."""
    root = _as_root(out)
    try:
        _open_directory(root, root=root)
    except UsageError as exc:
        if isinstance(exc.__cause__, FileNotFoundError):
            raise UsageError(
                f"no such run: {run_id_or_path!r} (run root {root} does not exist)"
            ) from exc
        raise
    supplied = Path(run_id_or_path)
    if supplied.is_absolute() or len(supplied.parts) != 1 or supplied.name in {"", ".", ".."}:
        # Resolved for the same reason as the root: the absolute path the user
        # pastes back is the one `afriend run` printed, which is already
        # resolved, and the containment check below compares it to a resolved
        # root.
        candidate = supplied.resolve()
    else:
        candidate = root / supplied.name
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise UsageError(f"run path {candidate} is outside the run root {root}") from exc
    try:
        _open_directory(candidate, root=root)
    except UsageError as exc:
        if isinstance(exc.__cause__, FileNotFoundError):
            raise UsageError(
                f"no such run: {run_id_or_path!r} (looked in {root}). Pass the run directory "
                "that afriend run printed, or --out if it was written elsewhere."
            ) from exc
        raise
    return candidate, root


def _read_json(path: Path, *, root: Path, label: str) -> dict[str, Any]:
    try:
        payload = secure_read_bytes(path, root=root, max_bytes=MAX_JSON_FILE_BYTES)
    except FileNotFoundError as exc:
        raise UsageError(f"{path.parent} is not a run directory: no {path.name}") from exc
    except OSError as exc:
        raise UsageError(f"cannot read {label} {path}: {exc}") from exc
    return decode_json_object(payload, path=path, label=label)


def _read_optional_json(path: Path, *, root: Path, label: str) -> tuple[dict[str, Any], bool]:
    """A run can expose events before its initial metadata checkpoint."""
    try:
        return _read_json(path, root=root, label=label), True
    except UsageError as exc:
        if isinstance(exc.__cause__, FileNotFoundError):
            return {}, False
        raise


def _read_events(path: Path, *, root: Path) -> list[EventRecord]:
    """Keep unreadable telemetry in the command's normal error boundary."""
    try:
        return read_events(path, root=root)
    except OSError as exc:
        raise UsageError(f"cannot read lifecycle events {path}: {exc}") from exc


def read_ledger_records(path: Path, *, root: Path, live: bool = False) -> list[Record]:
    """Read every ledger record without constructing a Ledger.

    ``Ledger`` deliberately initializes its parent for writers, which is the
    wrong abstraction here: a read-only command must not chmod or create any
    caller-owned run artifact merely to inspect it.
    """
    try:
        payload = secure_read_bytes(path, root=root, max_bytes=_MAX_LEDGER_BYTES)
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise UsageError(f"cannot read ledger {path}: {exc}") from exc
    if live and not payload.endswith(b"\n"):
        payload = payload.rpartition(b"\n")[0]
    records: list[Record] = []
    for line_no, raw in enumerate(payload.splitlines(), start=1):
        if not raw.strip():
            continue
        try:
            parsed = json.loads(raw)
            records.append(record_from_dict(parsed))
        except (json.JSONDecodeError, UsageError, TypeError, ValueError) as exc:
            raise UsageError(f"{path}:{line_no}: invalid ledger record: {exc}") from exc
    return records


def _read_ledger(path: Path, *, root: Path, live: bool = False) -> list[Claim | Alias | Resolution]:
    """The ledger records status needs: verdicts play no part in it."""
    return [
        record
        for record in read_ledger_records(path, root=root, live=live)
        if isinstance(record, (Claim, Alias, Resolution))
    ]


def _claim_counts(records: Iterable[Claim | Alias | Resolution]) -> dict[str, object]:
    claims: dict[str, Claim] = {}
    resolutions: dict[str, Resolution] = {}
    for record in records:
        if isinstance(record, Claim):
            claims[record.id] = record
        elif isinstance(record, Resolution):
            resolutions[record.claim_id] = record
    counts = Counter(
        resolutions[claim_id].disposition if claim_id in resolutions else "pending"
        for claim_id in claims
    )
    return {"total": len(claims), "by_status": dict(sorted(counts.items()))}


def _safe_regular_path(path: Path, *, root: Path) -> str | None:
    """Return a known regular artifact path without reading its contents."""
    try:
        return str(path) if secure_regular_exists(path, root=root) else None
    except OSError:
        return None


def _claim_states(meta: dict[str, Any]) -> dict[str, str]:
    """Return a complete validated persisted state map, or no state evidence.

    An old run has no claim-state checkpoint.  A malformed one is likewise
    not a source of triage conclusions, so status retains the conservative
    unresolved result instead of surfacing an invented state.
    """
    value = meta.get("claim_states")
    if type(value) is not dict or any(
        type(claim_id) is not str or type(state) is not str or state not in _CLAIM_STATES
        for claim_id, state in value.items()
    ):
        return {}
    return dict(value)


class RosterIdentity(NamedTuple):
    """A validated roster entry and the ledger identity its claims carry."""

    name: str
    cli: str
    lens: str
    identity: str
    entry: dict[str, Any]


def roster_identities(meta: dict[str, Any]) -> list[RosterIdentity]:
    """Validated roster entries, each with its ``cli/lens@model+effort`` identity.

    A ledger ``origin`` names a friend by that identity or, in older ledgers,
    by its roster name; both are matched against these. Entries whose name,
    cli or lens fail the path-name validation are dropped, so a name taken
    from here is safe to put in a path.
    """
    roster = meta.get("roster")
    if not isinstance(roster, list):
        return []
    identities: list[RosterIdentity] = []
    for entry in roster:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        cli = entry.get("cli")
        lens = entry.get("lens")
        model = entry.get("model")
        effort = entry.get("effort")
        if (
            not isinstance(name, str)
            or FRIEND_NAME_RE.fullmatch(name) is None
            or not isinstance(cli, str)
            or FRIEND_NAME_RE.fullmatch(cli) is None
            or not isinstance(lens, str)
            or FRIEND_NAME_RE.fullmatch(lens) is None
            or (model is not None and not isinstance(model, str))
            or (effort is not None and not isinstance(effort, str))
        ):
            continue
        identity = f"{cli}/{lens}"
        if model:
            identity += f"@{model}"
        if effort:
            identity += f"+{effort}"
        identities.append(RosterIdentity(name, cli, lens, identity, entry))
    return identities


def _evidence_paths(
    meta: dict[str, Any], claims: Iterable[Claim], *, run_dir: Path, root: Path
) -> list[str]:
    """Project known parsed-result paths for claims' recorded origins.

    Claim text and evidence are untrusted prose, while raw output, prompts, and
    stderr are transcripts.  Neither belongs in status.  A frozen roster lets
    us map a ledger identity back to the corresponding parsed ``.json``
    artifact, if it exists, without opening any result content.
    """
    friends = roster_identities(meta)
    paths: list[str] = []
    for claim in claims:
        for friend in friends:
            # Older ledgers recorded the roster name rather than the current
            # cli/lens identity. Both are safe only after the roster name itself
            # has passed the path-name validation in roster_identities.
            if friend.identity not in claim.origin and friend.name not in claim.origin:
                continue
            path = _safe_regular_path(
                run_dir / f"round-{claim.round}" / f"{friend.name}.json", root=root
            )
            if path is not None and path not in paths:
                paths.append(path)
    return paths


def _contributing_claims(
    final_claim: Claim, claims: dict[str, Claim], aliases: Iterable[Alias]
) -> list[Claim]:
    """Recover every ledger claim whose parsed result supports a final finding.

    Both a duplicate alias and an amended successor preserve a relationship to
    an earlier claim, but each source claim's round remains authoritative for
    its result path.  Traverse those relationships backwards, then retain the
    append-only ledger order for stable presentation.
    """
    sources_by_target: dict[str, list[str]] = {}
    for claim in claims.values():
        if claim.supersedes is not None:
            sources_by_target.setdefault(claim.id, []).append(claim.supersedes)
    for alias in aliases:
        sources_by_target.setdefault(alias.canonical, []).append(alias.duplicate)

    contributing_ids: set[str] = set()

    def collect(claim_id: str) -> None:
        if claim_id in contributing_ids:
            return
        contributing_ids.add(claim_id)
        for source_id in sources_by_target.get(claim_id, []):
            if source_id in claims:
                collect(source_id)

    collect(final_claim.id)
    return [claim for claim_id, claim in claims.items() if claim_id in contributing_ids]


def final_claims(claims: dict[str, Claim], aliased_ids: Iterable[str]) -> list[Claim]:
    """The claims a reader acts on, in id order.

    An aliased duplicate has folded into its canonical claim, and a superseded
    claim has been replaced by its amended successor; neither is final.
    """
    excluded = set(aliased_ids)
    excluded.update(claim.supersedes for claim in claims.values() if claim.supersedes is not None)
    return [claims[claim_id] for claim_id in sorted(claims) if claim_id not in excluded]


def _triage(
    records: Iterable[Claim | Alias | Resolution],
    meta: dict[str, Any],
    *,
    run_dir: Path,
    root: Path,
) -> dict[str, object]:
    """Build a transcript-safe final-findings projection from ledger metadata."""
    claims: dict[str, Claim] = {}
    aliases: list[Alias] = []
    resolutions: dict[str, Resolution] = {}
    claim_states = _claim_states(meta)
    for record in records:
        if isinstance(record, Claim):
            claims[record.id] = record
        elif isinstance(record, Alias):
            aliases.append(record)
        else:
            resolutions[record.claim_id] = record

    final = final_claims(claims, (alias.duplicate for alias in aliases))
    findings: list[dict[str, object]] = []
    evidence_paths: list[str] = []
    unresolved_ids: list[str] = []
    for claim in final:
        resolution = resolutions.get(claim.id)
        finding_paths = _evidence_paths(
            meta,
            _contributing_claims(claim, claims, aliases),
            run_dir=run_dir,
            root=root,
        )
        if resolution is None:
            finding_status = claim_states.get(claim.id, "unresolved")
            if finding_status != SETTLED_REFUTED:
                unresolved_ids.append(claim.id)
        else:
            finding_status = resolution.disposition
        findings.append(
            {
                "id": claim.id,
                "severity": claim.severity,
                "status": finding_status,
                "evidence_paths": finding_paths,
            }
        )
        for path in finding_paths:
            if path not in evidence_paths:
                evidence_paths.append(path)
    return {
        "final_claim_ids": [claim.id for claim in final],
        "final_findings": findings,
        "unresolved_claim_ids": unresolved_ids,
        "unresolved_count": len(unresolved_ids),
        "report_path": _safe_regular_path(run_dir / "report.md", root=root),
        "ledger_path": _safe_regular_path(run_dir / "claims.jsonl", root=root),
        "evidence_paths": evidence_paths,
    }


def _roster_rows(meta: dict[str, Any]) -> dict[str, dict[str, object]]:
    """Project only the fixed, safe roster fields into a status response."""
    roster = meta.get("roster")
    if not isinstance(roster, list):
        return {}
    rows: dict[str, dict[str, object]] = {}
    for entry in roster:
        if not isinstance(entry, dict):
            continue
        name, provider, scope = entry.get("name"), entry.get("cli"), entry.get("scope")
        if (
            not isinstance(name, str)
            or FRIEND_NAME_RE.fullmatch(name) is None
            or not isinstance(provider, str)
            or FRIEND_NAME_RE.fullmatch(provider) is None
            or scope not in {"doc", "repo"}
        ):
            continue
        rows[name] = {
            "name": name,
            "provider": provider,
            "scope": scope,
            "round": 0,
            "status": "pending",
        }
    return rows


def _metadata_status(value: object) -> str:
    """Map a diagnostic-bearing friend status to a small safe vocabulary."""
    if not isinstance(value, str):
        return "pending"
    normalized = value.lower()
    if (
        normalized == "ok"
        or normalized.startswith("ok ")
        or normalized in {"succeeded", "completed"}
    ):
        return "succeeded"
    if normalized == "failed" or normalized.startswith("failed:"):
        return "failed"
    if normalized == "skipped" or normalized.startswith("skipped:"):
        return "skipped"
    return "pending"


def _metadata_rows(meta: dict[str, Any], rows: dict[str, dict[str, object]]) -> None:
    """Overlay validated historical friend rows without exposing diagnostics."""
    saved = meta.get("friends")
    if not isinstance(saved, list):
        return
    for entry in saved:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        round_no = entry.get("round")
        if (
            not isinstance(name, str)
            or FRIEND_NAME_RE.fullmatch(name) is None
            or type(round_no) is not int
            or round_no < 1
        ):
            continue
        prior = rows.get(name)
        scope = entry.get("scope")
        if scope not in {"doc", "repo"}:
            scope = prior["scope"] if prior is not None else "unknown"
        provider = entry.get("provider", entry.get("cli"))
        if not isinstance(provider, str) or FRIEND_NAME_RE.fullmatch(provider) is None:
            provider = prior["provider"] if prior is not None else "unknown"
        status = _metadata_status(entry.get("status"))
        if prior is not None:
            prior_round = prior["round"]
            assert isinstance(prior_round, int)
            if round_no < prior_round:
                continue
        rows[name] = {
            "name": name,
            "provider": provider,
            "scope": scope,
            "round": round_no,
            "status": status,
            **reportedmodel.status_fields(entry),
        }
        # Validated digits only; a hand-edited value is dropped, not shown.
        blocked = egresshint.recorded(entry)
        if blocked:
            rows[name]["blocked_ports"] = list(blocked)
            rows[name]["provider_ports"] = list(egresshint.recorded_provider_ports(entry))
            if entry.get("blocked_ports_source") == egresshint.FROM_CONFIG:
                rows[name]["blocked_ports_source"] = egresshint.FROM_CONFIG


def _friends(meta: dict[str, Any], events: Iterable[EventRecord]) -> dict[str, object]:
    rows = _roster_rows(meta)
    _metadata_rows(meta, rows)
    for event in events:
        if event.type not in {"friend_activity", "friend_finished", "friend_failed"}:
            continue
        payload = event.payload
        name = payload["friend"]
        provider = payload.get("provider", "unknown")
        round_no = payload["round"]
        event_status = payload["status"]
        assert isinstance(name, str) and isinstance(provider, str)
        assert isinstance(round_no, int)
        assert isinstance(event_status, str)
        row = rows.setdefault(
            name,
            {
                "name": name,
                "provider": provider,
                "scope": "unknown",
                "round": 0,
                "status": "pending",
            },
        )
        prior_round = row["round"]
        assert isinstance(prior_round, int)
        if (
            event.type == "friend_activity"
            and round_no <= prior_round
            and row["status"] in {"succeeded", "failed"}
        ):
            continue
        if "provider" in payload:
            row["provider"] = provider
        if round_no > prior_round or event_status != "failed":
            row.pop("blocked_ports", None)  # describes an earlier attempt
            row.pop("provider_ports", None)
            row.pop("blocked_ports_source", None)
        row["round"] = max(prior_round, round_no)
        row["status"] = event_status
    ordered = [rows[name] for name in sorted(rows)]
    failed = sum(row["status"] == "failed" for row in ordered)
    finished = sum(row["status"] in {"succeeded", "failed"} for row in ordered)
    return {"total": len(ordered), "finished": finished, "failed": failed, "rows": ordered}


def _rounds(
    meta: dict[str, Any], events: Iterable[EventRecord], state: str
) -> dict[str, int | None]:
    saved = meta.get("rounds_run")
    saved_rounds = saved if type(saved) is int and saved >= 0 else 0
    observed: list[int] = []
    for event in events:
        round_no = event.payload.get("round")
        if isinstance(round_no, int):
            observed.append(round_no)
    current = max([saved_rounds, *observed], default=0)
    return {"current": current, "final": current if state in {"terminal", "halted"} else None}


def _latest_invocation(events: list[EventRecord]) -> list[EventRecord]:
    """Discard completed earlier attempts when a halted run has resumed."""
    for index in range(len(events) - 1, -1, -1):
        if events[index].type == "run_started":
            return events[index:]
    return events


def _state(meta: dict[str, Any], events: list[EventRecord]) -> tuple[str, str | None, str | None]:
    finished = next((event for event in reversed(events) if event.type == "run_finished"), None)
    if finished is not None:
        status = finished.payload.get("status")
        action = finished.payload.get("next_action")
        return (
            "terminal",
            status if isinstance(status, str) else None,
            action if isinstance(action, str) else None,
        )
    if events:
        return "live", None, None
    lifecycle = meta.get("lifecycle_state")
    if lifecycle == "terminal":
        return "terminal", None, None
    if isinstance(lifecycle, str) and ("waiting" in lifecycle or "halt" in lifecycle):
        return "halted", None, "resume"
    if lifecycle == "running":
        return "live", None, None
    return "unknown", None, None


def _next_action(
    state: str, reported: str | None, *, mode: str | None, claims: dict[str, object]
) -> str:
    if reported is not None:
        return reported
    if state == "halted":
        return "resume"
    by_status = claims["by_status"]
    if (
        state == "terminal"
        and mode == "gate"
        and isinstance(by_status, dict)
        and by_status.get("pending")
    ):
        return "resolve"
    if state == "live":
        return "watch"
    return "inspect_report"


def summarize(run_dir: Path, *, root: Path) -> dict[str, object]:
    """Reconstruct a stable status schema entirely from existing artifacts."""
    meta, has_metadata = _read_optional_json(
        run_dir / "run.json", root=root, label="saved run metadata"
    )
    events = _latest_invocation(_read_events(run_dir / "events.jsonl", root=root))
    if not has_metadata and not events:
        raise UsageError(f"{run_dir} is not a run directory: no run.json or valid lifecycle events")
    state, outcome, reported_action = _state(meta, events)
    ledger_records = _read_ledger(run_dir / "claims.jsonl", root=root, live=state == "live")
    claims = _claim_counts(ledger_records)
    started = next((event for event in events if event.type == "run_started"), None)
    mode = meta.get("mode") if isinstance(meta.get("mode"), str) else None
    profile = meta.get("profile") if isinstance(meta.get("profile"), str) else None
    if started is not None:
        if isinstance(started.payload.get("mode"), str):
            mode = started.payload["mode"]
        if isinstance(started.payload.get("profile"), str):
            profile = started.payload["profile"]
    # A ceiling or signal stop is final, whatever its event said: `retry`,
    # and what to run instead.
    reported_action, next_step = stopadvice.status_next(meta, reported_action)
    if state == "live" and not _writer_alive(run_dir, root=root):
        # The writer holds .lock for its whole lifetime and the OS drops it on
        # any exit, SIGKILL included: unfinished events without a holder mean
        # the run died mid-flight and will never write run_finished.
        state = "interrupted"
        # Resume refuses anything but a halt or a response being applied, so
        # a writer that died mid-round is run again, not resumed.
        reported_action = "resume" if is_resumable(meta) else "retry"
    downgrades = meta.get("downgrades")
    raw_qualification = meta.get("qualification")
    qualification: dict[str, object] | None = None
    if isinstance(raw_qualification, dict):
        keys = {"policy", "qualified", "qualifying_names", "provider_families", "reason"}
        if set(raw_qualification) == keys and isinstance(raw_qualification["policy"], str):
            qualification = {key: raw_qualification[key] for key in keys}
    friends = _friends(meta, (e for e in events if state == "live" or e.type != "friend_activity"))
    saved_friends = meta.get("friends")
    review_completeness = from_friends(saved_friends if isinstance(saved_friends, list) else [])
    rows = friends["rows"]
    assert isinstance(rows, list)
    started_scope = started.payload.get("scope") if started is not None else None
    if isinstance(started_scope, str) and started_scope in {"doc", "repo"}:
        scope = started_scope
    elif rows:
        scopes = {row.get("scope") for row in rows if isinstance(row, dict)}
        scope = "repo" if "repo" in scopes else "doc" if "doc" in scopes else "unknown"
    else:
        scope = "unknown"
    return {
        "version": STATUS_SCHEMA_VERSION,
        "run_id": run_dir.name,
        "path": str(run_dir),
        "state": state,
        "outcome": outcome,
        "mode": mode,
        "profile": profile,
        "claims": claims,
        "triage": _triage(ledger_records, meta, run_dir=run_dir, root=root),
        "scope": scope,
        "rounds": _rounds(meta, events, state),
        "friends": friends,
        "review_completeness": review_completeness,
        "qualification": qualification,
        "downgrades": list(downgrades)
        if isinstance(downgrades, list) and all(isinstance(item, str) for item in downgrades)
        else [],
        "next_action": _next_action(state, reported_action, mode=mode, claims=claims),
        # A sentence for the next action when it needs more than its name.
        "next_step": next_step,
    }


def _writer_alive(run_dir: Path, *, root: Path) -> bool:
    try:
        return run_lock_is_held(run_dir, root=root)
    except OSError as exc:
        raise UsageError(f"cannot probe the run lock in {run_dir}: {exc}") from exc


def watch_events(
    path: Path,
    *,
    root: Path,
    poll_s: float = _POLL_S,
    snapshots: Iterable[str] | None = None,
    start_at_end: bool = False,
    writer_alive: Callable[[], bool] | None = None,
    on_idle: Callable[[], None] | None = None,
) -> Iterator[EventRecord]:
    """Yield each complete event once and stop at ``run_finished``.

    ``writer_alive`` is probed every poll BEFORE the log is reread: the writer
    appends run_finished before it releases its lock, so a log read after a
    "gone" probe is final. If it still lacks run_finished, the run was killed
    and ``WatchInterrupted`` is raised instead of polling forever.

    The optional snapshots seam is solely for deterministic tests of a writer
    completing a torn tail. Production always rereads the bounded event log.
    """
    if poll_s < 0:
        raise ValueError("poll_s must be non-negative")
    emitted = 0
    initial = True
    source = iter(snapshots) if snapshots is not None else None
    while True:
        alive = writer_alive() if writer_alive is not None else True
        if source is None:
            events = _read_events(path, root=root)
        else:
            try:
                snapshot = next(source)
            except StopIteration:
                return
            temporary = path.with_name(f".{path.name}.status-snapshot")
            # Parse the supplied snapshot through the exact event validator
            # without writing the run: a tiny local decoder mirrors
            # read_events' only permitted recovery (an incomplete final line).
            lines = snapshot.splitlines(keepends=True)
            if lines and not lines[-1].endswith("\n"):
                lines.pop()
            events = []
            for line_no, line in enumerate(lines, start=1):
                try:
                    events.append(EventRecord.from_dict(json.loads(line)))
                except (json.JSONDecodeError, UsageError, TypeError, ValueError) as exc:
                    raise UsageError(f"{temporary.name} line {line_no}: {exc}") from exc
        if initial and start_at_end:
            if any(event.type == "run_finished" for event in _latest_invocation(events)):
                return
            emitted = len(events)
        elif initial:
            emitted = len(events) - len(_latest_invocation(events))
        initial = False
        for event in events[emitted:]:
            yield event
            if event.type == "run_finished":
                return
        emitted = max(emitted, len(events))
        if not alive:
            raise WatchInterrupted(f"{path.parent.name}: writer exited without run_finished")
        if on_idle is not None:
            on_idle()
        time.sleep(poll_s)


def _render(summary: dict[str, object], *, color: bool = False) -> str:
    if color:
        return _render_pretty(summary)
    outcome = f" ({summary['outcome']})" if summary["outcome"] else ""
    claims = summary["claims"]
    assert isinstance(claims, dict)
    by_status = claims["by_status"]
    assert isinstance(by_status, dict)
    claim_text = ", ".join(f"{name}={count}" for name, count in by_status.items()) or "none"
    lines = [
        f"{summary['run_id']}: {summary['state']}{outcome}",
        f"mode: {summary['mode'] or 'unknown'}  profile: {summary['profile'] or 'none'}  scope: {summary['scope']}",
        f"claims: {claims['total']} ({claim_text})",
    ]
    triage = summary.get("triage")
    if isinstance(triage, dict):
        findings = triage.get("final_findings")
        unresolved = triage.get("unresolved_count")
        if isinstance(findings, list) and isinstance(unresolved, int):
            rendered_findings: list[str] = []
            for finding in findings:
                if not isinstance(finding, dict):
                    continue
                claim_id = finding.get("id")
                severity = finding.get("severity")
                finding_status = finding.get("status")
                if all(isinstance(value, str) for value in (claim_id, severity, finding_status)):
                    rendered_findings.append(f"{claim_id} [{severity}, {finding_status}]")
            detail = "; ".join(rendered_findings) if rendered_findings else "none"
            lines.append(f"final findings: {detail}  unresolved={unresolved}")
    lines.append(f"next: {summary['next_action']}")
    lines.extend(stopadvice.step_lines(summary))
    rounds = summary["rounds"]
    if isinstance(rounds, dict):
        lines.append(f"rounds: current={rounds['current']} final={rounds['final']}")
    qualification = summary.get("qualification")
    if isinstance(qualification, dict):
        lines.append(
            f"qualification: {qualification['policy']} qualified={qualification['qualified']}"
        )
    friends = summary["friends"]
    if isinstance(friends, dict) and isinstance(friends.get("rows"), list):
        # Every row, whatever its status. Rendering only succeeded/failed made
        # a skipped friend vanish: a two-friend run with one skip printed
        # byte-identically to a one-friend run that passed, and
        # review_completeness stays None unless NO friend answered, so the
        # partial-skip case had no signal anywhere in the human output.
        for row in friends["rows"]:
            if isinstance(row, dict) and isinstance(row.get("status"), str):
                lines.append(
                    f"friend: {row['name']} {row['status']} "
                    f"scope={row['scope']} round={row['round']}{reportedmodel.status_suffix(row)}"
                )
                blocked = row.get("blocked_ports")
                if isinstance(blocked, list) and blocked:
                    configured = row.get("provider_ports")
                    kept = configured if isinstance(configured, list) else []
                    note = egresshint.hint(
                        blocked, row.get("provider"), kept, source=row.get("blocked_ports_source")
                    )
                    lines.append(f"  {note}")
        total = friends.get("total")
        finished = friends.get("finished")
        if isinstance(total, int) and isinstance(finished, int) and finished != total:
            lines.append(f"friends: {finished} of {total} finished")
    review_completeness = summary["review_completeness"]
    if isinstance(review_completeness, dict):
        message = review_completeness.get("message")
        if isinstance(message, str):
            lines.append(f"review completeness: {sanitize_display(message)}")
    downgrades = summary["downgrades"]
    if isinstance(downgrades, list) and downgrades:
        lines.append("downgrades:")
        lines.extend(f"  - {sanitize_display(str(item))}" for item in downgrades)
    return "\n".join(lines)


def _render_pretty(summary: dict[str, object]) -> str:
    """Colorized, spaced terminal status view for interactive TTYs."""
    run_id = str(summary["run_id"])
    state = str(summary["state"])
    outcome = str(summary["outcome"]) if summary["outcome"] else ""
    badge = termstyle.status_badge(outcome or state, enabled=True)
    header = (
        f"{termstyle.paint('◆', termstyle.BLUE, enabled=True, bold=True)} "
        f"{termstyle.bold(run_id, enabled=True)}  {badge}"
    )
    if outcome and outcome != state:
        header += f"  {termstyle.dim(f'({state})', enabled=True)}"
    meta = termstyle.dim(
        f"  mode {summary['mode'] or 'unknown'} · profile {summary['profile'] or 'none'} · scope {summary['scope']}",
        enabled=True,
    )
    claims = summary["claims"]
    assert isinstance(claims, dict)
    by_status = claims["by_status"]
    assert isinstance(by_status, dict)
    claim_text = ", ".join(f"{name}={count}" for name, count in by_status.items()) or "none"
    lines = [
        header,
        meta,
        f"  {termstyle.dim('claims:', enabled=True)} {claims['total']} ({claim_text})",
    ]
    rounds = summary["rounds"]
    if isinstance(rounds, dict):
        lines.append(
            f"  {termstyle.dim('rounds:', enabled=True)} {rounds['current']}/{rounds['final']}"
        )
    qualification = summary.get("qualification")
    if isinstance(qualification, dict):
        q_label = (
            termstyle.paint("qualified", termstyle.MINT, enabled=True)
            if qualification["qualified"]
            else termstyle.paint("not qualified", termstyle.AMBER, enabled=True)
        )
        lines.append(
            f"  {termstyle.dim('qualification:', enabled=True)} {qualification['policy']} · {q_label}"
        )
    triage = summary.get("triage")
    if isinstance(triage, dict):
        findings = triage.get("final_findings")
        unresolved = triage.get("unresolved_count")
        if isinstance(findings, list) and isinstance(unresolved, int):
            lines.append("")
            lines.append(
                f"{termstyle.heading('Findings', enabled=True)}  "
                f"{termstyle.dim(f'({len(findings)} total · {unresolved} unresolved)', enabled=True)}"
            )
            if findings:
                for finding in findings:
                    if not isinstance(finding, dict):
                        continue
                    cid = finding.get("id")
                    sev = finding.get("severity")
                    st = finding.get("status")
                    if isinstance(cid, str) and isinstance(sev, str) and isinstance(st, str):
                        lines.append(
                            f"  {termstyle.bold(f'{cid:<10}', enabled=True)} "
                            f"{termstyle.severity_badge(sev, enabled=True)}  "
                            f"{termstyle.status_badge(st, enabled=True)}"
                        )
            else:
                lines.append(termstyle.dim("  none", enabled=True))
    friends = summary["friends"]
    if isinstance(friends, dict) and isinstance(friends.get("rows"), list):
        lines.append("")
        lines.append(termstyle.heading("Friends", enabled=True))
        for row in friends["rows"]:
            if isinstance(row, dict) and isinstance(row.get("status"), str):
                st = row["status"]
                icon = (
                    termstyle.paint("✓", termstyle.MINT, enabled=True, bold=True)
                    if st == "succeeded"
                    else termstyle.paint("✗", termstyle.PINK, enabled=True, bold=True)
                    if st == "failed"
                    else termstyle.paint("·", termstyle.MUTED, enabled=True)
                )
                name = termstyle.bold(f"{row['name']:<22}", enabled=True)
                status_txt = termstyle.status_badge(st, enabled=True)
                suffix = termstyle.dim(
                    f"scope={row['scope']}  round={row['round']}{reportedmodel.status_suffix(row)}",
                    enabled=True,
                )
                lines.append(f"  {icon} {name} {status_txt}  {suffix}")
                blocked = row.get("blocked_ports")
                if isinstance(blocked, list) and blocked:
                    configured = row.get("provider_ports")
                    kept = configured if isinstance(configured, list) else []
                    note = egresshint.hint(
                        blocked, row.get("provider"), kept, source=row.get("blocked_ports_source")
                    )
                    lines.append(termstyle.paint(f"    {note}", termstyle.AMBER, enabled=True))
    review_completeness = summary["review_completeness"]
    if isinstance(review_completeness, dict):
        message = review_completeness.get("message")
        if isinstance(message, str):
            lines.append("")
            lines.append(
                termstyle.paint(f"Note: {sanitize_display(message)}", termstyle.AMBER, enabled=True)
            )
    downgrades = summary["downgrades"]
    if isinstance(downgrades, list) and downgrades:
        lines.append("")
        lines.append(termstyle.dim("Downgrades", enabled=True))
        lines.extend(
            termstyle.dim(f"  · {sanitize_display(str(item))}", enabled=True) for item in downgrades
        )
    lines.append("")
    lines.append(
        f"{termstyle.paint('Next:', termstyle.MINT, enabled=True, bold=True)} "
        f"{termstyle.bold(str(summary['next_action']), enabled=True)}"
    )
    for step in stopadvice.step_lines(summary):
        lines.append(termstyle.dim(f"  {step}", enabled=True))
    return "\n".join(lines)


def cmd_status(args: argparse.Namespace) -> int:
    watch = getattr(args, "watch", False)
    details = getattr(args, "details", False)
    machine = getattr(args, "json", False)
    if details and (not watch or machine):
        raise UsageError("--details requires --watch and is incompatible with --json")
    from .runs import find_latest_run

    run_id, out = getattr(args, "run_id", None), getattr(args, "out", None)
    run_dir, root = find_latest_run(out) if run_id is None else find_run(run_id, out)
    summary = summarize(run_dir, root=root)
    if machine:
        print(json.dumps(summary, indent=2, sort_keys=True))
    else:
        print(_render(summary, color=termstyle.wants_color(sys.stdout)), flush=watch)
    if not watch:
        return 0
    from ..reviewwatch import follow

    return follow(run_dir, root=root, summary=summary, details=details, machine=machine)
