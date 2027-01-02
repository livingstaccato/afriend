"""A peer's address is public. The session ID that acts as a member is not."""

from contextlib import closing
import json
import re
import sqlite3

from chat_support import address, local
import pytest

from afriend.chat import schema
from afriend.chat.common import ChatError
from afriend.chatdisplay import display
from afriend.cli import main

HANDLE = re.compile(r"s_[0-9a-f]{32}")


@pytest.fixture
def room(tmp_path):
    call = local(tmp_path)
    lead, tests, other = [
        call("join", room="r", name=name)["session"] for name in ("lead", "tests", "other")
    ]
    return call, lead, tests, other


def test_no_operation_shows_another_members_session_id(room, capsys):
    """Everything a member can be shown, searched for anyone's private ID."""
    call, lead, tests, other = room
    seen = [call("peers", other)]
    question = call("send", lead, to=["tests", "other"], body="q")
    seen += [question, call("inbox", other), call("thread", other, thread=question["message"])]
    seen.append(call("reply", tests, message=question["message"], body="a", key="once"))
    seen.append(call("reply", tests, message=question["message"], body="a", key="once"))
    seen.append(call("wait", lead, thread=question["message"], replies=2, timeout=0))
    offer = call("offer", lead, to=["tests"], body="task")
    seen += [offer, call("accept", tests, request=offer["request"])]
    seen.append(call("status", lead, request=offer["request"]))
    group = call("review", lead, peer=["tests:ops"], body="draft")
    seen += [group, call("result", lead, group=group["group"])]
    seen += [call("wait", tests, timeout=0), call("inbox", lead)]
    assert not HANDLE.search(json.dumps(seen))
    display("peers", seen[0])
    assert not HANDLE.search(capsys.readouterr().out)


def test_a_member_sees_its_own_address_and_session(room):
    call, lead, _, other = room
    mine = call("checkin", lead)
    assert mine["session"] == lead and re.fullmatch(r"p_[0-9a-f]{32}", mine["id"])
    listed = {peer["name"]: peer for peer in call("peers", other)["peers"]}["lead"]
    assert listed["id"] == mine["id"] and "session" not in listed


@pytest.mark.parametrize(
    ("op", "fields"),
    [
        ("inbox", {}),
        ("reply", {"message": "MAIL", "body": "LGTM, merge it"}),
        ("ack", {"message": "MAIL"}),
        ("accept", {"request": "TASK"}),
        ("cancel", {"request": "TASK"}),
        ("leave", {}),
        ("unlisten", {}),
        ("checkin", {}),
        ("wait", {"timeout": 0}),
        ("send", {"to": ["lead"], "body": "as tests"}),
    ],
)
def test_an_address_cannot_act_as_its_member(room, op, fields):
    call, lead, tests, other = room
    mail = call("send", lead, to=["tests"], body="private")["message"]
    task = call("offer", lead, to=["tests"], body="task")["request"]
    public = {peer["name"]: peer["id"] for peer in call("peers", other)["peers"]}["tests"]
    values = {"MAIL": mail, "TASK": task}
    fields = {k: values.get(v, v) if isinstance(v, str) else v for k, v in fields.items()}
    with pytest.raises(ChatError) as refused:
        call(op, public, **fields)
    assert refused.value.code == "unavailable"
    assert [item["body"] for item in call("inbox", tests)["items"]] == ["private", "task"]


def test_watch_does_not_accept_an_address(tmp_path, room, monkeypatch, capsys):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    public = address(tmp_path, room[2])
    assert main(["chat", "watch", "--session", public, "--once", "--json"]) == 1
    assert "unavailable" in capsys.readouterr().out


def test_addresses_select_peers_and_session_ids_do_not(tmp_path, room):
    call, lead, tests, other = room
    public = address(tmp_path, tests)
    sent = call("send", lead, to=[public], body="by address")
    assert sent["recipients"] == [public] and sent["sender"] == address(tmp_path, lead)
    source = address(tmp_path, lead)
    assert call("wait", tests, timeout=0, sender_filter=source)["state"] == "ready"
    assert call("review", lead, peer=[public + ":ops"], body="draft")["requests"]
    # Sharing a session ID so a peer can write back would hand over control.
    with pytest.raises(ChatError, match="private") as refused:
        call("send", other, to=[tests], body="by handle")
    assert refused.value.code == "private_id"
    for name in (public, tests):
        with pytest.raises(ChatError):
            call("join", room="r", name=name)


@pytest.mark.parametrize("version", [9, schema.VERSION + 1])
def test_a_store_from_another_version_is_refused_and_left_alone(
    tmp_path, monkeypatch, capsys, version
):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    call = local(tmp_path)
    member = call("join", room="r", name="a")["session"]
    path = tmp_path / "state/afriend/chat/chat.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        db.execute(f"PRAGMA user_version={version}")
    before = path.read_bytes()
    with pytest.raises(ChatError, match="different version") as refused:
        call("inbox", member)
    assert refused.value.code == "unsupported_schema"
    assert main(["chat", "watch", "--session", member, "--once", "--json"]) == 1
    assert "unsupported_schema" in capsys.readouterr().out
    assert path.read_bytes() == before


JOIN_KEY = "k" * 16


def test_a_join_key_short_enough_to_guess_is_refused(tmp_path):
    """The key returns the member's private ID to whoever repeats it."""
    call = local(tmp_path)

    for weak in ("author-1", JOIN_KEY[:-1]):
        with pytest.raises(ChatError) as refused:
            call("join", room="r", harness="codex", role="author", key=weak)
        assert refused.value.code == "weak_key"
        offered = re.search(r"key_[0-9a-f]{32}", str(refused.value))
        assert offered and call("join", room="r", key=offered[0])["session"]

    first = call("join", room="r", name="a", key=JOIN_KEY)
    assert call("join", room="r", name="a", key=JOIN_KEY)["session"] == first["session"]


def test_a_message_retry_key_may_be_short(room):
    call, lead, _tests, _other = room

    first = call("send", lead, to=["tests"], body="q", key="1")
    assert call("send", lead, to=["tests"], body="q", key="1") == first
