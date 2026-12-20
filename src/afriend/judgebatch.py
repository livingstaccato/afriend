"""Durable, digest-bound judging-result batches for crash replay."""

from collections.abc import Sequence
from dataclasses import dataclass
import hashlib
import json
from typing import Any

from .adapters import Adapter, FriendSpec, friend_key
from .dispatch import failure_summary
from .errors import UsageError
from .jsonio import MAX_JSON_FILE_BYTES, decode_json_object
from .judgeanswer import reparse_judge_output, screen_judge_answer
from .ledger import Verdict, record_from_dict, record_to_dict
from .rounds import recover_result_audit
from .runstore import RunStore
from .spawn import MAX_CAPTURE_BYTES


@dataclass(frozen=True)
class RecoveredJudgeBatch:
    """A judge's recovered round: what it counts and what the round records.

    `downgrades` are the notes a live round would have recorded for the same
    answer (a salvaged wrapper, a verdict outside the slice, one the ledger
    refuses), or the one note explaining why the saved batch was refused.
    `refused` marks a batch the raw rebuild did not stand behind; its judge
    is reported as failed and none of its saved verdicts are returned.
    """

    row: dict[str, Any]
    verdicts: tuple[Verdict, ...]
    omitted_claim_ids: tuple[str, ...]
    downgrades: tuple[str, ...] = ()
    refused: bool = False


def persist_judging_batch(
    store: RunStore,
    round_no: int,
    spec: FriendSpec,
    row: dict[str, Any],
    shown_claim_ids: Sequence[str],
    omitted_claim_ids: Sequence[str],
    verdicts: Sequence[Verdict],
) -> None:
    """Upgrade the result audit to a complete replayable batch."""
    path = store.friend_audit_path(round_no, spec.name)
    payload = store.read_owned_bytes(path, max_bytes=MAX_JSON_FILE_BYTES)
    base = decode_json_object(payload, path=path, label="persisted friend audit")
    if set(base) != {"version", "round", "name", "row", "captures"}:
        raise UsageError("persisted friend audit has an invalid shape")
    if base["version"] != 1 or base["round"] != round_no or base["name"] != spec.name:
        raise UsageError("persisted friend audit has the wrong identity")
    if base["row"] != row:
        raise UsageError("persisted friend audit row changed before judging commit")
    judging = {
        "complete": True,
        "judge": friend_key(spec),
        "shown_claim_ids": list(shown_claim_ids),
        "omitted_claim_ids": list(omitted_claim_ids),
        "verdicts": [record_to_dict(verdict) for verdict in verdicts],
    }
    parsed_path = store.friend_paths(round_no, spec.name)[1]
    parsed_batch = {"row": row, "judging": judging}
    parsed_payload = json.dumps(parsed_batch, sort_keys=True)
    store.write_sensitive_atomic(parsed_path, parsed_payload)
    captures = dict(base["captures"])
    captures["parsed"] = "sha256:" + hashlib.sha256(parsed_payload.encode("utf-8")).hexdigest()
    data = {**base, "version": 2, "captures": captures, "judging": judging}
    store.write_sensitive_atomic(path, json.dumps(data, sort_keys=True))


def durable_batch_claim_ids(store: RunStore, round_no: int, spec: FriendSpec) -> frozenset[str]:
    """Claim ids this judge's persisted batch actually records a vote on.

    Empty when there is no version-2 batch at all -- a missing audit file, or
    the version-1 shape rounds.py writes for a friend result that carried no
    judging batch.

    Deliberately cheap and non-raising: this is corroboration for the
    ledger, asked before the expensive reconstruction in
    `recover_judging_batch`, and a malformed audit here must read as "no
    corroboration" rather than as an error about a file the caller may never
    have needed.
    """
    path = store.friend_audit_path(round_no, spec.name)
    if not store.owned_regular_exists(path):
        return frozenset()
    try:
        payload = store.read_owned_bytes(path, max_bytes=MAX_JSON_FILE_BYTES)
        data = decode_json_object(payload, path=path, label="persisted friend audit")
    except (UsageError, OSError):
        return frozenset()
    if data.get("version") != 2:
        return frozenset()
    judging = data.get("judging")
    if type(judging) is not dict or judging.get("complete") is not True:
        return frozenset()
    if judging.get("judge") != friend_key(spec):
        return frozenset()
    raw_verdicts = judging.get("verdicts")
    if type(raw_verdicts) is not list:
        return frozenset()
    return frozenset(
        raw["claim_id"]
        for raw in raw_verdicts
        if type(raw) is dict and type(raw.get("claim_id")) is str
    )


