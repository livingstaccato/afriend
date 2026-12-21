"""Value-level validation for configuration restored from ``run.json``.

The normal CLI validates these values after constructing an argparse namespace.
Resume treats the file as hostile input, so it must establish the same invariants
before constructing either that namespace or any roster objects.
"""

from collections.abc import Mapping, Sequence
import copy
from typing import Any

from ..errors import UsageError
from ..ledger import Alias, Claim
from ..orchestrator import MergeDecision
from ..outcomes import json_node_count
from ..runmeta_contract import JUDGING_MODES
from ..trust import MODEL_RE

_POSITIVE_SETTINGS = frozenset(
    {
        "timeout",
        "max_friends",
        "max_calls",
        "require_friends",
        "max_rounds",
        "max_wall_clock",
        "max_loop_iterations",
        "max_tokens",
    }
)


def bounded_metadata_copy(raw: Mapping[str, Any]) -> dict[str, Any]:
    """Bound hostile metadata before recursive copying can exhaust Python."""
    try:
        value = raw if type(raw) is dict else dict(raw)
    except (TypeError, ValueError) as exc:
        raise UsageError(f"cannot resume: saved run metadata is not a mapping: {exc}") from exc
    validate_metadata_bound(value)
    try:
        return copy.deepcopy(value)
    except (RecursionError, TypeError, ValueError) as exc:
        raise UsageError(
            f"cannot resume: saved run metadata cannot be copied safely: {exc}"
        ) from exc


def validate_metadata_bound(value: object) -> None:
    try:
        json_node_count(value, "saved run metadata")
    except (RecursionError, TypeError, ValueError) as exc:
        raise UsageError(
            f"cannot resume: saved run metadata exceeds the metadata bound: {exc}"
        ) from exc


def _saved_error(name: str, value: object, expected: str) -> UsageError:
    option = name.replace("_", "-")
    return UsageError(f"cannot resume: saved --{option}={value!r}: expected {expected}")


def _validate_saved_path(name: str, value: object, *, optional: bool) -> None:
    if value is None and optional:
        return
    if not isinstance(value, str) or not value or "\x00" in value:
        raise _saved_error(name, value, "a nonempty path without NUL bytes")


def validate_saved_invocation(saved: dict[str, Any]) -> None:
    """Reject semantic-invalid restored values before object construction."""
    for name in _POSITIVE_SETTINGS:
        value = saved.get(name)
        if value is not None and (type(value) is not int or value <= 0):
            raise _saved_error(name, value, "a positive integer")

    model = saved.get("model")
    if model is not None and (not isinstance(model, str) or MODEL_RE.fullmatch(model) is None):
        raise _saved_error("model", model, f"a value matching {MODEL_RE.pattern!r}")

    _validate_saved_path("artifact", saved.get("artifact"), optional=False)
    if "roster" in saved:
        _validate_saved_path("roster", saved["roster"], optional=True)

    enabled = set(saved.get("enable_provider", []))
    disabled = set(saved.get("disable_provider", []))
    if contradictory := enabled & disabled:
        raise UsageError(
            f"cannot resume: provider(s) {sorted(contradictory)} were passed to both "
            "--enable-provider and --disable-provider"
        )

    mode = saved.get("mode")
    max_rounds = saved.get("max_rounds")
    if mode in JUDGING_MODES and max_rounds is not None and max_rounds < 2:
        raise UsageError(
            f"cannot resume: --max-rounds={max_rounds} leaves no judging round for --mode {mode}"
        )


