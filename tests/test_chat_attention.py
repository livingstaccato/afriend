"""What a host's hooks say, when they stay silent, and how often they may speak."""

import json
import os
from pathlib import Path
import subprocess
import sys
import time

from chat_support import local
import pytest

from afriend.chat.common import ChatError

MINUTE = 60


@pytest.fixture
def pair(tmp_path):
    me = local(tmp_path, "mine", "claude")
    peer = local(tmp_path, "theirs", "codex")
    me("join", room="r", name="asker")
    peer("join", room="r", name="lark")
    for call in (me, peer):
        call("notice")
    return me, peer


def _at(call, event, now=1000):
    return call("notice", event=event, now=now)["line"]


def test_new_mail_is_announced_once_between_steps(pair):
    me, peer = pair
    assert _at(me, "step") == ""
    peer("send", to=["@claude"], body="one")
    peer("send", to=["@claude"], body="two")
    assert _at(me, "step") == "afriend: 2 unread from 🎶 lark · codex"
    assert _at(me, "step") == _at(me, "prompt") == ""


def test_an_arrival_waits_for_the_users_next_prompt(pair, tmp_path):
    me, _ = pair
    local(tmp_path, "third", "agy")("join", room="r", name="wren")
    assert _at(me, "step") == _at(me, "stop") == ""
    assert _at(me, "prompt") == "afriend: 🪶 wren · agy joined"


def test_unread_mail_holds_a_turn_open_once(pair):
    me, peer = pair
    peer("send", to=["@claude"], body="can you look?")
    assert _at(me, "step")
    held = _at(me, "stop")
    assert held.startswith("afriend: 1 unread from 🎶 lark · codex") and "inbox" in held
    assert _at(me, "stop") == ""
    peer("send", to=["@claude"], body="and this?")
    assert _at(me, "stop").startswith("afriend: 1 unread from 🎶 lark · codex")


@pytest.mark.parametrize("how", ["inbox", "ack", "wait"])
def test_mail_already_read_is_never_announced_or_held(pair, how):
    me, peer = pair
    sent = peer("send", to=["@claude"], body="seen?")
    if how == "ack":
        me("ack", message=sent["message"])
    elif how == "wait":
        me("wait", timeout=0)
    else:
        me("inbox")
    assert _at(me, "step") == _at(me, "stop") == _at(me, "prompt") == ""


def test_quiet_mail_never_holds_or_interrupts_a_turn(pair):
    me, peer = pair
    peer("send", to=["@claude"], body="halfway", fyi=True)
    assert _at(me, "step") == _at(me, "stop") == ""
    assert _at(me, "prompt") == "afriend: 1 unread from 🎶 lark · codex"
    peer("send", broadcast=True, body="to all")
    assert _at(me, "stop") == ""
    assert _at(me, "step") == "afriend: 1 unread from 🎶 lark · codex"


def test_task_progress_is_quiet(pair):
    me, peer = pair
    request = me("offer", to=["@codex"], body="do it")["request"]
    peer("accept", request=request)
    me("inbox")
    peer("progress", request=request, body="half")
    assert _at(me, "step") == _at(me, "stop") == ""


def test_a_sender_learns_once_that_a_message_went_unanswered(pair):
    me, _ = pair
    me("send", to=["@codex"], body="ready?")
    assert _at(me, "step", 1000 + 4 * MINUTE) == ""
    assert _at(me, "stop", 1000 + 6 * MINUTE) == ""
    line = _at(me, "step", 1000 + 6 * MINUTE)
    assert line == "afriend: no answer from 🎶 lark · codex after 6 min (not read yet)"
    assert _at(me, "step", 1000 + 60 * MINUTE) == ""


def test_a_read_question_says_so_and_a_read_statement_says_nothing(pair):
    me, peer = pair
    me("send", to=["@codex"], body="ready?")
    me("send", to=["@codex"], body="merged it")
    peer("inbox")
    line = _at(me, "step", 1000 + 6 * MINUTE)
    assert line == "afriend: no answer from 🎶 lark · codex after 6 min (read, no reply)"


@pytest.mark.parametrize("how", ["reply", "ack", "fyi", "broadcast"])
def test_no_alert_when_nothing_is_owed(pair, how):
    me, peer = pair
    audience = {"broadcast": True} if how == "broadcast" else {"to": ["@codex"]}
    sent = me("send", body="ready?", **audience, **({"fyi": True} if how == "fyi" else {}))
    if how == "reply":
        peer("reply", message=sent["message"], body="yes", fyi=True)
    elif how == "ack":
        peer("ack", message=sent["message"])
    assert _at(me, "step", 1000 + 6 * MINUTE) == ""


def test_updates_are_off_until_asked_for(pair):
    me, _ = pair
    assert me("updates")["every"] is None
    assert _at(me, "step", 1000 + 600 * MINUTE) == ""
    assert me("updates", every=10)["every"] == 10
    assert _at(me, "step", 1000 + 9 * MINUTE) == ""
    assert "10 min update is due" in _at(me, "step", 1000 + 10 * MINUTE)
    assert _at(me, "step", 1000 + 11 * MINUTE) == _at(me, "stop", 1000 + 60 * MINUTE) == ""
    assert "update is due" in _at(me, "step", 1000 + 20 * MINUTE)
    assert me("updates", every=0)["every"] is None
    assert _at(me, "step", 1000 + 90 * MINUTE) == ""
    with pytest.raises(ChatError, match="every"):
        me("updates", every=1441)


def test_pruning_takes_the_marks_with_it(pair):
    me, peer = pair
    peer("send", to=["@claude"], body="old?")
    me("inbox")
    me("updates", every=5)
    later = 1000 + 90 * 86400
    gone = peer("prune", older_than=0, confirm=True, now=later)
    assert gone["deleted"] == 1 and gone["deleted_members"] == 2


