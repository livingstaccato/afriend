from chat_support import address, chat
import pytest


@pytest.mark.parametrize(
    "lead,b,c",
    [
        ("codex", "claude", "omp"),
        ("claude", "omp", "codex"),
        ("omp", "codex", "claude"),
    ],
)
def test_three_way_exchange(tmp_path, lead, b, c):
    ids = {
        n: chat(tmp_path, "join", "--room", "x", "--name", n, "--harness", n)["session"]
        for n in (lead, b, c, "observer")
    }
    text = "Current draft\n\n```py\nprint('λ')\n```\n"
    q = chat(tmp_path, "send", "--session", ids[lead], "--to", b, "--to", c, "--stdin", stdin=text)
    for name in (b, c):
        (msg,) = chat(tmp_path, "wait", "--session", ids[name], "--timeout", "0")["items"]
        assert msg["body"] == text
        chat(
            tmp_path,
            "reply",
            "--session",
            ids[name],
            msg["message"],
            "--stdin",
            stdin=f"{name} feedback",
        )
    result = chat(
        tmp_path,
        "wait",
        "--session",
        ids[lead],
        "--thread",
        q["thread"],
        "--replies",
        "2",
        "--timeout",
        "0",
    )
    assert result["state"] == "ready"
    assert {m["body"] for m in result["items"]} == {f"{b} feedback", f"{c} feedback"}
    assert not chat(tmp_path, "inbox", "--session", ids["observer"])["items"]


def test_simultaneous_wait_and_retries(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    import time

    from chat_support import local

    call = local(tmp_path)
    with ThreadPoolExecutor(max_workers=4) as pool:
        joins = [
            pool.submit(chat, tmp_path, "join", "--room", "x", "--name", name) for name in "ab"
        ]
        a, b = [f.result()["session"] for f in joins]
        waiting = pool.submit(chat, tmp_path, "wait", "--session", b, "--timeout", "6")
        end = time.monotonic() + 5
        while call("peers", a, now=int(time.time()))["peers"][0]["availability"] != "listening":
            assert time.monotonic() < end
            time.sleep(0.05)
        args = ("send", "--session", a, "--key", "repeat", "--to", "b", "hello")
        first, second = [f.result() for f in [pool.submit(chat, tmp_path, *args) for _ in range(2)]]
        # The waiting recipient may read the message between the two calls, so
        # only the receipt itself is the same.
        for receipt in (first, second):
            del receipt["recipient_status"]
        assert first == second
        assert [x["message"] for x in waiting.result()["items"]] == [first["message"]]
    assert len(call("inbox", b, now=int(time.time()))["items"]) == 1
    # A wait that found the store busy on exit leaves its presence to expire,
    # which takes at most two seconds.
    end = time.monotonic() + 3
    while call("peers", a, now=int(time.time()))["peers"][0]["availability"] != "manual":
        assert time.monotonic() < end
        time.sleep(0.05)


def test_repeated_replies_are_one_responder(tmp_path):
    from chat_support import local

    call = local(tmp_path)
    a, b, c = [call("join", room="x", name=n)["session"] for n in "abc"]
    msg = call("send", a, to=["b", "c"], body="question")
    reply = call("reply", b, message=msg["message"], body="first")
    call("reply", c, message=reply["message"], body="aside")
    call("reply", b, message=msg["message"], body="second")
    partial = call("wait", a, thread=msg["thread"], replies=2, timeout=0)
    assert partial["pending"] == ["c"]
    assert partial["pending_ids"] == [address(tmp_path, c)]
    assert partial["state"] == "timeout"
    assert [item["body"] for item in partial["items"]] == ["first"]


def test_thread_wait_uses_latest_question_even_with_delayed_old_answers(tmp_path):
    from chat_support import local

    call = local(tmp_path)
    a, b, c = [call("join", room="x", name=n)["session"] for n in "abc"]
    first = call("send", a, to=["b", "c"], body="first")["thread"]
    for peer in (b, c):
        answer = call("reply", peer, message=first, body="old")
        call("ack", a, message=answer["message"])
    second = call("reply", a, message=first, body="second")["message"]
    call("reply", b, message=first, body="late")
    pending = call("wait", a, thread=first, timeout=0, replies=2)
    assert pending["state"] == "timeout" and not pending["items"]
    for peer in (b, c):
        call("reply", peer, message=second, body="new")
    result = call("wait", a, thread=first, timeout=0, replies=2)
    assert result["state"] == "ready" and [r["body"] for r in result["items"]] == ["new", "new"]


def test_wait_retries_busy_store_and_preserves_answer_when_cleanup_fails(monkeypatch):
    from types import SimpleNamespace

    from afriend.chat import wait
    from afriend.chat.common import ChatError

    clock = [0.0]

    def advance(delay):
        clock[0] += delay

    monkeypatch.setattr(wait, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=advance))

    attempts = []

    def poll(elapsed, close):
        attempts.append(close)
        if close or clock[0] == 0:
            raise ChatError("busy", "busy", retryable=True)
        return {"state": "ready"}

    assert wait.wait_for(poll, 1) == {"state": "ready"}
    # A busy cleanup is retried for a bounded second, then abandoned: the
    # lease expires by itself and the collected answer is kept.
    assert attempts[:2] == [False, False] and all(attempts[2:]) and len(attempts) > 3
    assert 1.25 <= clock[0] < 1.4

    clock[0] = 0.0
    attempts.clear()
    busy_once = [True]

    def recovering(elapsed, close):
        attempts.append(close)
        if close and busy_once:
            busy_once.clear()
            raise ChatError("busy", "busy", retryable=True)
        return {} if close else {"state": "ready"}

    assert wait.wait_for(recovering, 1) == {"state": "ready"}
    assert attempts == [False, True, True]
    clock[0] = 0.25

    def late(elapsed, close):
        if clock[0] == 0.25:
            return {"state": "waiting", "items": ["partial"]}
        advance(1)
        return {"state": "ready", "items": ["late"]}

    assert wait.wait_for(late, 1) == {"state": "timeout", "items": ["partial"]}


