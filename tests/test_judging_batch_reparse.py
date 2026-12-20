"""Resume rebuilds a judge's verdicts from its raw capture (#17).

The saved parsed batch is corroborated against its digests first, as before,
but the verdicts a resume counts are the ones the judge's `.raw` output
parses to through the same normalize / salvage / screening path a live round
uses. A saved batch that disagrees with that rebuild is refused, and raw
output that no longer parses is a failed judge.
"""

import hashlib
import json
import threading

import pytest

from afriend import rounds as rounds_mod
from afriend.adapters import Capability, FriendSpec
from afriend.authority import ExternalToolPolicy
from afriend.ceilings import Budget
from afriend.commands import crossexam as crossexam_mod
from afriend.commands.crossexam import run_rounds
from afriend.errors import UsageError
from afriend.judgebatch import persist_judging_batch, recover_judging_batch
from afriend.ledger import Claim, Verdict, record_to_dict
from afriend.normalize import NormalizeResult, normalize
from afriend.reviewstate import ReviewState
from afriend.rounds import persist_result
from afriend.runstore import RunStore
from afriend.spawn import SpawnResult
from afriend.verdictschema import VERDICT_CONTRACT

CLAIM_IDS = ["c-0001@1", "c-0002@1"]
SPEC = FriendSpec("first-ops-0", "fake", "first", None, None, "doc", 30)


def _vote(verdict: str) -> dict[str, object]:
    return {
        "claim_id": CLAIM_IDS[0],
        "verdict": verdict,
        "confidence": "high",
        "evidence_assessment": "confirmed",
        "reasoning": f"{verdict} after checking",
        "counter_evidence": None,
        "amended_claim": None,
    }


def _verdict(verdict: str) -> Verdict:
    vote = _vote(verdict)
    return Verdict(
        CLAIM_IDS[0],
        "fake/first",
        2,
        verdict,
        "high",
        "confirmed",
        str(vote["reasoning"]),
        None,
        None,
    )


def _spawn(raw: str, result: NormalizeResult | None = None) -> SpawnResult:
    return SpawnResult(
        argv=["fake"],
        exit_code=0,
        stdout=raw,
        stderr="",
        duration_s=0.1,
        timed_out=False,
        result=result or normalize(raw, contract=VERDICT_CONTRACT),
        failure_reason=None,
        orphans_suspected=False,
    )


def _committed(tmp_path, raw: str, verdict: Verdict, result: NormalizeResult | None = None):
    store = RunStore(tmp_path, "run-judging-reparse")
    store.write_sensitive(store.friend_prompt_path(2, SPEC.name), "prompt")
    row = persist_result(
        store,
        2,
        SPEC,
        Capability(False, True, "none"),
        _spawn(raw, result),
        "fake",
        ExternalToolPolicy.DENY,
    )
    persist_judging_batch(store, 2, SPEC, row, CLAIM_IDS, [CLAIM_IDS[1]], [verdict])
    return store, row


def _recover(store):
    return recover_judging_batch(store, 2, SPEC, CLAIM_IDS, "prompt", adapter=None)


def _plant_consistent_v2(store, verdict: Verdict) -> None:
    """Rewrite the parsed batch AND every digest that binds it."""
    parsed_path = store.friend_paths(2, SPEC.name)[1]
    parsed = json.loads(parsed_path.read_text())
    parsed["judging"]["verdicts"] = [record_to_dict(verdict)]
    payload = json.dumps(parsed, sort_keys=True)
    parsed_path.write_text(payload)
    audit_path = store.friend_audit_path(2, SPEC.name)
    audit = json.loads(audit_path.read_text())
    audit["judging"] = parsed["judging"]
    audit["captures"]["parsed"] = "sha256:" + hashlib.sha256(payload.encode()).hexdigest()
    audit_path.write_text(json.dumps(audit, sort_keys=True))


