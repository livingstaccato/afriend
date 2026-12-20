"""From a judge's answer to the verdicts a judging round may count.

One path, used twice. A live round runs it on the payload `normalize` just
produced; `afriend run --resume` runs it again on the judge's captured `.raw`
output when it recovers an interrupted round (see `judgebatch`). Keeping the
two on the same code is the point: a resume must count exactly what the live
round would have counted from the same bytes, and record the same
downgrades, rather than trusting a saved copy of the result.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from . import verdicts as vd
from .adapters import Adapter, FriendSpec, friend_key
from .http_transport import response_text
from .ledger import Record, Verdict
from .normalize import NormalizeResult, normalize
from .verdictschema import VERDICT_CONTRACT


def parse_verdicts(payload: dict[str, Any], judge: str, round_no: int) -> list[Verdict]:
    """Turn one judge's validated payload into Verdict records.

    The payload has already passed VERDICT_CONTRACT.validate inside
    normalize, so the required fields are present and well-typed; this only
    shapes them. `judge` comes from the runner, never from the payload -- a
    friend does not get to say who it is.
    """
    out = []
    # See critique.run_critique: nullable container, so `or []`.
    for entry in payload.get("verdicts") or []:
        out.append(
            Verdict(
                claim_id=entry["claim_id"],
                judge=judge,
                round=round_no,
                verdict=entry["verdict"],
                confidence=entry["confidence"],
                evidence_assessment=entry.get("evidence_assessment") or "",
                reasoning=entry["reasoning"],
                counter_evidence=entry.get("counter_evidence"),
                amended_claim=entry.get("amended_claim"),
            )
        )
    return out


def reparse_judge_output(raw: str, adapter: Adapter | None) -> NormalizeResult:
    """Read captured judge output the way the live dispatch read it.

    `adapter` is None for the test-only fake friend, which dispatch also
    normalizes with no envelope and no structured-output hint. An http
    friend's capture is the whole reply body, and the live transport
    normalized only the model text inside it.
    """
    if adapter is None:
        return normalize(raw, contract=VERDICT_CONTRACT)
    text = response_text(raw) if adapter.transport == "http" else raw
    return normalize(
        text,
        envelope=adapter.envelope,
        structured_output=adapter.structured_output,
        contract=VERDICT_CONTRACT,
    )


@dataclass(frozen=True)
class ScreenedAnswer:
    """What one judge's successful answer contributes to its round.

    `accepted` are the verdicts the round counts, in answer order. `omitted`
    are shown claims it returned nothing on and `dropped` are claims whose
    verdict the ledger would refuse; both are unjudged by this judge.
    """

    accepted: tuple[Verdict, ...]
    omitted: frozenset[str]
    dropped: frozenset[str]
    salvage_note: str | None
    omitted_note: str | None
    discard_notes: tuple[str, ...]

    def unjudged(self, shown_order: Sequence[str]) -> list[str]:
        return [claim_id for claim_id in shown_order if claim_id in self.omitted | self.dropped]


def screen_judge_answer(
    spec: FriendSpec,
    round_no: int,
    result: NormalizeResult,
    shown_order: Sequence[str],
    rejection_reason: Callable[[Record], str | None],
) -> ScreenedAnswer:
    """Parse, downgrade and filter a judge's successful answer.

    The evidence-symmetry rewrite is applied before anything counts a
    verdict; a verdict outside the judge's slice is discarded; one the
    ledger would refuse to append is dropped and its claim left unjudged.
    """
    salvage_note = (
        f"round {round_no}: {spec.name} {result.salvaged}" if result.salvaged is not None else None
    )
    cast = parse_verdicts(result.payload or {}, friend_key(spec), round_no)
    # The rewrite, applied before anything counts the verdict: an
    # unverifiable dispositive verdict is not dispositive.
    cast = [vd.downgrade_unverifiable(v) for v in cast]
    shown = set(shown_order)
    omitted = shown - {v.claim_id for v in cast}
    omitted_note = (
        f"round {round_no}: {spec.name} was shown {len(shown)} claim(s) "
        f"and returned no verdict on {sorted(omitted)}; those claims "
        "were not judged by it."
        if omitted
        else None
    )
    accepted: list[Verdict] = []
    dropped: set[str] = set()
    notes: list[str] = []
    for verdict in cast:
        if verdict.claim_id not in shown:
            notes.append(
                f"round {round_no}: {spec.name} returned a verdict on "
                f"{verdict.claim_id!r}, which was not in its slice; discarded."
            )
            continue
        refusal = rejection_reason(verdict)
        if refusal is not None:
            dropped.add(verdict.claim_id)
            notes.append(
                f"round {round_no}: {spec.name}'s verdict on {verdict.claim_id} "
                f"was dropped and is not in the ledger or the report -- {refusal}"
            )
            continue
        accepted.append(verdict)
    return ScreenedAnswer(
        tuple(accepted),
        frozenset(omitted),
        frozenset(dropped),
        salvage_note,
        omitted_note,
        tuple(notes),
    )
