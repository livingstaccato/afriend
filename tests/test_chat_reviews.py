import hashlib
import json

from chat_support import address, chat, local
import pytest

from afriend.chat.common import ChatError


def test_freeze_and_submit(tmp_path):
    a, b = [chat(tmp_path, "join", "--room", "x", "--name", name)["session"] for name in "ab"]
    source = tmp_path / "draft.md"
    source.write_bytes(b"first")
    group = chat(tmp_path, "review", "--session", a, str(source), "--peer", "b:ops")
    source.write_bytes(b"second")
    (rid,) = group["requests"]
    chat(tmp_path, "accept", "--session", b, rid)
    view = chat(tmp_path, "status", "--session", b, rid, "--include-artifact")
    assert view["artifact"] == "first"
    submit = ("submit", "--session", b, rid, "--digest", view["digest"], "--stdin")
    chat(tmp_path, *submit, stdin='{"findings":[]}', error="invalid_payload")
    chat(tmp_path, *submit, stdin='{"no_findings":true,"findings":null}')
    report = chat(tmp_path, "result", "--session", a, group["group"])
    assert report["advisory"] and report["answered"] == report["requested"] == 1


def test_private_frozen_reviews_and_partial_coverage(tmp_path):
    call = local(tmp_path)
    a, b, c = [call("join", room="x", name=n, harness=n)["session"] for n in "abc"]
    raw = "Δ\r\n" * 10000
    fields = dict(body=raw, peer=["b:ops", "c:security"], revision="rev1", key="retry")
    group = call("review", a, **fields)
    assert call("review", a, **fields) == group
    assert group["digest"] == "sha256:" + hashlib.sha256(raw.encode()).hexdigest()
    first, second = group["requests"]
    assert call("result", a, group=group["group"])["state"] == "pending"
    for sid, rid, other in [(b, first, second), (c, second, first)]:
        (msg,) = call("inbox", sid)["items"]
        assert msg["request"] == rid and msg["recipients"] == [address(tmp_path, sid)]
        assert "artifact" not in call("status", sid, request=rid)
        view = call("status", sid, request=rid, include_artifact=True)
        assert view["artifact"] == raw and view["revision"] == "rev1"
        assert view["digest"] == group["digest"] and view["lens_text"]
        with pytest.raises(ChatError):
            call("status", sid, request=other, include_artifact=True)
        with pytest.raises(ChatError):
            call("result", sid, group=group["group"])
    finding = dict(
        severity="low",
        claim="bad",
        evidence="line",
        failure_scenario="breaks",
        suggested_fix="fix",
        location=None,
    )
    payload = {"findings": [finding], "no_findings": None}
    response = dict(request=first, digest=group["digest"], body=json.dumps(payload))
    with pytest.raises(ChatError):
        call("submit", b, **response)
    call("accept", b, request=first)
    for wrong in (a, c):
        with pytest.raises(ChatError):
            call("submit", wrong, **response)
    with pytest.raises(ChatError):
        call("complete", b, request=first, body="skip claims")
    with pytest.raises(ChatError) as err:
        call("submit", b, **{**response, "digest": "stale"})
    assert err.value.code == "digest_mismatch"
    assert call("submit", b, **response)["state"] == "complete"
    with pytest.raises(ChatError):
        call("submit", b, **response)
    report = call("result", a, group=group["group"])
    assert report["state"] == "partial" and report["answered"] == 1 and report["requested"] == 2
    assert report["outstanding"] == 1 and not report["finished"]
    answered, missing = report["reviews"]
    assert (
        answered["reviewer"] == address(tmp_path, b)
        and answered["answer"] == payload
        and answered["lens"] == "ops"
    )
    assert missing["state"] == "pending" and missing["answer"] is None
    call("accept", c, request=second)
    call("fail", c, request=second, body="no checkout")
    final = call("result", a, group=group["group"])
    assert final["finished"] and not final["outstanding"]
    failed = final["reviews"][1]
    assert failed["state"] == "failed" and failed["detail"] == "no checkout"


def test_invalid_then_late_answer(tmp_path):
    call = local(tmp_path)
    a, b = [call("join", room="x", name=n)["session"] for n in "ab"]
    for peers in (["b:ops", "b:../invalid"], ["b:ops", f"{b}:ops"]):
        with pytest.raises(ChatError):
            call("review", a, body="Check", peer=peers)
    assert not call("inbox", b)["items"]
    group = call("review", a, body="Check", peer=["b:ops"], deadline=1)
    (rid,) = group["requests"]
    call("accept", b, request=rid)
    for body in [
        "{",
        "[]",
        '{"findings":[]}',
        '{"no_findings":true}',
        '{"no_findings":true,"findings":[]}',
        '{"no_findings":true,"no_findings":true}',
        '{"no_findings":true,"findings":NaN}',
        '{"no_findings":true,"extra":42}',
        '{"findings":[{"claim":"bad"}]}',
        "[" * 2000 + "]" * 2000,
    ]:
        with pytest.raises(ChatError) as err:
            call("submit", b, request=rid, digest=group["digest"], body=body)
        assert err.value.code == "invalid_payload"
    valid = {"no_findings": True, "findings": None}
    now = group["deadline"]
    late = call("submit", b, request=rid, digest=group["digest"], body=json.dumps(valid), now=now)
    assert late["state"] == "expired"
    report = call("result", a, group=group["group"], now=now)
    assert report["state"] == "partial" and report["answered"] == 0
    (answer,) = report["reviews"]
    assert answer["answer"] is None and answer["late_answer"] == valid