def test_followup_skips_old_replies_and_other_senders(tmp_path):
    import time

    from chat_support import local

    invoke = local(tmp_path)
    now = int(time.time())

    def call(*args, **kwargs):
        return invoke(*args, now=now, **kwargs)

    a, b, c = [call("join", room="x", name=n)["session"] for n in "abc"]
    question = call("send", a, to=["b", "c"], body="draft")["message"]
    call("ack", b, message=question)
    call("reply", c, message=question, body="opinion")
    call("send", c, to=["b"], body="unrelated")
    call("offer", a, to=["b"], body="unrelated task")
    assert (
        call("wait", b, timeout=0, sender_filter=address(tmp_path, a), kind="message")["state"]
        == "timeout"
    )
    follow = call("send", a, to=["b"], body="revised draft", key="revision")
    next_msg = chat(
        tmp_path, "wait", "--session", b, "--from", "a", "--kind", "message", "--timeout", "0"
    )
    assert next_msg["items"][0]["message"] == follow["message"]
    assert next_msg["items"][0]["key"] == "revision"
    assert len(call("inbox", b)["items"]) == 4


def test_collecting_replies_does_not_advertise_inbox_listener(tmp_path, monkeypatch):
    from chat_support import local

    from afriend.chat import wait

    call = local(tmp_path)
    a, b = [call("join", room="x", name=n)["session"] for n in "ab"]
    question = call("send", a, to=["b"], body="question")

    def snapshot(read, seconds):
        read(0, False)
        return call("peers", b)["peers"][0]

    monkeypatch.setattr(wait, "wait_for", snapshot)
    assert call("wait", a, thread=question["thread"])["availability"] == "manual"
    assert call("wait", a)["availability"] == "listening"
    assert call("peers", b, now=1002)["peers"][0]["availability"] == "manual"


def test_a_thread_wait_reads_one_reply_per_responder_however_many_arrive(tmp_path, monkeypatch):
    from chat_support import local

    from afriend.chat import wait

    call = local(tmp_path)
    asker, chatty, silent = [call("join", room="x", name=n)["session"] for n in "abc"]
    question = call("send", asker, to=["b", "c"], body="draft")["message"]
    replies = [
        call("reply", chatty, message=question, body=f"note {n}", key=f"k{n}")["message"]
        for n in range(40)
    ]

    parsed = []
    loads = wait.json.loads
    monkeypatch.setattr(wait.json, "loads", lambda text: parsed.append(1) or loads(text))
    result = call("wait", asker, thread=question, replies=2, timeout=0)

    assert result["state"] == "timeout"
    assert [item["message"] for item in result["items"]] == replies[:1]
    assert result["pending_ids"] == [address(tmp_path, silent)]
    # The question and one reply per responder, not the whole history.
    assert len(parsed) <= 4
