"""Offline receiver tests. No host configuration or credentials needed."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from uuid import uuid4

from chat_support import address, local
import pytest

from afriend.chat import codex_mcp, delivery, setup
from afriend.chat.common import ChatError
from afriend.cli import main


def test_stdio_discovery_does_not_create_membership(tmp_path):
    payload = [
        {"id": 0, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
        {"method": "notifications/initialized"},
        {"id": 1, "method": "tools/list"},
        {
            "id": 2,
            "method": "tools/call",
            "params": {"name": "afriend_chat", "arguments": {"action": "join"}},
        },
        {"id": 3, "method": "unknown"},
    ]
    state = tmp_path / "state"
    proc = subprocess.run(
        [sys.executable, "-m", "afriend", "chat", "mcp"],
        input="".join(json.dumps(obj) + "\n" for obj in payload),
        text=True,
        capture_output=True,
        env=dict(os.environ, XDG_STATE_HOME=str(state)),
        timeout=10,
        check=True,
    )
    init, listing, error, unsupported = map(json.loads, proc.stdout.splitlines())
    assert init["result"]["capabilities"] == {"tools": {}}
    assert listing["result"]["tools"][0]["name"] == "afriend_chat"
    assert error["result"]["isError"]
    assert unsupported["error"]["code"] == -32601
    assert not (state / "afriend").exists()


def test_mcp_binds_each_thread_and_queues_only_metadata(tmp_path, monkeypatch):
    receiver = codex_mcp.Receiver(tmp_path / "state")
    first, second = str(uuid4()), str(uuid4())
    monkeypatch.setenv("CODEX_THREAD_ID", second)
    monkeypatch.setattr(delivery, "safe_which", lambda _: "/bin/codex")
    sent = []

    def queue(argv, **kwargs):
        sent.append(argv)
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(delivery.subprocess, "run", queue)

    def call(thread, action, **kw):
        return receiver.call(
            {
                "_meta": {"threadId": thread},
                "name": "afriend_chat",
                "arguments": dict(action=action, **kw),
            }
        )

    try:
        a = call(first, "join", room="test", name="first")["session"]
        with pytest.raises(ChatError, match="not in a room"):
            call(second, "leave")
        b = call(second, "join", room="test", name="second")["session"]
        for bad in [
            {"session": b},
            {"threadId": second},
            {"timeout": True},
            {"limit": 0},
            {"interval_ms": 99},
        ]:
            with pytest.raises(ChatError):
                call(first, "listen", **bad)
        call(first, "listen", **{"from": address(tmp_path, b)}, interval_ms=100, timeout=30)
        assert call(first, "checkin")["connected"]
        msg = call(second, "send", to=[address(tmp_path, a)], body="secret text")["message"]
        end = time.monotonic() + 25
        while call(first, "checkin")["connected"]:
            assert time.monotonic() < end
            time.sleep(0.05)
        assert len(sent) == 1
        assert sent[0][2:4] == ["--thread", first]
        assert msg in sent[0][-1] and "secret" not in sent[0][-1]
        assert call(first, "inbox")["items"][0]["body"] == "secret text"
        assert call(first, "ack", message=msg)["acked"]
        call(first, "leave")
        assert call(second, "checkin")["session"] == b
    finally:
        receiver.close()


def test_agy_requires_host_id_and_correct_membership(tmp_path, monkeypatch, capsys):
    call = local(tmp_path)
    now = int(time.time())
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    a, b = [call("join", room="test", harness=h, now=now)["session"] for h in ("codex", "agy")]
    mid = call("send", a, to=[address(tmp_path, b)], body="private", now=now)["message"]
    monkeypatch.setattr(delivery, "safe_which", lambda name: "/bin/" + name)
    args = ["chat", "listen", "--via", "agy", "--json", "--session"]
    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", "mistake")
    assert main([*args, b]) == 1
    target = str(uuid4())
    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", target)
    assert main([*args, a]) == 1

    def send(argv, **kwargs):
        assert argv[:-1] == ["/bin/agentapi", "send-message", target]
        assert mid in argv[-1] and "private" not in argv[-1]
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(delivery.subprocess, "run", send)
    assert main([*args, b]) == 0
    assert "private" not in capsys.readouterr().out


@pytest.mark.posix_only(reason="Extension handshake uses POSIX pipes")
@pytest.mark.parametrize("host", ["opencode", "pi"])
def test_extension_confirmation_only_after_acceptance(tmp_path, host):
    call = local(tmp_path)
    now = int(time.time())
    a, b = [call("join", room="test", harness=h, now=now)["session"] for h in ("agy", host)]
    mid = call("send", a, to=[address(tmp_path, b)], body="private", now=now)["message"]
    for valid in (False, True):
        with subprocess.Popen(
            [
                sys.executable,
                "-m",
                "afriend",
                "chat",
                "listen",
                "--via",
                host,
                "--session",
                b,
                "--timeout",
                "30",
                "--json",
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            env=dict(os.environ, XDG_STATE_HOME=str(tmp_path / "state")),
        ) as proc:
            try:
                assert json.loads(proc.stdout.readline()) == {"ready": True}
                item = json.loads(proc.stdout.readline())
                assert item["message"] == mid and "private" not in item["notice"]
                proc.communicate((mid if valid else "wrong") + "\n", timeout=8)
                assert proc.returncode == int(not valid)
            finally:
                if proc.poll() is None:
                    proc.kill()
    assert call("inbox", b, now=now)["items"][0]["message"] == mid
    worker = delivery.Listener(tmp_path / "state", b, host)
    worker.start(now)
    assert worker.next_notice(now) is None
    worker.close()


@pytest.mark.posix_only(reason="Extension handshake uses POSIX pipes")
@pytest.mark.parametrize(
    ("answer", "code", "again"),
    [(None, "delivery_unconfirmed", False), ("", "delivery_failed", True)],
)
def test_only_a_refused_extension_notice_is_sent_again(tmp_path, monkeypatch, answer, code, again):
    """Silence may hide an accepted notice. A closed pipe is a refusal."""
    call = local(tmp_path)
    now = int(time.time())
    a, b = [call("join", room="test", harness=h, now=now)["session"] for h in ("agy", "pi")]
    mid = call("send", a, to=[address(tmp_path, b)], body="private", now=now)["message"]
    reader, writer = os.pipe()
    monkeypatch.setattr(delivery, "_ACCEPT_SECONDS", 0.2)
    worker = delivery.Listener(tmp_path / "state", b, "pi")
    worker.start(now)
    with os.fdopen(reader) as stdin, os.fdopen(writer, "w") as host:
        monkeypatch.setattr(delivery.sys, "stdin", stdin)
        real = delivery.json.dumps

        def close_after_notice(value, **options):
            if answer is not None and "notice" in value:
                host.close()
            return real(value, **options)

        monkeypatch.setattr(delivery.json, "dumps", close_after_notice)
        with pytest.raises(ChatError) as failure:
            delivery._pump(worker, None, time.monotonic() + 5, 1, 100, True, "")
        monkeypatch.undo()
    assert failure.value.code == code
    worker.start(now)
    assert worker.next_notice(now) == ({"message": mid, "kind": "message"} if again else None)
    worker.close()


def _node_runs_typescript():
    node = shutil.which("node")
    if node is None:
        return False
    probe = subprocess.run(
        [node, "-p", "Boolean(process.features.typescript)"], capture_output=True, text=True
    )
    return probe.stdout.strip() == "true"


@pytest.mark.posix_only(reason="Extension handshake uses POSIX pipes")
@pytest.mark.skipif(not _node_runs_typescript(), reason="needs a node that runs TypeScript")
def test_a_notice_the_host_rejects_is_sent_again_by_the_real_extension(tmp_path):
    call = local(tmp_path)
    now = int(time.time())
    a, b = [call("join", room="test", harness=h, now=now)["session"] for h in ("agy", "pi")]
    mid = call("send", a, to=[address(tmp_path, b)], body="private", now=now)["message"]
    exe = tmp_path / "afriend"
    exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" -m afriend "$@"\n')
    exe.chmod(0o755)
    source = "\n".join(
        (setup._ASSETS / f"receivers/{name}.ts").read_text(encoding="utf-8")
        for name in ("notice", "receiver")
    )
    script = tmp_path / "extension.ts"
    script.write_text(
        source.replace("__AFRIEND_EXECUTABLE__", json.dumps(str(exe)))
        + f"""