def require_corroborated_verdicts(
    store: RunStore, round_no: int, spec: FriendSpec, durable_claim_ids: Sequence[str]
) -> None:
    """Refuse a ledger verdict that no persisted batch stands behind.

    Everything else a resume reads is treated as hostile input -- schema
    version, roster roles, security grants, quorum, snapshot identity and
    checkpoint counters are each validated or refused. claims.jsonl was the
    exception, and it was the input deciding whether work happens: a judge is
    given only the claims with no durable verdict, so forged verdicts for
    every contested claim left that slice empty, the judge undispatched, and
    the forgeries carried into the report as votes a friend had cast.

    Corroboration rather than authentication, because there is no secret here
    to authenticate with. A durable verdict may suppress dispatch only if the
    judge's own version-2 batch records a vote on that claim, and that batch
    binds the judge, the round, the prompt bytes and the parsed capture by
    digest. crossexam writes it BEFORE its first ledger append, so a ledger
    verdict with no batch behind it is not a state any real run reaches.

    Refused rather than re-dispatched: the ledger is append-only, so a second
    vote on an identity it already holds would leave two verdicts that later
    resumes read as a conflict -- trading a silent suppression for a run that
    cannot be recovered at all.
    """
    missing = sorted(set(durable_claim_ids) - durable_batch_claim_ids(store, round_no, spec))
    if not missing:
        return
    raise UsageError(
        f"cannot recover judging: the ledger records verdicts from {spec.name} in round "
        f"{round_no} on {', '.join(missing)}, but that judge has no persisted batch "
        "recording them. claims.jsonl is not authenticated, so it cannot be the only "
        "evidence a judge already voted. Start a new run."
    )


