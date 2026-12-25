from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys


def chat(root, *args, cwd=None, error=None, stdin=None):
    env = dict(
        os.environ,
        PYTHONUTF8="1",
        XDG_STATE_HOME=str(root / "state"),
        XDG_CONFIG_HOME=str(root / "config"),
        PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"),
    )
    result = subprocess.run(
        [sys.executable, "-m", "afriend", "chat", *args, "--json"],
        cwd=cwd or root,
        env=env,
        input=stdin.encode("utf-8") if stdin is not None else None,
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == (0 if error is None else 1), result
    body = json.loads(result.stdout)
    assert body["schema"] == "afriend.chat/1"
    assert body["ok"] is (error is None)
    if error is not None:
        assert body["error"]["code"] == error
        return body["error"]
    return body["data"]


def local(root):
    """Call the same service with a controlled clock and isolated state."""
    from afriend.chat.service import LocalChat

    service = LocalChat(root / "state")

    def call(op, session=None, *, now=1000, **fields):
        return service.call(op, session=session, now=now, cwd=root, fields=fields)

    return call


def address(root, session):
    """The public ID other members use for the member acting as `session`."""
    with closing(sqlite3.connect(root / "state/afriend/chat/chat.sqlite3")) as db:
        return db.execute("SELECT id FROM members WHERE handle=?", (session,)).fetchone()[0]
