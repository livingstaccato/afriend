from chat_support import chat


def test_replay_and_ack(tmp_path):
    a, b = [chat(tmp_path, "join", "--room", "x", "--name", n)["session"] for n in ("a", "b")]
    send = ("send", "--session", a, "--to", "b", "--key", "retry", "question")
    first = chat(tmp_path, *send)
    assert chat(tmp_path, *send)["message"] == first["message"]
    chat(tmp_path, *send[:-1], "changed", error="key_conflict")
    inbox = ("inbox", "--session", b)
    for _ in range(2):
        assert [x["message"] for x in chat(tmp_path, *inbox)["items"]] == [first["message"]]
    chat(tmp_path, "ack", "--session", b, first["message"])
    assert chat(tmp_path, *inbox)["items"] == []


def test_membership_is_frozen_and_retries_do_not_retarget(tmp_path):
    from chat_support import local
    import pytest

    from afriend.chat.common import ChatError

    call = local(tmp_path)
    a, b, c = [call("join", name=n, room="r")["session"] for n in "abc"]
    first = call("send", a, to=["b"], body="private", key="once")
    with pytest.raises(ChatError):
        call("thread", c, thread=first["thread"])
    with pytest.raises(ChatError):
        call("reply", c, message=first["message"], body="intruder")
    post = call("send", a, broadcast=True, body="room")
    call("leave", b)
    new_b = call("join", name="b", room="r")["session"]
    again = call("send", a, to=["b"], body="private", key="once")
    # The receipt is the original. How the recipient's inbox stands is current.
    assert again.pop("recipient_status")[0]["unread"] == 2
    assert first.pop("recipient_status")[0]["unread"] == 1
    assert again == first
    call("reply", c, message=post["message"], body="answer")
    assert call("inbox", new_b)["items"] == []
    with pytest.raises(ChatError):
        call("reply", a, message=first["message"], body="followup")


def test_page_cursor_and_failed_fanout(tmp_path):
    from chat_support import local
    import pytest

    from afriend.chat.common import MAX_BODY, PAGE, ChatError

    call = local(tmp_path)
    a, b, c = [call("join", name=n, room="x")["session"] for n in "abc"]
    with pytest.raises(ChatError):
        call("send", a, to=["b", "p_" + "0" * 32], body="no")
    with pytest.raises(ChatError):
        call("send", a, to=["b"], body="λ" * MAX_BODY)
    for i in range(PAGE + 1):
        call("send", a, to=["b"], body=str(i))
    page = call("inbox", b)
    assert len(page["items"]) == PAGE
    cursor = page["next_cursor"]
    with pytest.raises(ChatError):
        call("inbox", c, cursor=cursor)
    call("ack", b, message=cursor)
    last = call("inbox", b, cursor=cursor)
    assert last["next_cursor"] is None
    assert [row["body"] for row in last["items"]] == [str(PAGE)]