def recover_judging_batch(
    store: RunStore,
    round_no: int,
    spec: FriendSpec,
    shown_claim_ids: Sequence[str],
    prompt_text: str,
    *,
    adapter: Adapter | None,
    verdicts_already_durable: bool = False,
) -> RecoveredJudgeBatch | None:
    """Corroborate a complete captured batch and rebuild it from its raw output.

    A version-1 audit is the shape rounds.py writes for a friend result that
    carried no judging batch. When the ledger already holds every verdict
    this judge owes, finding one is expected and there is simply nothing to
    recover; otherwise it is a judging round whose batch was never captured,
    and replaying it from an unauthenticated file is refused.

    The exception is a version-1 audit with a parsed batch beside it: the
    state `persist_judging_batch` leaves when it dies between its two
    writes. That batch is checked exactly as a version-2 one would be and
    the version-2 commit is then completed.

    What the checks bind: the audit's prompt/raw/meta/err digests to those
    files, the parsed batch to the audit (by digest, or, here, by its row),
    and the verdicts to this judge, round and prompt slice. That is the
    first check, and it catches crashes and stray edits. It is not enough
    on its own, because there is no secret: whoever can write the run
    directory can write a self-consistent batch.

    So the saved verdicts are never what a resume counts on their word.
    The judge's `.raw` capture is re-read through the same normalize,
    salvage and screening path a live round uses (`judgeanswer`), with
    `adapter` supplying the envelope the live dispatch used (None for the
    fake friend). Raw output that no longer parses makes this a failed
    judge. A saved batch that disagrees with the rebuild is refused the
    same way, rather than replaced by the rebuild: either file may be the
    altered one, and a batch that disagrees with its own capture is no
    state a real run reaches. Both carry a downgrade naming the judge. This
    narrows a plant to raw output the parser accepts -- the same power a
    dishonest judge already has -- and is still corroboration, not
    authentication (see `require_corroborated_verdicts`).

    A failed judge's row with a saved batch beside it is refused outright
    on both paths, since no real run persists a batch for one.
    """
    path = store.friend_audit_path(round_no, spec.name)
    if not store.owned_regular_exists(path):
        return None
    payload = store.read_owned_bytes(path, max_bytes=MAX_JSON_FILE_BYTES)
    data = decode_json_object(payload, path=path, label="persisted friend audit")
    if _interrupted_commit_shape(data) and store.owned_regular_exists(
        store.friend_paths(round_no, spec.name)[1]
    ):
        return _complete_interrupted_commit(
            store, round_no, spec, shown_claim_ids, prompt_text, data, adapter
        )
    if data.get("version") == 1:
        if verdicts_already_durable:
            return None
        raw_row = data.get("row")
        if (
            type(raw_row) is dict
            and isinstance(raw_row.get("status"), str)
            and raw_row["status"].startswith("failed: ")
        ):
            if set(data) != {"version", "round", "name", "row", "captures"}:
                raise UsageError("persisted judging audit has an invalid shape")
            if data["round"] != round_no or data["name"] != spec.name:
                raise UsageError("persisted judging audit has the wrong identity")
            captures = data.get("captures")
            expected_prompt = "sha256:" + hashlib.sha256(prompt_text.encode("utf-8")).hexdigest()
            if type(captures) is not dict or captures.get("prompt") != expected_prompt:
                raise UsageError(
                    "persisted judging audit prompt disagrees with reconstructed bytes"
                )
            row = recover_result_audit(store, round_no, spec)
            if not str(row["status"]).startswith("failed: "):
                raise UsageError(
                    "cannot recover judging: the persisted audit has no authenticated "
                    "complete verdict batch"
                )
            return RecoveredJudgeBatch(row, (), tuple(shown_claim_ids))
        raise UsageError(
            "cannot recover judging: the persisted audit has no authenticated "
            "complete verdict batch"
        )
    if data.get("version") != 2:
        return None
    return _authenticate_batch(store, round_no, spec, shown_claim_ids, prompt_text, data, adapter)


def _interrupted_commit_shape(data: dict[str, Any]) -> bool:
    """Whether `data` is exactly the version-1 audit `persist_result` writes.

    Only that shape can precede a version-2 upgrade. A version-1 audit that
    still names a parsed capture is a downgraded version-2 one, not an
    interrupted commit, and gets no second chance here.
    """
    captures = data.get("captures")
    return (
        data.get("version") == 1
        and type(captures) is dict
        and set(captures) == {"prompt", "raw", "meta", "err"}
    )


