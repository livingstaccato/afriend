"""What a conversation that never joined hears about the room beside it, and how often."""

import json
import os
from pathlib import Path
import subprocess
import sys
import time

from chat_support import local
import pytest

from afriend import childenv
from afriend.chat.common import ChatError

HOUR = 3600


@pytest.fixture
def repo(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    return tmp_path


@pytest.fixture
def lark(repo):
    call = local(repo, "theirs", "claude")
    call("join", name="lark", task="fix resume")
    return call


def _prompt(call, now=1000, event="prompt"):
    return call("notice", event=event, now=now)["line"]


def test_an_empty_room_says_nothing(repo):
    assert _prompt(local(repo, "new", "codex")) == ""


def test_who_is_here_is_told_once_without_joining(repo, lark):
    lark("claim", work="port the parser")
    new = local(repo, "new", "codex")
    assert _prompt(new, event="step") == _prompt(new, event="stop") == ""
    assert _prompt(new) == (
        "afriend: in this repo's chat: 🎶 lark · claude · fix resume (has “port the parser”)"
    )
    assert _prompt(new) == ""
    assert lark("peers")["peers"] == []


def test_an_idle_peer_is_not_announced(repo, lark):
    assert _prompt(local(repo, "new", "codex"), now=1000 + 2 * HOUR) == ""


def test_waiting_mail_is_told_once_and_reaches_whoever_opens_it(repo, lark):
    new, other = local(repo, "new", "codex"), local(repo, "other", "pi")
    _prompt(new)
    lark("send", to=["@codex"], body="secret text?")
    line = _prompt(new)
    assert line.startswith("afriend: 1 waiting for any codex session from 🎶 lark · claude")
    assert "secret" not in line and "afriend chat inbox" in line
    assert _prompt(new) == "" and "waiting" not in _prompt(other)
    assert ". In this repo's chat: 🎶 lark" in _prompt(local(repo, "third", "codex"))
    lark("send", to=["@codex"], body="and this?")
    assert _prompt(new).startswith("afriend: 1 waiting")
    assert [item["body"] for item in new("inbox")["items"]] == ["secret text?", "and this?"]


def test_mail_for_a_role_or_already_delivered_is_not_offered(repo, lark):
    lark("send", to=["@role:tester"], body="x")
    lark("send", to=["@codex"], body="y")
    local(repo, "first", "codex")("inbox")
    assert "waiting" not in _prompt(local(repo, "second", "codex"))


def test_one_that_left_is_left_alone(repo, lark):
    me = local(repo, "mine", "codex")
    me("join")
    me("leave")
    lark("send", to=["@codex"], body="x")
    assert _prompt(me) == ""


def test_candidates_say_what_each_is_doing_and_when_it_was_last_active(repo, lark):
    one, two = local(repo, "one", "codex"), local(repo, "two", "codex")
    one("join", name="wren", now=1000 - 5 * 60)
    two("join", name="otter", task="write docs")
    one("claim", work="port the parser", now=1000 - 5 * 60)
    with pytest.raises(ChatError) as refused:
        lark("send", to=["@codex"], body="x")
    otter, wren = refused.value.details["candidates"]
    assert otter["task"] == "write docs" and "claims" not in otter
    assert wren["claims"] == ["port the parser"] and wren["seen"] == 700
    text = str(refused.value)
    assert "has “port the parser” · active 5 min ago" in text
    assert "otter · codex · write docs · " in text and "active now" in text


def _hook(root, host, start, env=None, **payload):
    done = subprocess.run(
        [sys.executable, "-m", "afriend", "chat", "notice", "--hook", host],
        input=json.dumps(payload),
        capture_output=True,
        encoding="utf-8",
        timeout=20,
        cwd=start,
        check=True,
        env=dict(
            os.environ,
            PYTHONUTF8="1",
            XDG_STATE_HOME=str(root / "state"),
            PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"),
            **(env or {}),
        ),
    )
    return json.loads(done.stdout) if done.stdout else None


def test_the_hook_looks_in_the_conversations_folder_and_never_in_a_reviewer(repo, tmp_path_factory):
    now = int(time.time())
    local(repo, "theirs", "claude")("send", to=["@codex"], body="x", now=now)
    elsewhere = tmp_path_factory.mktemp("elsewhere")
    payload = dict(session_id="new", hook_event_name="UserPromptSubmit")
    assert _hook(repo, "codex", elsewhere, **payload) is None
    reviewer = {childenv.FRIEND_MARK: "1"}
    assert _hook(repo, "codex", repo, env=reviewer, **payload) is None
    found = _hook(repo, "codex", elsewhere, cwd=str(repo), **payload)
    assert "1 waiting for any codex" in found["hookSpecificOutput"]["additionalContext"]


def test_an_antigravity_subagent_is_not_greeted(repo):
    now = int(time.time())
    local(repo, "theirs", "claude")("send", to=["@agy"], body="x", now=now)
    payload = dict(hookEventName="PreInvocation", invocationNum=0, conversationId="a")
    assert _hook(repo, "agy", repo, **payload, rootConversationId="root") is None
    assert _hook(repo, "agy", repo, **payload, rootConversationId="a")