def test_a_genuine_batch_recovers_the_verdicts_its_raw_output_parses_to(tmp_path):
    store, row = _committed(
        tmp_path, json.dumps({"verdicts": [_vote("refuted")]}), _verdict("refuted")
    )

    recovered = _recover(store)

    assert recovered is not None
    assert recovered.verdicts == (_verdict("refuted"),)
    assert recovered.omitted_claim_ids == (CLAIM_IDS[1],)
    assert recovered.row == row
    assert recovered.downgrades == ()


def test_a_self_consistent_planted_batch_is_refused_not_counted(tmp_path):
    store, _row = _committed(
        tmp_path, json.dumps({"verdicts": [_vote("refuted")]}), _verdict("refuted")
    )
    _plant_consistent_v2(store, _verdict("upheld"))

    recovered = _recover(store)

    assert recovered is not None
    assert recovered.verdicts == ()
    assert recovered.omitted_claim_ids == tuple(CLAIM_IDS)
    assert str(recovered.row["status"]).startswith("failed: ")
    assert "disagrees with its raw capture" in str(recovered.row["status"])
    [note] = recovered.downgrades
    assert SPEC.name in note and "round 2" in note and "refused" in note


def test_a_planted_interrupted_commit_is_refused_and_not_completed(tmp_path):
    store = RunStore(tmp_path, "run-judging-reparse-v1")
    store.write_sensitive(store.friend_prompt_path(2, SPEC.name), "prompt")
    raw = json.dumps({"verdicts": [_vote("refuted")]})
    row = persist_result(
        store,
        2,
        SPEC,
        Capability(False, True, "none"),
        _spawn(raw),
        "fake",
        ExternalToolPolicy.DENY,
    )
    judging = {
        "complete": True,
        "judge": "fake/first",
        "shown_claim_ids": CLAIM_IDS,
        "omitted_claim_ids": [CLAIM_IDS[1]],
        "verdicts": [record_to_dict(_verdict("upheld"))],
    }
    store.write_sensitive_atomic(
        store.friend_paths(2, SPEC.name)[1],
        json.dumps({"row": row, "judging": judging}, sort_keys=True),
    )

    recovered = _recover(store)

    assert recovered is not None
    assert recovered.verdicts == ()
    assert str(recovered.row["status"]).startswith("failed: ")
    assert json.loads(store.friend_audit_path(2, SPEC.name).read_text())["version"] == 1


def test_a_salvaged_raw_recovers_with_the_salvage_downgrade_a_live_round_records(tmp_path):
    raw = json.dumps({"verdict": [_vote("refuted")]})
    live = normalize(raw, contract=VERDICT_CONTRACT)
    assert live.succeeded and live.salvaged is not None
    store, _row = _committed(tmp_path, raw, _verdict("refuted"))

    recovered = _recover(store)

    assert recovered is not None
    assert recovered.verdicts == (_verdict("refuted"),)
    assert recovered.downgrades == (f"round 2: {SPEC.name} {live.salvaged}",)


def test_raw_output_that_no_longer_parses_is_a_failed_judge(tmp_path):
    # The batch was committed from a payload the raw bytes do not hold: as
    # if an earlier parser accepted it, or the raw capture was swapped
    # together with its digest.
    store, _row = _committed(
        tmp_path,
        "the judge printed prose and no JSON",
        _verdict("upheld"),
        NormalizeResult({"verdicts": [_vote("upheld")]}, [], True),
    )

    recovered = _recover(store)

    assert recovered is not None
    assert recovered.verdicts == ()
    assert recovered.omitted_claim_ids == tuple(CLAIM_IDS)
    assert str(recovered.row["status"]).startswith("failed: ")
    assert "no longer parses" in str(recovered.row["status"])
    [note] = recovered.downgrades
    assert SPEC.name in note and "no longer parses" in note


def test_digest_corroboration_still_runs_before_the_rebuild(tmp_path):
    store, _row = _committed(
        tmp_path, json.dumps({"verdicts": [_vote("refuted")]}), _verdict("refuted")
    )
    parsed_path = store.friend_paths(2, SPEC.name)[1]
    parsed_path.write_text(parsed_path.read_text().replace("refuted", "upheld"))

    with pytest.raises(UsageError, match="parsed batch capture was modified"):
        _recover(store)


