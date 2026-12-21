"""A crash between the parsed batch write and the version-2 audit write.

persist_judging_batch writes `<friend>.json` first and then upgrades the
audit to version 2. Death between them leaves a version-1 "ok" audit next to
a complete parsed batch; resume must finish that commit, not refuse it.
"""

import json

import pytest

from afriend.adapters import Capability, FriendSpec
from afriend.authority import ExternalToolPolicy
from afriend.errors import UsageError
from afriend.judgebatch import persist_judging_batch, recover_judging_batch
from afriend.ledger import Verdict
from afriend.normalize import NormalizeResult
from afriend.rounds import persist_result
from afriend.runstore import RunStore
from afriend.spawn import SpawnResult

CLAIM_IDS = ["c-0001@1", "c-0002@1"]
# What the judge printed; the recovered verdict is rebuilt from it.
VOTE = {
    "claim_id": CLAIM_IDS[0],
    "verdict": "upheld",
    "confidence": "high",
    "evidence_assessment": "confirmed",
    "reasoning": "stands",
    "counter_evidence": None,
    "amended_claim": None,
}


class _Crash(BaseException):
    pass


def _interrupted_commit(monkeypatch, tmp_path):
    spec = FriendSpec("first-ops-0", "fake", "first", None, None, "doc", 30)
    store = RunStore(tmp_path, "run-interrupted-judging-commit")
    store.write_sensitive(store.friend_prompt_path(2, spec.name), "prompt")
    result = SpawnResult(
        argv=["fake"],
        exit_code=0,
        stdout=json.dumps({"verdicts": [VOTE]}),
        stderr="",
        duration_s=0.1,
        timed_out=False,
        result=NormalizeResult({}, [], True),
        failure_reason=None,
        orphans_suspected=False,
    )
    row = persist_result(
        store, 2, spec, Capability(False, True, "none"), result, "fake", ExternalToolPolicy.DENY
    )
    verdict = Verdict(
        CLAIM_IDS[0], "fake/first", 2, "upheld", "high", "confirmed", "stands", None, None
    )
    audit = store.friend_audit_path(2, spec.name)
    real_write = store.write_sensitive_atomic

    def crash_on_audit(path, text):
        if path == audit:
            raise _Crash("died between the parsed batch and the audit upgrade")
        return real_write(path, text)

    monkeypatch.setattr(store, "write_sensitive_atomic", crash_on_audit)
    with pytest.raises(_Crash):
        persist_judging_batch(store, 2, spec, row, CLAIM_IDS, [CLAIM_IDS[1]], [verdict])
    monkeypatch.setattr(store, "write_sensitive_atomic", real_write)
    assert json.loads(audit.read_text())["version"] == 1
    assert store.friend_paths(2, spec.name)[1].exists()
    return store, spec, row, verdict


def test_v1_audit_with_parsed_batch_recovers_and_completes_the_commit(monkeypatch, tmp_path):
    store, spec, row, verdict = _interrupted_commit(monkeypatch, tmp_path)

    recovered = recover_judging_batch(store, 2, spec, CLAIM_IDS, "prompt", adapter=None)

    assert recovered is not None
    assert recovered.verdicts == (verdict,)
    assert recovered.omitted_claim_ids == (CLAIM_IDS[1],)
    assert recovered.row["status"] == row["status"]
    audit = json.loads(store.friend_audit_path(2, spec.name).read_text())
    assert audit["version"] == 2
    again = recover_judging_batch(store, 2, spec, CLAIM_IDS, "prompt", adapter=None)
    assert again == recovered


def test_interrupted_commit_still_refuses_a_different_prompt(monkeypatch, tmp_path):
    store, spec, _row, _verdict = _interrupted_commit(monkeypatch, tmp_path)
    with pytest.raises(UsageError, match="prompt disagrees"):
        recover_judging_batch(store, 2, spec, CLAIM_IDS, "different prompt", adapter=None)
    assert json.loads(store.friend_audit_path(2, spec.name).read_text())["version"] == 1