def validated_response_checkpoint(
    meta: dict[str, Any], *, round_no: int, question: str, request_digest: str
) -> dict[str, Any] | None:
    raw = meta.get("applied_response")
    if raw is None:
        if meta.get("lifecycle_state") == "response-applied":
            raise UsageError("cannot resume: response-applied checkpoint has no applied_response")
        return None
    if type(raw) is not dict:
        raise UsageError("cannot resume: saved applied_response has an invalid shape")
    # request_sha256 is required. It used to be optional for a checkpoint
    # already in `response-applied`, and the comparison below defaulted the
    # missing key to the value it was being checked against -- so the one
    # field binding a saved response to the request it answers was satisfied
    # by being absent.
    keys = {"version", "round", "question", "request_sha256", "sha256", "records"}
    if frozenset(raw) != frozenset(keys):
        raise UsageError("cannot resume: saved applied_response has an invalid shape")
    digest = raw.get("sha256")
    records = raw.get("records")
    if (
        raw.get("version") != 1
        or raw.get("round") != round_no
        or raw.get("question") != question
        or raw["request_sha256"] != request_digest
        or type(records) is not int
        or records < 0
        or not isinstance(digest, str)
        or len(digest) != 71
        or not digest.startswith("sha256:")
        or any(char not in "0123456789abcdef" for char in digest[7:])
    ):
        raise UsageError("cannot resume: saved applied_response is inconsistent with this halt")
    return raw


def resumed_progress(records: Sequence[object], round_no: int) -> tuple[list[Claim], list[Alias]]:
    """How much of THIS round's RESPONSE.json the ledger already reflects.

    Read from the ledger itself, the same source `canonical_claims` and
    `next_claim_number` already read, rather than a separate progress file
    -- the append-only log is already this module's source of truth for
    "what actually happened", including what happened in an attempt that
    then crashed.

    A crash between appending a ledger record and `_mark_response_consumed`
    renaming RESPONSE.json used to mean every retry re-read the identical,
    still-present file from the start: extraction re-appended findings
    already written under fresh ids, and merge crashed outright, because
    `canonical_claims` had already folded away a `duplicate` id the response
    still names -- turning one crash into a run permanently unable to
    resume.

    Two independent counts, because the two branches record progress
    differently:

    * `extracted` -- the `lens="extracted"` claims already carrying this
      round number, in durable order. The caller requires them to equal the
      response prefix before skipping them.
    * `merged` -- the orchestrator Alias records for this round, in durable
      order. Exact-dedup aliases are unrelated progress and are excluded;
      the caller requires every retained alias to equal the response prefix.
    """
    extracted: list[Claim] = []
    merged: list[Alias] = []
    for record in records:
        if isinstance(record, Claim) and record.round == round_no and record.lens == "extracted":
            extracted.append(record)
        elif (
            isinstance(record, Alias)
            and record.round == round_no
            and record.source == "orchestrator"
        ):
            merged.append(record)
    return extracted, merged


def validate_partial_extraction(
    previous: Sequence[Claim], extracted: Sequence[dict[str, Any]], round_no: int
) -> None:
    if len(previous) > len(extracted):
        raise UsageError("cannot resume: partial extraction ledger does not match response")
    for claim, finding in zip(previous, extracted, strict=False):
        expected = (
            [finding.get("friend", "orchestrator")],
            round_no,
            finding["severity"],
            finding["claim"],
            finding.get("location"),
            finding["evidence"],
            finding["failure_scenario"],
            finding["suggested_fix"],
        )
        actual = (
            claim.origin,
            claim.round,
            claim.severity,
            claim.claim,
            claim.location,
            claim.evidence,
            claim.failure_scenario,
            claim.suggested_fix,
        )
        if claim.supersedes is not None or claim.advisory or actual != expected:
            raise UsageError("cannot resume: partial extraction ledger does not match response")


def validate_partial_merges(
    previous: Sequence[Alias], decisions: Sequence[MergeDecision], round_no: int
) -> None:
    if len(previous) > len(decisions):
        raise UsageError("cannot resume: partial merge ledger does not match response")
    for alias, decision in zip(previous, decisions, strict=False):
        expected = Alias(
            canonical=decision.canonical,
            duplicate=decision.duplicate,
            round=round_no,
            source="orchestrator",
            rationale=decision.rationale or "adjudicated by orchestrator",
        )
        if alias != expected:
            raise UsageError("cannot resume: partial merge ledger does not match response")