def _complete_interrupted_commit(
    store: RunStore,
    round_no: int,
    spec: FriendSpec,
    shown_claim_ids: Sequence[str],
    prompt_text: str,
    data: dict[str, Any],
    adapter: Adapter | None,
) -> RecoveredJudgeBatch:
    """Finish a `persist_judging_batch` that died after its parsed write.

    The version-2 audit it would have written is rebuilt from the version-1
    audit and the parsed batch, put through the same checks a version-2
    audit gets -- identity, prompt slice, verdict identities, the
    prompt/raw/meta/err capture digests the version-1 audit binds, and the
    rebuild from the raw capture -- and only then written. A batch the
    rebuild refuses is left uncommitted.
    """
    if set(data) != {"version", "round", "name", "row", "captures"}:
        raise UsageError("persisted judging audit has an invalid shape")
    parsed_path = store.friend_paths(round_no, spec.name)[1]
    parsed_payload = store.read_owned_bytes(parsed_path, max_bytes=MAX_JSON_FILE_BYTES)
    parsed = decode_json_object(
        parsed_payload, path=parsed_path, label="persisted normalized judging batch"
    )
    if set(parsed) != {"row", "judging"} or parsed["row"] != data["row"]:
        raise UsageError("persisted judging audit disagrees with its parsed batch")
    captures = data["captures"]
    if type(captures) is not dict:
        raise UsageError("persisted friend audit has invalid capture bindings")
    upgraded = {
        **data,
        "version": 2,
        "captures": {
            **captures,
            "parsed": "sha256:" + hashlib.sha256(parsed_payload).hexdigest(),
        },
        "judging": parsed["judging"],
    }
    recovered = _authenticate_batch(
        store, round_no, spec, shown_claim_ids, prompt_text, upgraded, adapter
    )
    if recovered.refused:
        return recovered
    store.write_sensitive_atomic(
        store.friend_audit_path(round_no, spec.name), json.dumps(upgraded, sort_keys=True)
    )
    return recovered


def _authenticate_batch(
    store: RunStore,
    round_no: int,
    spec: FriendSpec,
    shown_claim_ids: Sequence[str],
    prompt_text: str,
    data: dict[str, Any],
    adapter: Adapter | None,
) -> RecoveredJudgeBatch:
    if set(data) != {"version", "round", "name", "row", "captures", "judging"}:
        raise UsageError("persisted judging audit has an invalid shape")
    if data["round"] != round_no or data["name"] != spec.name:
        raise UsageError("persisted judging audit has the wrong identity")
    raw_row = data["row"]
    if type(raw_row) is not dict or str(raw_row.get("status", "")).startswith("failed: "):
        # crossexam persists a batch only for a judge that answered; a failed
        # one gets its slice reported unjudged. A batch beside a failed row
        # (or a downgraded audit rebuilt as one) is no state a run reaches.
        raise UsageError("persisted judging audit is a failed judge with a verdict batch")
    judging = data["judging"]
    keys = {"complete", "judge", "shown_claim_ids", "omitted_claim_ids", "verdicts"}
    if type(judging) is not dict or set(judging) != keys or judging.get("complete") is not True:
        raise UsageError("persisted judging audit has an incomplete batch")
    expected_shown = list(shown_claim_ids)
    if judging.get("judge") != friend_key(spec) or judging.get("shown_claim_ids") != expected_shown:
        raise UsageError("persisted judging audit does not match the reconstructed prompt slice")
    omitted = judging.get("omitted_claim_ids")
    raw_verdicts = judging.get("verdicts")
    if (
        type(omitted) is not list
        or not all(type(item) is str for item in omitted)
        or len(set(omitted)) != len(omitted)
        or type(raw_verdicts) is not list
    ):
        raise UsageError("persisted judging audit has an invalid verdict batch")
    verdicts: list[Verdict] = []
    for raw in raw_verdicts:
        record = record_from_dict(raw)
        if not isinstance(record, Verdict):
            raise UsageError("persisted judging audit contains a non-verdict record")
        if record.judge != friend_key(spec) or record.round != round_no:
            raise UsageError("persisted judging audit verdict has the wrong identity")
        verdicts.append(record)
    identities = [verdict.claim_id for verdict in verdicts]
    if len(set(identities)) != len(identities) or any(
        item not in expected_shown for item in identities
    ):
        raise UsageError("persisted judging audit verdicts do not match the prompt slice")
    expected_omitted = [claim_id for claim_id in expected_shown if claim_id not in identities]
    if omitted != expected_omitted:
        raise UsageError("persisted judging audit omissions do not complete its prompt slice")
    captures = data.get("captures")
    expected_prompt = "sha256:" + hashlib.sha256(prompt_text.encode("utf-8")).hexdigest()
    if type(captures) is not dict or captures.get("prompt") != expected_prompt:
        raise UsageError("persisted judging audit prompt disagrees with reconstructed bytes")
    parsed_path = store.friend_paths(round_no, spec.name)[1]
    parsed_payload = store.read_owned_bytes(parsed_path, max_bytes=MAX_JSON_FILE_BYTES)
    if captures.get("parsed") != "sha256:" + hashlib.sha256(parsed_payload).hexdigest():
        raise UsageError("persisted judging audit parsed batch capture was modified")
    parsed = decode_json_object(
        parsed_payload, path=parsed_path, label="persisted normalized judging batch"
    )
    if parsed != {"row": data["row"], "judging": judging}:
        raise UsageError("persisted judging audit disagrees with its parsed batch")
    row = recover_result_audit(store, round_no, spec)
    return _rebuild_from_raw(
        store, round_no, spec, expected_shown, row, captures, verdicts, omitted, adapter
    )