def test_late_bound_mail_is_announced_after_newer_mail(pair):
    me, peer = pair
    peer("send", to=["@role:tester"], body="older")
    peer("send", to=["@claude"], body="newer")
    assert "1 unread" in _at(me, "step")
    me("join", room="r", role="tester")
    assert _at(me, "step") == "afriend: 1 unread from 🎶 lark · codex"


# ---- the process a host starts ------------------------------------------------


def _hook(root, host, **payload):
    result = subprocess.run(
        [sys.executable, "-m", "afriend", "chat", "notice", "--hook", host],
        input=json.dumps(payload) if payload else "nonsense",
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=20,
        env=dict(
            os.environ,
            PYTHONUTF8="1",
            XDG_STATE_HOME=str(root / "state"),
            PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"),
        ),
    )
    assert result.returncode == 0 and result.stderr == "", result
    return json.loads(result.stdout) if result.stdout else None


def _mail(root, host, body="secret text?"):
    now = int(time.time())
    me, peer = local(root, "mine", host), local(root, "theirs", "pi")
    me("join", room="r", name="asker", now=now)
    peer("join", room="r", name="lark", now=now)
    me("notice", now=now)
    peer("send", to=[f"@{host}"], body=body, now=now)


LINE = "afriend: 1 unread from 🎶 lark · pi"


@pytest.mark.parametrize(
    "host,step",
    [("claude", "PostToolUse"), ("codex", "PostToolUse"), ("kimi", "PostToolBatch")],
)
def test_each_host_gets_its_own_shape_between_steps(tmp_path, host, step):
    _mail(tmp_path, host)
    assert _hook(tmp_path, host, session_id="mine", hook_event_name=step) == {
        "hookSpecificOutput": {"hookEventName": step, "additionalContext": LINE}
    }
    assert _hook(tmp_path, host, session_id="mine", hook_event_name=step) is None


def test_antigravity_gets_an_injected_step(tmp_path):
    _mail(tmp_path, "agy")
    payload = dict(conversationId="mine", hookEventName="PreInvocation", invocationNum=3)
    assert _hook(tmp_path, "agy", **payload) == {
        "injectSteps": [{"systemMessage": {"systemMessage": LINE}}]
    }
    assert _hook(tmp_path, "agy", **payload) is None


@pytest.mark.parametrize("host", ["claude", "codex", "kimi", "agy"])
def test_each_host_is_held_in_its_own_shape_and_never_twice(tmp_path, host):
    _mail(tmp_path, host)
    if host == "agy":
        payload = dict(
            conversationId="mine", hookEventName="Stop", terminationReason="NO_TOOL_CALL"
        )
        again = {"continuationActive": True}
    else:
        payload = dict(session_id="mine", hook_event_name="Stop")
        again = {"stop_hook_active": True}
    assert _hook(tmp_path, host, **payload, **again) is None
    if host == "agy":
        assert _hook(tmp_path, host, **{**payload, "terminationReason": "USER_CANCELED"}) is None
    found = _hook(tmp_path, host, **payload)
    reason = {
        "agy": lambda: found["decision"] == "continue" and found["reason"],
        "kimi": lambda: (
            found["hookSpecificOutput"]["permissionDecision"] == "deny"
            and found["hookSpecificOutput"]["permissionDecisionReason"]
        ),
    }.get(host, lambda: found["decision"] == "block" and found["reason"])()
    assert reason.startswith(LINE) and "secret text" not in reason
    assert _hook(tmp_path, host, **payload) is None


def test_a_subagent_never_takes_its_parents_mail(tmp_path):
    _mail(tmp_path, "kimi")
    payload = dict(session_id="mine", hook_event_name="PostToolBatch")
    assert _hook(tmp_path, "kimi", **payload, agent_id="agent-7") is None
    assert _hook(tmp_path, "kimi", **payload, agent_id="main")


def test_a_large_tool_result_does_not_hide_the_mail(tmp_path):
    _mail(tmp_path, "claude")
    payload = dict(session_id="mine", hook_event_name="PostToolUse", tool_response="x" * 2**20)
    assert _hook(tmp_path, "claude", **payload)


@pytest.mark.parametrize("host", ["claude", "codex", "kimi", "agy"])
def test_a_hook_never_fails_its_host(tmp_path, host):
    assert _hook(tmp_path, host) is None
    _mail(tmp_path, host)
    (tmp_path / "state/afriend/chat/chat.sqlite3").write_bytes(b"broken")
    for event in ("PostToolUse", "PostToolBatch", "PreInvocation", "Stop", "Other"):
        for shape in (
            dict(session_id="mine", hook_event_name=event),
            dict(conversationId="mine", hookEventName=event, terminationReason="NO_TOOL_CALL"),
        ):
            assert _hook(tmp_path, host, **shape) is None


def test_a_hook_loads_little_and_a_quiet_one_writes_nothing(tmp_path):
    _mail(tmp_path, "claude")
    payload = dict(session_id="mine", hook_event_name="PostToolUse")
    assert _hook(tmp_path, "claude", **payload)
    store = tmp_path / "state/afriend/chat/chat.sqlite3"
    before = store.stat().st_mtime_ns
    assert _hook(tmp_path, "claude", **payload) is None
    assert store.stat().st_mtime_ns == before
    script = (
        "import sys, io; from afriend import entry;"
        "sys.argv = ['afriend', 'chat', 'notice', '--hook', 'claude'];"
        "code = entry.main(); print(code, 'afriend.cliargs' in sys.modules)"
    )
    done = subprocess.run(
        [sys.executable, "-c", script], input="{}", text=True, capture_output=True, timeout=20
    )
    assert done.stdout == "0 False\n", done
