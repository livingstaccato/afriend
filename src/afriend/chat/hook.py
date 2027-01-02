"""The process a host starts for each of its hooks: `afriend chat notice --hook HOST`.

A host runs it after every tool call, so it loads only the chat store, and a
conversation with nothing new costs one read-only look. It prints nothing
then, and nothing on any failure: chat must never break or slow a host's turn.
"""

import json
import os
from pathlib import Path
import sys
import time

from ..childenv import FRIEND_MARK
from .common import ChatError, Fields

# afriend's own extension for these hosts names the moment itself and passes the
# line on, so nothing here depends on the host's format.
_EXTENSIONS = ("pi", "omp", "opencode")
# host -> its own event name -> the moment it stands for.
EVENTS: dict[str, dict[str, str]] = {
    "claude": {"UserPromptSubmit": "prompt", "PostToolUse": "step", "Stop": "stop"},
    "codex": {"UserPromptSubmit": "prompt", "PostToolUse": "step", "Stop": "stop"},
    "kimi": {"UserPromptSubmit": "prompt", "PostToolBatch": "step", "Stop": "stop"},
    "agy": {"PreInvocation": "step", "Stop": "stop"},
    **{host: {name: name for name in ("prompt", "step", "stop")} for host in _EXTENSIONS},
}
# A hook's input carries the tool's whole result.
_MAX_BYTES = 32 * 1024 * 1024


def _moment(host: str, payload: Fields) -> tuple[str, str]:
    """The host's event name and the moment it stands for, or nothing to say at all."""
    if host == "agy":
        name = str(payload.get("hookEventName", ""))
        if payload.get("rootConversationId") not in (None, payload.get("conversationId")):
            return name, ""
        moment = EVENTS[host].get(name, "")
        if moment == "step" and payload.get("invocationNum") == 0:
            return name, "prompt"
        if moment == "stop" and (
            payload.get("continuationActive") or payload.get("terminationReason") != "NO_TOOL_CALL"
        ):
            return name, ""
        return name, moment
    name = str(payload.get("hook_event_name", ""))
    # A subagent shares its parent's conversation ID. The mail is the parent's.
    if payload.get("agent_id") not in (None, "", "main") or payload.get("stop_hook_active"):
        return name, ""
    return name, EVENTS[host].get(name, "")


def _shape(host: str, name: str, moment: str, line: str) -> Fields:
    if host in _EXTENSIONS:
        return {"notice": line}
    if host == "agy":
        if moment == "stop":
            return {"decision": "continue", "reason": line}
        return {"injectSteps": [{"systemMessage": {"systemMessage": line}}]}
    if moment != "stop":
        return {"hookSpecificOutput": {"hookEventName": name, "additionalContext": line}}
    if host == "kimi":
        return {
            "hookSpecificOutput": {"permissionDecision": "deny", "permissionDecisionReason": line}
        }
    return {"decision": "block", "reason": line}


def _nothing_new(home: Path, binding: str, moment: str) -> bool:
    """A look that takes no write lock. Uncertain means no."""
    import sqlite3

    from . import attention
    from .common import RETENTION
    from .store import snapshot

    now = int(time.time())
    try:
        with snapshot(home) as db:
            if db is None:
                return True
            row = db.execute(
                "SELECT id FROM members WHERE binding=? AND closed IS NULL AND seen>?",
                (binding, now - RETENTION),
            ).fetchone()
            return row is None or not attention.look(db, row["id"], now, moment)
    except (ChatError, sqlite3.Error):
        return False


def _where(payload: Fields) -> Path:
    """The folder the conversation works in. A host may run its hooks elsewhere."""
    given = payload.get("cwd")
    if isinstance(given, str) and (found := Path(given)).is_absolute() and found.is_dir():
        return found
    return Path.cwd()


def _line(home: Path, host: str | None, binding: str, moment: str, cwd: Path) -> str:
    # The start of a turn also refreshes presence, so it always writes.
    if moment != "prompt" and _nothing_new(home, binding, moment):
        return ""
    from .service import LocalChat

    found = LocalChat(home).call(
        "notice",
        session=None,
        fields={"event": moment},
        cwd=cwd,
        now=None,
        binding=binding,
        host=host,
    )
    return str(found["line"])


def main(host: str) -> int:
    if os.environ.get(FRIEND_MARK):
        # A reviewer works alone. Mail from open sessions would reach its verdict.
        return 0
    try:
        payload = json.loads(sys.stdin.buffer.read(_MAX_BYTES))
        if not isinstance(payload, dict):
            return 0
        name, moment = _moment(host, payload)
        if not moment:
            return 0
        from ..commands.chat import state_home
        from . import hostid

        home = state_home()
        conversation = payload.get("conversationId" if host == "agy" else "session_id")
        binding = hostid.binding(host, conversation)
        if binding is None or not (home / "afriend/chat/chat.sqlite3").exists():
            return 0
        # A subagent with its own conversation ID is nobody a message waits for.
        greets = None if payload.get("child") else host
        if line := _line(home, greets, binding, moment, _where(payload)):
            # ASCII only, whatever encoding the host gave this process.
            print(json.dumps(_shape(host, name, moment, line)))
    except (ChatError, ImportError, OSError, RuntimeError, ValueError, RecursionError):
        return 0
    return 0
