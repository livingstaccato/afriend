"""Offline checks for the idle-delivery runner. No logged-in harness is started."""

import importlib.util
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from afriend.chat.common import NOTICE_HOSTS

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("chat_notice", ROOT / "evals/chat/notice.py")
assert spec and spec.loader
notice = importlib.util.module_from_spec(spec)
spec.loader.exec_module(notice)


def test_idle_suite_is_opt_in_and_keeps_testing_after_failure(monkeypatch, capsys):
    called = []

    def run(host):
        called.append(host)
        if host == "claude":
            raise notice.Failure("offline")

    monkeypatch.setattr(notice, "run", run)
    monkeypatch.setattr(notice, "CLI", Path(sys.executable))
    for args in ([], ["pi"], ["--live", "codex", "unknown"]):
        with pytest.raises(SystemExit):
            notice.main(args)
    assert not called
    assert notice.main(["--live"]) == 1
    assert set(called) == set(NOTICE_HOSTS)
    assert "6/7 passed" in capsys.readouterr().out
    called.clear()
    assert notice.main(["--live", "agy", "opencode", "agy"]) == 0
    assert called == ["agy", "opencode"]


@pytest.fixture
def case(tmp_path, monkeypatch):
    from chat_support import address, local

    call = local(tmp_path)
    source, target = [call("join", room="x", name=name)["session"] for name in ("source", "target")]
    current = notice.Case.__new__(notice.Case)
    current.root = tmp_path
    current.state = tmp_path / "state"
    current.host = "agy"
    current.source = source
    current.target = target
    current.token = "ab1234cdef"
    current.mid = call("send", source, to=[address(tmp_path, target)], body=current.token)[
        "message"
    ]
    current.chat = lambda *args: call("checkin", target)
    return current, call


def test_receipt_requires_read_proof_ack_and_disconnected_listener(case):
    from afriend.chat.delivery import Listener

    current, call = case
    receipt = "RECEIVED " + current.token
    listener = Listener(current.state, current.target, "stdout")
    listener.start(1000)
    listener.delivered(current.mid)
    with pytest.raises(notice.Failure, match="acknowledgement"):
        current.verify(receipt)
    call("ack", current.target, message=current.mid)
    with pytest.raises(notice.Failure, match="connected"):
        current.verify(receipt)
    listener.close()
    with pytest.raises(notice.Failure, match="code"):
        current.verify("RECEIVED stale")
    current.verify(receipt + "\n\nAcknowledged.")


@pytest.mark.parametrize("host", ["agy", "kimi"])
def test_acp_permission_must_match_test_session_exact_command_and_single_use(case, host):
    current, _ = case
    current.host = host
    command = current.commands()[0]
    sent = []
    channel = SimpleNamespace(send=sent.append)
    allowed = set()
    tool = {"toolCallId": "call"}
    params = {
        "sessionId": "session",
        "options": [
            {"optionId": "never", "kind": "allow_always"},
            {"optionId": "one", "kind": "allow_once"},
        ],
        "toolCall": tool,
    }
    event = {"params": params, "id": 1}

    def request(cmd, session="session"):
        if host == "agy":
            args = {"CommandLine": cmd, "NotificationTimeoutSeconds": 10}
            tool.update(name="run_command", args=args, rawInput=args)
        else:
            tool.update(title="Bash")
        update = {"content": [{"content": {"text": json.dumps({"command": cmd})}}]}
        notice.approve_once(channel, current, session, event, {"call": update}, allowed)

    for cmd in (command + " extra", command.replace(current.target, current.source), command[:20]):
        with pytest.raises(notice.Failure):
            request(cmd)
    with pytest.raises(notice.Failure):
        request(command, "other")
    assert all(r["result"]["outcome"]["outcome"] == "cancelled" for r in sent)
    request(command)
    assert sent[-1]["result"]["outcome"] == {"outcome": "selected", "optionId": "one"}
    with pytest.raises(notice.Failure):
        request(command)
    if host == "agy":
        for unsafe in (True, "10", -1, 121):
            args = {"CommandLine": current.commands()[1], "NotificationTimeoutSeconds": unsafe}
            tool.update(args=args, rawInput=args)
            with pytest.raises(notice.Failure):
                notice.approve_once(channel, current, "session", event, {}, allowed)
    request(current.commands()[1])
    assert len(allowed) == 2


def test_codex_approval_bound_to_thread_phase_and_message():
    meta = dict(
        codex_approval_kind="mcp_tool_call",
        tool_name="afriend_chat",
        tool_params=dict(action="ack", message="mid"),
    )
    event = dict(
        method="mcpServer/elicitation/request",
        params=dict(threadId="thread", serverName="afriend-chat", _meta=meta),
    )
    approved = set()
    for thread, mid in (("other", "mid"), ("thread", ""), ("thread", "other")):
        assert not notice.codex_permission(event, thread, mid, approved)
    assert notice.codex_permission(event, "thread", "mid", approved)
    assert not notice.codex_permission(event, "thread", "mid", approved)


def test_kimi_permission_requires_full_matching_approval(case, monkeypatch):
    current, _ = case
    current.host = "kimi"
    monkeypatch.setattr(Path, "home", lambda: current.root)
    sid = "session_12345678-0000-4000-8000-0123456789ab"
    path = (
        current.root
        / ".kimi-code/sessions"
        / f"wd_{current.root.name}_123"
        / sid
        / "agents/main/wire.jsonl"
    )
    path.parent.mkdir(parents=True)
    command = current.commands()[0]
    req = dict(
        sessionId=sid,
        agentId="main",
        turnId=1,
        toolCallId="id",
        toolName="Bash",
        display=dict(kind="command", cwd=str(current.root), command=command),
    )
    path.write_text(
        json.dumps(dict(type="interaction.request", kind="approval", request=req)) + "\n"
    )
    assert not notice.kimi_approval(current, sid, "2:id")
    assert not notice.kimi_approval(current, "../", "1:id")
    record = notice.kimi_approval(current, sid, "1:id")
    assert notice.allowed_command(current, {"title": "Bash"}, record) == command
