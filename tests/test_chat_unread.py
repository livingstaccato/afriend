"""Neither side of a conversation should have to guess that mail is piling up."""

import json
import os
from pathlib import Path
import subprocess
import sys
import time

from chat_support import chat, local
import pytest

CLAUDE = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "claude-conversation-one"}
MINUTE = 60


def _pair(tmp_path, now=1000):
    me = local(tmp_path, "mine", "claude")
    peer = local(tmp_path, "theirs", "codex")
    me("join", room="r", name="asker", now=now)
    peer("join", room="r", name="lark", now=now)
    return me, peer


def test_mail_piling_up_is_visible_to_both_sides(tmp_path):
    me, peer = _pair(tmp_path)
    for minute in (0, 5, 10):
        sent = peer("send", to=["@claude"], body="urgent", now=1000 + minute * MINUTE)
    (status,) = sent["recipient_status"]
    assert status["display"].endswith(" asker · claude")
    assert (status["unread"], status["oldest_unread"], status["last_read"]) == (3, 1000, None)
    assert status["mail_status"] == "3 unread, oldest 10 min, never read"

    now = 1000 + 41 * MINUTE
    told = me("peers", now=now, ambient=True)
    assert (told["unread"], told["oldest"]) == (3, 1000)
    assert told["unread_from"][0]["oldest"] == 1000
    line = me("notice", now=now)["line"]
    assert line == "afriend: 3 unread from 🎶 lark · codex, oldest 41 min"

    # Listing peers is not reading. Opening the inbox is.
    (seen,) = peer("peers", now=now)["peers"]
    assert seen["last_read"] is None and seen["unread"] == 3
    me("inbox", now=now)
    (seen,) = peer("peers", now=now + 52 * MINUTE)["peers"]
    assert seen["mail_status"] == "3 unread, oldest 1 h, last read 52 min ago"
    (row,) = [m for m in peer("who", now=now)["members"] if not m["you"]]
    assert row["last_read"] == now


def test_a_retried_send_reports_how_things_stand_now(tmp_path):
    me, peer = _pair(tmp_path)
    fields = dict(to=["@claude"], body="hi", key="k" * 16)
    first = peer("send", **fields)
    me("ack", message=first["message"], now=1010)
    again = peer("send", now=1020, **fields)
    assert again["message"] == first["message"]
    assert again["recipient_status"][0]["unread"] == 0
    (event,) = peer("thread", thread=first["thread"])["items"]
    assert "recipient_status" not in event


def test_only_a_wait_that_returns_mail_counts_as_reading(tmp_path):
    me, peer = _pair(tmp_path)
    me("wait", timeout=0, now=1005)
    assert peer("peers", now=1006)["peers"][0]["last_read"] is None
    peer("send", to=["@claude"], body="hi", now=1007)
    me("wait", timeout=0, now=1008)
    assert peer("peers", now=1009)["peers"][0]["last_read"] == 1008


def _run(root, *args, env=CLAUDE):
    """Any afriend command, as the conversation `env` names."""
    clean = {k: v for k, v in os.environ.items() if not k.startswith(("CLAUDE", "CODEX", "OMP"))}
    return subprocess.run(
        [sys.executable, *args],
        cwd=root,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
        env=dict(
            clean,
            **env,
            PYTHONUTF8="1",
            XDG_STATE_HOME=str(root / "state"),
            XDG_CONFIG_HOME=str(root / "config"),
            PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"),
        ),
    )


PROFILES = ("-m", "afriend", "profiles", "list")


@pytest.fixture
def mailed(tmp_path):
    chat(tmp_path, "join", "--room", "r", env=CLAUDE)
    peer = local(tmp_path, "theirs", "codex")
    now = int(time.time())
    peer("join", room="r", name="lark", now=now)
    peer("send", to=["@claude"], body="secret text", now=now)
    return tmp_path


def test_a_command_outside_chat_says_so_on_stderr_and_changes_nothing(mailed):
    store = mailed / "state/afriend/chat/chat.sqlite3"
    before = store.read_bytes()
    quiet = _run(mailed, *PROFILES, env={})
    told = _run(mailed, *PROFILES)
    assert quiet.returncode == told.returncode == 0
    assert told.stdout == quiet.stdout and quiet.stderr == ""
    assert told.stderr == "afriend: 1 unread from 🎶 lark · codex\n"
    assert store.read_bytes() == before
    # A command that is refused still says it, and keeps its own exit code.
    refused = _run(mailed, "-m", "afriend", "status", "no-such-run")
    assert refused.returncode != 0 and refused.stderr.endswith(told.stderr)


def test_a_command_outside_chat_never_depends_on_the_store(mailed, tmp_path_factory):
    (mailed / "state/afriend/chat/chat.sqlite3").write_bytes(b"not a database")
    broken = _run(mailed, *PROFILES)
    assert broken.returncode == 0 and broken.stderr == ""

    fresh = tmp_path_factory.mktemp("fresh")
    script = (
        "import sys, json; from afriend.cli import main; code = main(['profiles', 'list']);"
        "print(json.dumps([code, 'sqlite3' in sys.modules]))"
    )
    result = _run(fresh, "-c", script)
    assert json.loads(result.stdout.splitlines()[-1]) == [0, False]
    assert result.stderr == "" and not (fresh / "state/afriend/chat").exists()