def _claims() -> list[Claim]:
    base = dict(
        supersedes=None,
        origin=["other/ops"],
        lens="ops",
        round=1,
        advisory=False,
        severity="high",
        claim="guard missing",
        location="src/a.py:1",
        evidence="evidence",
        failure_scenario="failure",
        suggested_fix="fix",
    )
    return [Claim(id=claim_id, **base) for claim_id in CLAIM_IDS]


def _run(store, artifact):
    return run_rounds(
        [SPEC],
        _claims(),
        store,
        ReviewState.replay(store.ledger.records()),
        {},
        None,
        artifact.parent / "schema.json",
        artifact,
        "artifact",
        None,
        None,
        threading.Event(),
        Budget(max_calls=10, started=0.0),
        2,
        now=lambda: 0.0,
    )


def _crash_before_first_append(monkeypatch, tmp_path, raw: str):
    store = RunStore(tmp_path, "run-judging-reparse-e2e")
    for claim in _claims():
        store.ledger.append(claim)
    artifact = tmp_path / "artifact.md"
    artifact.write_text("artifact")
    monkeypatch.setattr(
        crossexam_mod,
        "dispatch_round",
        lambda *_a, **_k: rounds_mod.DispatchRoundOutcome(
            [(SPEC, Capability(False, True, "none"), _spawn(raw), ExternalToolPolicy.DENY)]
        ),
    )
    original_append = store.ledger.append

    def crash(record):
        if isinstance(record, Verdict):
            raise RuntimeError("injected verdict append crash")
        original_append(record)

    monkeypatch.setattr(store.ledger, "append", crash)
    with pytest.raises(RuntimeError, match="injected"):
        _run(store, artifact)
    monkeypatch.setattr(store.ledger, "append", original_append)
    monkeypatch.setattr(
        crossexam_mod,
        "dispatch_round",
        lambda *_a, **_k: pytest.fail("a captured judging batch was redispatched"),
    )
    return store, artifact


def test_resume_surfaces_the_salvage_downgrade_the_live_round_recorded(monkeypatch, tmp_path):
    vote = _vote("refuted")
    vote["claim_id"] = CLAIM_IDS[0]
    second = {**vote, "claim_id": CLAIM_IDS[1]}
    raw = json.dumps({"verdict": [vote, second]})
    note = normalize(raw, contract=VERDICT_CONTRACT).salvaged
    store, artifact = _crash_before_first_append(monkeypatch, tmp_path, raw)

    outcome = _run(store, artifact)

    assert f"round 2: {SPEC.name} {note}" in outcome.downgrades
    assert [v.verdict for v in store.ledger.records() if isinstance(v, Verdict)] == [
        "refuted",
        "refuted",
    ]


def test_resume_refuses_a_planted_batch_and_counts_the_judge_failed(monkeypatch, tmp_path):
    votes = [_vote("refuted"), {**_vote("refuted"), "claim_id": CLAIM_IDS[1]}]
    store, artifact = _crash_before_first_append(
        monkeypatch, tmp_path, json.dumps({"verdicts": votes})
    )
    parsed_path = store.friend_paths(2, SPEC.name)[1]
    parsed = json.loads(parsed_path.read_text())
    for entry in parsed["judging"]["verdicts"]:
        entry["verdict"] = "upheld"
    payload = json.dumps(parsed, sort_keys=True)
    parsed_path.write_text(payload)
    audit_path = store.friend_audit_path(2, SPEC.name)
    audit = json.loads(audit_path.read_text())
    audit["judging"] = parsed["judging"]
    audit["captures"]["parsed"] = "sha256:" + hashlib.sha256(payload.encode()).hexdigest()
    audit_path.write_text(json.dumps(audit, sort_keys=True))

    outcome = _run(store, artifact)

    assert not [v for v in store.ledger.records() if isinstance(v, Verdict)]
    assert outcome.incomplete
    [row] = [row for row in outcome.friends_meta if row["round"] == 2]
    assert str(row["status"]).startswith("failed: ")
    assert any(SPEC.name in d and "refused" in d for d in outcome.downgrades)