def _rebuild_from_raw(
    store: RunStore,
    round_no: int,
    spec: FriendSpec,
    shown: list[str],
    row: dict[str, Any],
    captures: dict[str, Any],
    saved_verdicts: list[Verdict],
    saved_omitted: list[str],
    adapter: Adapter | None,
) -> RecoveredJudgeBatch:
    """Re-derive the batch from the raw capture and keep it only if it agrees.

    The raw bytes are read once and checked against the audit's digest here,
    so the bytes parsed are the bytes corroborated.
    """
    raw_path = store.friend_paths(round_no, spec.name)[0]
    raw_bytes = store.read_owned_bytes(raw_path, max_bytes=MAX_CAPTURE_BYTES)
    if captures.get("raw") != "sha256:" + hashlib.sha256(raw_bytes).hexdigest():
        raise UsageError("persisted friend audit raw capture was modified")
    result = reparse_judge_output(raw_bytes.decode("utf-8", errors="replace"), adapter)
    if not result.succeeded:
        reason = "; ".join(result.errors) or "unusable output"
        return _refused(
            row,
            spec,
            shown,
            f"recovered judging output no longer parses: {reason}",
            f"round {round_no}: {spec.name}'s captured judging output no longer parses "
            f"({reason}); its saved batch was refused and it counts as a failed judge "
            "this round.",
        )
    screened = screen_judge_answer(spec, round_no, result, shown, store.ledger.rejection_reason)
    if list(screened.accepted) != saved_verdicts or screened.unjudged(shown) != saved_omitted:
        return _refused(
            row,
            spec,
            shown,
            "recovered judging batch disagrees with its raw capture",
            f"round {round_no}: {spec.name}'s saved judging batch disagrees with what its "
            "captured raw output parses to; the batch was refused and it counts as a "
            "failed judge this round.",
        )
    notes = (screened.salvage_note,) if screened.salvage_note is not None else ()
    return RecoveredJudgeBatch(
        row,
        tuple(saved_verdicts),
        tuple(saved_omitted),
        downgrades=notes + screened.discard_notes,
    )


def _refused(
    row: dict[str, Any], spec: FriendSpec, shown: list[str], reason: str, note: str
) -> RecoveredJudgeBatch:
    """A judge whose recovered batch is not counted: failed, its slice unjudged."""
    from .runmeta_contract import normalize_friend_rows

    orphan_suffix = " [orphans suspected]"
    status = f"failed: {failure_summary(reason)}"
    if row.get("diagnostics"):
        status += f" (stderr: {row['diagnostics']}; full text in {row['diagnostics_path']})"
    if str(row["status"]).endswith(orphan_suffix):
        status += orphan_suffix
    [failed] = normalize_friend_rows(
        [{**row, "status": status}],
        {spec.name},
        {spec.name: (spec.independent, spec.host_self_review)},
    )
    return RecoveredJudgeBatch(failed, (), tuple(shown), downgrades=(note,), refused=True)