const input = {{ session: {json.dumps(b)}, timeout: 20, interval_ms: 100 }}
const active = new Set<any>()
await listen("pi", "thread", input, async () => {{ throw Error("Session changed.") }}, active)
""",
        encoding="utf-8",
    )
    subprocess.run(
        [shutil.which("node"), str(script)],
        env=dict(os.environ, XDG_STATE_HOME=str(tmp_path / "state")),
        check=True,
        timeout=30,
    )
    assert call("checkin", b, now=now)["delivery_reason"] == "delivery_failed"
    worker = delivery.Listener(tmp_path / "state", b, "pi")
    worker.start(int(time.time()))
    assert worker.next_notice(int(time.time()))["message"] == mid
    worker.close()


@pytest.mark.posix_only(reason="POSIX extension installation")
def test_setup_previews_installs_and_respects_user_changes(tmp_path, monkeypatch):
    exe = tmp_path / 'a "quote" and spaces' / "afriend"
    exe.parent.mkdir()
    exe.touch()
    monkeypatch.setattr(sys, "argv", [str(exe)])
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(tmp_path / "pi"))
    monkeypatch.setattr(setup, "safe_which", lambda name: "/bin/" + name)

    def status(install):
        return setup.setup(["pi"], install)["receivers"][0]["status"]

    path = tmp_path / "pi/extensions/afriend.ts"
    assert status(False) == "missing" and not path.parent.exists()
    assert status(True) == "installed"
    assert json.dumps(str(exe)) in path.read_text()
    assert status(True) == "ready"
    path.write_bytes(setup._managed(b"older", False))
    assert status(False) == "outdated"
    assert status(True) == "updated"
    path.write_text("custom")
    assert status(True) == "conflict" and path.read_text() == "custom"
    path.unlink()
    path.symlink_to(exe)
    assert status(True) == "unavailable" and not exe.read_bytes()


def test_codex_setup_refuses_to_replace_other_server(monkeypatch):
    def run(argv, **kwargs):
        assert argv[2] == "get"
        return subprocess.CompletedProcess(
            argv, 0, stdout=json.dumps({"enabled": True, "transport": {"command": "other"}})
        )

    monkeypatch.setattr(setup.subprocess, "run", run)
    assert setup._codex("/bin/codex", Path("/bin/afriend"), True) == "conflict"


def test_the_codex_tool_advertises_the_limits_each_action_enforces():
    from afriend.chat import validation

    props = codex_mcp._TOOL["inputSchema"]["properties"]
    wait_low, wait_high = validation.RANGES["timeout"]
    listen_low, listen_high = delivery.WINDOW["timeout"]
    timeout = props["timeout"]
    assert (timeout["minimum"], timeout["maximum"]) == (
        min(wait_low, listen_low),
        max(wait_high, listen_high),
    )
    assert f"wait {wait_low}-{wait_high}" in timeout["description"]
    assert f"listen {listen_low}-{listen_high}" in timeout["description"]
    for name in ("limit", "interval_ms"):
        assert (props[name]["minimum"], props[name]["maximum"]) == delivery.WINDOW[name]
    for name in ("deadline", "replies"):
        assert (props[name]["minimum"], props[name]["maximum"]) == validation.RANGES[name]


@pytest.mark.parametrize(
    "window",
    [
        (delivery.WINDOW["timeout"][0] - 1, 1, 500),
        (delivery.WINDOW["timeout"][1] + 1, 1, 500),
        (60, delivery.WINDOW["limit"][1] + 1, 500),
        (60, 1, delivery.WINDOW["interval_ms"][0] - 1),
    ],
)
def test_a_listen_window_outside_the_advertised_limits_is_refused(window):
    with pytest.raises(ChatError) as caught:
        delivery.check_window(*window)
    assert caught.value.code == "invalid_field"
