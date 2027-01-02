"""The line a host shows at the start of a turn, and the entry that asks for it."""

import json
import os
from pathlib import Path
import subprocess
import sys

from chat_support import local
import pytest

from afriend.chat import turnhook

EXECUTABLE = Path("/opt/afriend bin/afriend")
OTHERS = {
    "model": "opus",
    "hooks": {
        "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "my-own-hook"}]}],
        "Stop": [{"hooks": [{"type": "command", "command": "say done"}]}],
    },
}


def _notice(root, payload, host="claude"):
    result = subprocess.run(
        [sys.executable, "-m", "afriend", "chat", "notice", "--hook", host],
        input=payload,
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=10,
        env=dict(
            os.environ,
            PYTHONUTF8="1",
            XDG_STATE_HOME=str(root / "state"),
            PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"),
        ),
    )
    assert result.returncode == 0, result
    return result.stdout


def test_a_hook_prints_new_mail_once_and_reads_nothing(tmp_path):
    import time

    now = int(time.time())
    me = local(tmp_path, "my-session", "claude")
    peer = local(tmp_path, "theirs", "codex")
    me("join", room="r", now=now)
    peer("join", room="r", name="lark", now=now)
    peer("send", to=["@claude"], body="secret text", now=now)
    payload = json.dumps({"session_id": "my-session", "prompt": "hello"})
    line = _notice(tmp_path, payload)
    assert line == "afriend: 1 unread from lark · codex; lark · codex joined\n"
    assert _notice(tmp_path, payload) == ""
    assert me("checkin", now=now, ambient=True)["unread"] == 1


def test_late_bound_mail_is_announced_after_newer_mail(tmp_path):
    me = local(tmp_path, "mine", "claude")
    peer = local(tmp_path, "theirs", "codex")
    sender = peer("join", room="r", name="lark")
    me("join", room="r")
    peer("send", to=["@role:tester"], body="older")
    peer("send", to=["@claude"], body="newer")
    assert "1 unread" in me("notice")["line"]
    me("join", room="r", role="tester")
    assert me("notice")["line"] == f"afriend: 1 unread from {sender['display']}"


@pytest.mark.parametrize(
    "payload", ["", "nonsense", "[]", '{"session_id": 4}', '{"session_id":"x"}']
)
def test_a_hook_is_silent_for_a_conversation_that_never_joined(tmp_path, payload):
    assert _notice(tmp_path, payload) == ""


@pytest.mark.parametrize("host", turnhook.HOSTS)
def test_install_keeps_the_users_own_settings_and_uninstall_restores_them(tmp_path, host):
    target = turnhook.path(host, tmp_path.resolve())
    target.write_text(json.dumps(OTHERS))

    def run(install=False, uninstall=False, executable=EXECUTABLE):
        return turnhook.apply(host, target, executable, install, uninstall=uninstall)

    before = target.read_bytes()
    assert run() == "missing" and target.read_bytes() == before
    assert run(install=True) == "installed"
    settings = json.loads(target.read_text())
    mine, ours = settings["hooks"]["UserPromptSubmit"]
    assert mine == OTHERS["hooks"]["UserPromptSubmit"][0]
    assert ours["hooks"][0]["command"].endswith(f" chat notice --hook {host}")
    assert run() == run(install=True) == "ready"
    moved = Path("/elsewhere/afriend")
    assert run(executable=moved) == "outdated"
    assert run(install=True, executable=moved) == "updated"
    assert len(json.loads(target.read_text())["hooks"]["UserPromptSubmit"]) == 2
    assert run(uninstall=True) == "removed"
    assert json.loads(target.read_text()) == OTHERS
    assert run(uninstall=True) == "absent"


def test_install_creates_a_missing_file(tmp_path):
    target = turnhook.path("codex", tmp_path.resolve() / "home")
    assert turnhook.apply("codex", target, EXECUTABLE, True, uninstall=False) == "installed"
    assert turnhook.apply("codex", target, EXECUTABLE, False, uninstall=True) == "removed"
    assert json.loads(target.read_text()) == {}


@pytest.mark.parametrize(
    "text", ["{broken", "[]", '{"hooks": []}', '{"hooks":{"UserPromptSubmit":{}}}']
)
def test_a_file_it_cannot_understand_is_left_alone(tmp_path, text):
    target = turnhook.path("claude", tmp_path.resolve())
    target.write_text(text)
    assert turnhook.apply("claude", target, EXECUTABLE, True, uninstall=False) == "conflict"
    assert target.read_text() == text
