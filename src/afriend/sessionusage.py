"""Token usage a CLI writes to its session log instead of its stdout.

kimi 2.5.0's `--output-format stream-json` carries no token counts at all
(measured: a whole run prints `system.version`, the assistant message and a
`session.resume_hint`, nothing else). The same run's session log,
`<KIMI_CODE_HOME>/sessions/<workdir>/<session_id>/agents/<agent>/wire.jsonl`,
records one `usage.record` event per model call:

    {"type":"usage.record","agentId":"main","model":"kimi-k3-1-pro",
     "usage":{"inputOther":40319,"output":40,"inputCacheRead":0,
              "inputCacheCreation":0},"usageScope":"turn",...}

The stdout names the session (`session.resume_hint`), so the log can be found
without guessing which session was this friend's. Only the usage lines are
returned: the log also holds the whole prompt and every tool result, and none
of that is copied anywhere.

The home is the friend's own private copy when it ran confined, which the
friend could write; so nothing here follows a symlink, opens anything but a
regular file, or reads without a bound. A missing or unreadable log is not an
error -- it is usage the run did not get, and the row says so.
"""

import contextlib
import json
import os
from pathlib import Path
import re
import stat

_SESSION_ID = re.compile(r"session_[0-9A-Za-z-]{8,64}")
_USAGE_MARKER = '"usage.record"'
_MAX_LOG_BYTES = 64 * 1024 * 1024
_MAX_AGENTS = 64


def session_id(stdout: str) -> str | None:
    """The session kimi named in its own `session.resume_hint` line."""
    found: str | None = None
    for line in stdout.splitlines():
        if "session.resume_hint" not in line:
            continue
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        value = event.get("session_id") if isinstance(event, dict) else None
        if (
            isinstance(value, str)
            and event.get("type") == "session.resume_hint"
            and _SESSION_ID.fullmatch(value)
        ):
            found = value
    return found


def _read_regular(path: Path) -> str:
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return ""
        with os.fdopen(os.dup(fd), "rb") as handle:
            data = handle.read(_MAX_LOG_BYTES)
    finally:
        os.close(fd)
    return data.decode("utf-8", errors="replace")


def _real_dirs(parent: Path) -> list[Path]:
    with os.scandir(parent) as entries:
        return [Path(entry.path) for entry in entries if entry.is_dir(follow_symlinks=False)]


def kimi_usage_log(home: Path, stdout: str) -> str:
    """Every `usage.record` line of the session `stdout` names, or ""."""
    sid = session_id(stdout)
    if sid is None:
        return ""
    lines: list[str] = []
    with contextlib.suppress(OSError):
        for workdir in _real_dirs(home / "sessions"):
            session = workdir / sid
            if session.is_symlink() or not session.is_dir():
                continue
            agents = session / "agents"
            if agents.is_symlink() or not agents.is_dir():
                continue
            for agent in sorted(_real_dirs(agents))[:_MAX_AGENTS]:
                with contextlib.suppress(OSError):
                    text = _read_regular(agent / "wire.jsonl")
                    lines.extend(line for line in text.splitlines() if _USAGE_MARKER in line)
    return "\n".join(lines)
