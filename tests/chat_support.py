from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

# Variables a host exports. A test names its own host or none at all.
_HOST_ENV = (
    "CLAUDE_CODE_SESSION",
    "CLAUDE_CODE_SESSION_ID",
    "CLAUDECODE",
    "OMPCODE",
    "CODEX_SESSION_ID",
    "CODEX_THREAD_ID",
    "CODEX_SANDBOX",
    "CODEX_COMPANION_SESSION_ID",
    "OPENCODE_SERVER_PASSWORD",
    "ANTIGRAVITY_CONVERSATION_ID",
    "ANTIGRAVITY_TRAJECTORY_ID",
    "KIMI_CODE_SESSION_ID",
    "OPENCODE_SESSION_ID",
    "PI_CODING_AGENT",
    "PI_SESSION_ID",
)


def chat(root, *args, cwd=None, error=None, stdin=None, env=None, whole=False):
    """Run the CLI. `env` names a host, `whole` returns the envelope with ambient."""
    inherited = {k: v for k, v in os.environ.items() if k not in _HOST_ENV}
    env = dict(
        inherited,
        **(env or {}),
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
    return body if whole else body["data"]


def local(root, conversation=None, host=None):
    """Call the same service with a controlled clock and isolated state.

    `conversation` stands for the ID a host exports for the calling
    conversation, and `host` for the harness afriend detected.
    """
    from afriend.chat.rooms import host_key
    from afriend.chat.service import LocalChat

    service = LocalChat(root / "state")
    binding = host_key(host or "test", conversation) if conversation else None

    def call(op, session=None, *, now=1000, ambient=False, **fields):
        """The operation's own data, or with `ambient=True` what it also reported."""
        data = service.call(
            op, session=session, now=now, cwd=root, fields=fields, binding=binding, host=host
        )
        found = data.pop("ambient", None)
        return found if ambient else data

    return call


def address(root, session):
    """The public ID other members use for the member acting as `session`."""
    with closing(sqlite3.connect(root / "state/afriend/chat/chat.sqlite3")) as db:
        return db.execute("SELECT id FROM members WHERE handle=?", (session,)).fetchone()[0]