def test_interrupted_commit_refuses_a_parsed_batch_for_another_row(monkeypatch, tmp_path):
    store, spec, _row, _verdict = _interrupted_commit(monkeypatch, tmp_path)
    parsed_path = store.friend_paths(2, spec.name)[1]
    parsed = json.loads(parsed_path.read_text())
    parsed["row"]["status"] = "ok (forged)"
    parsed_path.write_text(json.dumps(parsed, sort_keys=True))
    with pytest.raises(UsageError, match="parsed batch"):
        recover_judging_batch(store, 2, spec, CLAIM_IDS, "prompt", adapter=None)
    assert json.loads(store.friend_audit_path(2, spec.name).read_text())["version"] == 1


def test_interrupted_commit_refuses_a_forged_verdict_identity(monkeypatch, tmp_path):
    store, spec, _row, _verdict = _interrupted_commit(monkeypatch, tmp_path)
    parsed_path = store.friend_paths(2, spec.name)[1]
    parsed = json.loads(parsed_path.read_text())
    parsed["judging"]["verdicts"][0]["judge"] = "other/judge"
    parsed_path.write_text(json.dumps(parsed, sort_keys=True))
    with pytest.raises(UsageError, match="wrong identity"):
        recover_judging_batch(store, 2, spec, CLAIM_IDS, "prompt", adapter=None)
    assert json.loads(store.friend_audit_path(2, spec.name).read_text())["version"] == 1


def test_interrupted_commit_refuses_a_modified_raw_capture(monkeypatch, tmp_path):
    store, spec, _row, _verdict = _interrupted_commit(monkeypatch, tmp_path)
    store.friend_paths(2, spec.name)[0].write_text("tampered raw")
    with pytest.raises(UsageError, match="raw capture was modified"):
        recover_judging_batch(store, 2, spec, CLAIM_IDS, "prompt", adapter=None)
    assert json.loads(store.friend_audit_path(2, spec.name).read_text())["version"] == 1


def _failed_judge_with_planted_batch(tmp_path):
    """A judge that failed (no persist_judging_batch call) and a parsed batch
    planted beside its version-1 audit: not a state any real run reaches."""
    spec = FriendSpec("first-ops-0", "fake", "first", None, None, "doc", 30)
    store = RunStore(tmp_path, "run-failed-judge-planted-batch")
    store.write_sensitive(store.friend_prompt_path(2, spec.name), "prompt")
    result = SpawnResult(
        argv=["fake"],
        exit_code=1,
        stdout="raw",
        stderr="boom",
        duration_s=0.1,
        timed_out=False,
        result=NormalizeResult(None, [], False),
        failure_reason="failed: exit 1",
        orphans_suspected=False,
    )
    row = persist_result(
        store, 2, spec, Capability(False, True, "none"), result, "fake", ExternalToolPolicy.DENY
    )
    assert str(row["status"]).startswith("failed: ")
    verdict = Verdict(
        CLAIM_IDS[0], "fake/first", 2, "upheld", "high", "confirmed", "stands", None, None
    )
    from afriend.ledger import record_to_dict

    judging = {
        "complete": True,
        "judge": "fake/first",
        "shown_claim_ids": CLAIM_IDS,
        "omitted_claim_ids": [CLAIM_IDS[1]],
        "verdicts": [record_to_dict(verdict)],
    }
    store.write_sensitive_atomic(
        store.friend_paths(2, spec.name)[1],
        json.dumps({"row": row, "judging": judging}, sort_keys=True),
    )
    return store, spec


def test_a_failed_judge_never_gains_verdicts_from_a_planted_parsed_batch(tmp_path):
    store, spec = _failed_judge_with_planted_batch(tmp_path)

    with pytest.raises(UsageError, match="failed judge"):
        recover_judging_batch(store, 2, spec, CLAIM_IDS, "prompt", adapter=None)
    assert json.loads(store.friend_audit_path(2, spec.name).read_text())["version"] == 1
