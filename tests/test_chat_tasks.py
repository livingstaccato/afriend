from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context

from chat_support import chat, local
import pytest

from afriend.chat.common import ChatError


def test_owner_only(tmp_path):
    a, b, c = [chat(tmp_path, "join", "--room", "x", "--name", name)["session"] for name in "abc"]
    task = chat(tmp_path, "offer", "--session", a, "--to", "b", "Check resume")
    rid = task["request"]
    chat(tmp_path, "accept", "--session", c, rid, error="unavailable")
    assert chat(tmp_path, "accept", "--session", b, rid)["state"] == "active"
    assert chat(tmp_path, "cancel", "--session", a, rid)["state"] == "stop_requested"
    assert chat(tmp_path, "cancel", "--session", b, rid)["state"] == "cancelled"


def test_retry_returns_current_request_without_repeating_action(tmp_path):
    call = local(tmp_path)
    a, b = [call("join", room="x", name=n)["session"] for n in "ab"]
    rid = call("offer", a, to=["b"], body="task", deadline=2)["request"]
    action = dict(request=rid, key="accept_once")
    assert call("accept", b, **action)["state"] == "active"
    stop = call("cancel", a, request=rid)
    assert call("accept", b, **action) == {**stop, "key": "accept_once"}
    assert call("accept", b, now=1002, **action)["state"] == "expired"
    assert [item["kind"] for item in call("inbox", a)["items"]] == ["accept"]


def test_task_accepts_literal_text_on_stdin(tmp_path):
    a, b = [chat(tmp_path, "join", "--room", "x", "--name", n)["session"] for n in "ab"]
    task = chat(tmp_path, "offer", "--session", a, "--to", "b", "--stdin", stdin="task")
    rid = task["request"]
    chat(tmp_path, "accept", "--session", b, rid)
    text = "literal $USER\nsecond line"
    for op in ("progress", "complete"):
        assert chat(tmp_path, op, "--session", b, rid, "--stdin", stdin=text)["detail"] == text


def _race_action(tmp_path, op, session, rid):
    try:
        return local(tmp_path)(op, session, request=rid)["state"]
    except ChatError as exc:
        return exc.code


def test_accept_races_cancellation(tmp_path):
    call = local(tmp_path)
    a, b = [call("join", room="x", name=n)["session"] for n in "ab"]
    rid = call("offer", a, to=["b"], body="Do this")["request"]
    with ProcessPoolExecutor(max_workers=2, mp_context=get_context("spawn")) as pool:
        accept = pool.submit(_race_action, tmp_path, "accept", b, rid)
        cancel = pool.submit(_race_action, tmp_path, "cancel", a, rid)
        outcomes = (accept.result(timeout=30), cancel.result(timeout=30))
    status = call("status", a, request=rid)
    assert outcomes in {("conflict", "cancelled"), ("active", "stop_requested")}
    assert status["state"] == outcomes[1]
    assert status["version"] == (2 if outcomes[0] == "conflict" else 3)


def test_late_evidence_does_not_reopen_task(tmp_path):
    call = local(tmp_path)
    a, b = [call("join", room="x", name=n)["session"] for n in "ab"]
    task = call("offer", a, to=["b"], body="Check", deadline=2)
    rid = task["request"]
    waiting = call("wait", a, request=rid, timeout=0)
    assert waiting["wait_state"] == "timeout" and waiting["state"] == "pending"
    accepted = call("accept", b, request=rid, key="accept_once")
    assert accepted == call("accept", b, request=rid, key="accept_once")
    assert call("progress", b, request=rid, body="started")["state"] == "active"
    now = task["deadline"]
    assert call("status", a, request=rid, now=now)["state"] == "expired"
    retry = call("offer", a, to=["b"], body="Again", predecessor=rid, now=now)
    assert retry["warning"] and retry["predecessor"] == rid
    outcome = call("complete", b, request=rid, body="all passed", now=now)
    assert outcome["state"] == "expired" and outcome["late"] == "complete"
    assert call("status", a, request=rid, now=now)["detail"] == "all passed"
    with pytest.raises(ChatError):
        call("fail", b, request=rid, body="changed result", now=now)


def test_reassign_after_stop_and_report_actual_outcome(tmp_path):
    call = local(tmp_path)
    a, b, c = [call("join", room="x", name=n)["session"] for n in "abc"]
    rid = call("offer", a, to=["b"], body="Check")["request"]
    with pytest.raises(ChatError):
        call("complete", b, request=rid, body="didn't accept")
    call("accept", b, request=rid)
    call("cancel", a, request=rid)
    retry = call("offer", a, to=["c"], body="Check", predecessor=rid)
    assert retry["warning"] and retry["request"] != rid
    assert call("complete", b, request=rid, body="tested")["state"] == "complete"
    assert call("decline", c, request=retry["request"])["state"] == "declined"
    with pytest.raises(ChatError):
        call("fail", b, request=rid, body="retry")


def test_capacity_is_shared_between_tasks_and_reviews(tmp_path):
    call = local(tmp_path)
    a, b = [call("join", room="x", name=n)["session"] for n in "ab"]
    for _ in range(32):
        rid = call("offer", a, to=["b"], body="Check")["request"]
    with pytest.raises(ChatError) as err:
        call("review", a, peer=["b:ops"], body="Check")
    assert err.value.code == "request_limit"
    call("decline", b, request=rid)
    call("review", a, peer=["b:ops"], body="Check")


def test_deadline_is_checked_after_the_write_lock(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace

    from afriend.chat import service

    call = local(tmp_path)
    a, b = [call("join", room="x", name=n)["session"] for n in "ab"]
    rid = call("offer", a, to=["b"], body="Check", deadline=2)["request"]
    transaction = service.transaction
    clock = SimpleNamespace(time=lambda: 1001)
    monkeypatch.setattr(service, "time", clock)

    @contextmanager
    def delayed(home):
        with transaction(home) as db:
            clock.time = lambda: 1003
            yield db

    monkeypatch.setattr(service, "transaction", delayed)
    with pytest.raises(ChatError, match="unavailable"):
        call("accept", b, now=None, request=rid)
    status = call("status", a, now=None, request=rid)
    assert status["state"] == "expired" and status["accepted"] is None
