"""Deterministic salvage of a judge's verdicts that arrived in the wrong shape.

Derived from the failures in a real run store: a kimi judge answered
`{"verdict": [...]}` -- the right objects under the wrong key -- and the whole
round was discarded as "no 'verdicts' array". Salvage re-reads only shapes that
unambiguously hold complete verdict objects, hands them to the unchanged
validation, and says it did. Nothing is invented: a missing field stays missing
and the round still fails.
"""

import json
from pathlib import Path

from afriend.adapters import load_adapters
from afriend.normalize import normalize
from afriend.verdictschema import VERDICT_CONTRACT

FIXTURES = Path(__file__).parent / "fixtures"
ADAPTERS = Path(__file__).parent.parent / "src" / "afriend" / "assets" / "adapters"


def entry(cid="c-0001@1", **overrides):
    base = {
        "claim_id": cid,
        "verdict": "upheld",
        "confidence": "high",
        "evidence_assessment": "confirmed",
        "reasoning": "the cited line says what the claim says",
        "counter_evidence": None,
        "amended_claim": None,
    }
    base.update(overrides)
    return base


def read(text):
    return normalize(text, contract=VERDICT_CONTRACT)


def test_the_real_kimi_singular_key_shape_is_salvaged():
    kimi = load_adapters(ADAPTERS)["kimi"]
    raw = (FIXTURES / "kimi_judging_verdict_singular_key.ndjson").read_text()
    result = normalize(
        raw, envelope=kimi.envelope, structured_output=True, contract=VERDICT_CONTRACT
    )
    assert result.succeeded
    assert [v["claim_id"] for v in result.payload["verdicts"]] == ["c-0001@1", "c-0002@1"]
    assert result.salvaged is not None and "verdict" in result.salvaged


def test_a_well_formed_payload_is_never_marked_salvaged():
    result = read(json.dumps({"verdicts": [entry()]}))
    assert result.succeeded and result.salvaged is None


def test_a_bare_list_of_verdict_objects_is_salvaged():
    result = read(json.dumps([entry("c-0001@1"), entry("c-0002@1")]))
    assert result.succeeded
    assert len(result.payload["verdicts"]) == 2
    assert result.salvaged is not None


def test_a_fenced_bare_list_is_salvaged():
    result = read("Here you go:\n```json\n" + json.dumps([entry()]) + "\n```\n")
    assert result.succeeded and result.salvaged is not None


def test_a_single_verdict_object_is_salvaged():
    result = read(json.dumps(entry()))
    assert result.succeeded
    assert result.payload == {"verdicts": [entry()]}
    assert result.salvaged is not None


def test_salvaged_objects_are_passed_through_byte_for_byte():
    original = entry(reasoning="unicode \u2014 kept, as-is")
    result = read(json.dumps({"verdict": [original]}))
    assert result.payload["verdicts"] == [original]


def test_an_invalid_verdict_is_not_rescued_by_a_better_shape():
    bad = entry(confidence=0.99)
    result = read(json.dumps([bad]))
    assert not result.succeeded and result.salvaged is None
    result = read(json.dumps({"verdict": [bad]}))
    assert not result.succeeded and result.salvaged is None


def test_no_field_is_filled_in():
    incomplete = {"claim_id": "c-0001@1", "verdict": "upheld", "confidence": "high"}
    for shape in ([incomplete], {"verdict": [incomplete]}, incomplete):
        result = read(json.dumps(shape))
        assert not result.succeeded and result.salvaged is None


def test_ambiguous_output_is_not_salvaged():
    two_docs = "```json\n" + json.dumps([entry("c-0001@1")]) + "\n```\n```json\n"
    two_docs += json.dumps([entry("c-0002@1")]) + "\n```"
    assert not read(two_docs).succeeded
    both_keys = {"verdict": [entry("c-0001@1")], "notes": "extra"}
    assert not read(json.dumps(both_keys)).succeeded


def test_a_list_mixing_verdicts_and_other_things_is_not_salvaged():
    assert not read(json.dumps([entry(), {"note": "x"}])).succeeded
    assert not read(json.dumps([entry(), "stray"])).succeeded


def test_an_empty_list_is_not_a_verdict():
    assert not read("[]").succeeded
    assert not read('{"verdict": []}').succeeded


def test_other_wrapper_keys_are_not_guessed_at():
    for key in ("results", "judgments", "claims"):
        assert not read(json.dumps({key: [entry()]})).succeeded


def test_a_map_keyed_by_claim_id_is_not_salvaged():
    assert not read(json.dumps({"c-0001@1": entry()})).succeeded


def test_duplicate_claim_ids_still_fail_validation():
    assert not read(json.dumps([entry(), entry()])).succeeded
