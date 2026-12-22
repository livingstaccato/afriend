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
regular file, or reads past one budget shared by every log. A missing or unreadable log is not an
error -- it is usage the run did not get, and the row says so.
"""

import contextlib
import itertools
import json
import os
from pathlib import Path
import re

from . import secureio

_SESSION_ID = re.compile(r"session_[0-9A-Za-z-]{8,64}")
_USAGE_MARKER = '"usage.record"'
_MAX_LOG_BYTES = 64 * 1024 * 1024
_MAX_AGENTS = 64
_MAX_ENTRIES = 4096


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
        if not isinstance(event, dict):
            continue
        value = event.get("session_id")
        if (
            isinstance(value, str)
            and event.get("type") == "session.resume_hint"
            and _SESSION_ID.fullmatch(value)
        ):
            found = value
    return found


def _subdirs(path: Path, home: Path) -> list[str]:
    """The real directories in `path`, reached from `home` refusing every
    symlinked component (secureio), at most `_MAX_ENTRIES`, sorted."""
    names: list[str] = []
    if os.name == "nt":
        secureio.secure_validate_directory(path, root=home)
        listing = os.scandir(path)
        descriptor = None
    else:
        descriptor = secureio.secure_open_directory(path, root=home)
        listing = os.scandir(descriptor)
    try:
        with listing as entries:
            for entry in itertools.islice(entries, _MAX_ENTRIES):
                if entry.is_dir(follow_symlinks=False):
                    names.append(entry.name)
    finally:
        if descriptor is not None:
            os.close(descriptor)
    return sorted(names)


def _read_regular(path: Path, home: Path, budget: int) -> bytes:
    """Up to `budget` bytes of a regular file reached safely from `home`."""
    descriptor = secureio.secure_open_read(path, root=home)
    try:
        chunks: list[bytes] = []
        while budget > 0:
            chunk = os.read(descriptor, min(64 * 1024, budget))
            if not chunk:
                break
            chunks.append(chunk)
            budget -= len(chunk)
        return b"".join(chunks)
    finally:
        os.close(descriptor)


def kimi_usage_log(home: Path, stdout: str) -> str:
    """Every `usage.record` line of the session `stdout` names, or "".

    Every directory is reached from `home` without following a symlink, and
    all the logs read share one `_MAX_LOG_BYTES` budget; a line the budget
    cuts is dropped.
    """
    sid = session_id(stdout)
    if sid is None:
        return ""
    home = Path(home)
    sessions = home / "sessions"
    lines: list[str] = []
    budget = _MAX_LOG_BYTES
    with contextlib.suppress(OSError):
        for workdir in _subdirs(sessions, home):
            agents = sessions / workdir / sid / "agents"
            try:
                names = _subdirs(agents, home)
            except OSError:
                continue
            for agent in names[:_MAX_AGENTS]:
                if budget <= 0:
                    break
                try:
                    data = _read_regular(agents / agent / "wire.jsonl", home, budget)
                except OSError:
                    continue
                budget -= len(data)
                if budget <= 0 and not data.endswith(b"\n"):
                    data = data[: data.rfind(b"\n") + 1]
                text = data.decode("utf-8", errors="replace")
                lines.extend(line for line in text.splitlines() if _USAGE_MARKER in line)
            # The session id names one session: the first workdir holding it.
            break
    return "\n".join(lines)


# codex names its thread on stdout (`thread.started`), and its rollout file
# ends with that id: sessions/YYYY/MM/DD/rollout-<local time>-<thread_id>.jsonl.
_THREAD_ID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_TURN_CONTEXT = '"turn_context"'
# The rollout is dated by when the run started; three days covers a run that
# crossed midnight and a clock or timezone that disagrees by one day.
_RECENT_DAYS = 3


def thread_id(stdout: str) -> str | None:
    """The thread codex named in its own `thread.started` line."""
    for line in stdout.splitlines():
        if '"thread.started"' not in line:
            continue
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(event, dict):
            continue
        value = event.get("thread_id")
        if event.get("type") == "thread.started" and isinstance(value, str):
            return value if _THREAD_ID.fullmatch(value) else None
    return None


def _files(path: Path, home: Path) -> list[str]:
    """The regular files directly in `path`, reached from `home` safely."""
    if os.name == "nt":
        secureio.secure_validate_directory(path, root=home)
        listing = os.scandir(path)
        descriptor = None
    else:
        descriptor = secureio.secure_open_directory(path, root=home)
        listing = os.scandir(descriptor)
    try:
        with listing as entries:
            return sorted(
                entry.name
                for entry in itertools.islice(entries, _MAX_ENTRIES)
                if entry.is_file(follow_symlinks=False)
            )
    finally:
        if descriptor is not None:
            os.close(descriptor)


def _recent_days(sessions: Path, home: Path) -> list[Path]:
    days: list[Path] = []
    for year in reversed(_subdirs(sessions, home)):
        for month in reversed(_subdirs(sessions / year, home)):
            for day in reversed(_subdirs(sessions / year / month, home)):
                days.append(sessions / year / month / day)
                if len(days) == _RECENT_DAYS:
                    return days
    return days


def codex_model_log(home: Path, stdout: str) -> str:
    """The model each `turn_context` of the rollout `stdout` names, one
    reduced `{"type":"turn_context","payload":{"model":...}}` line each, or "".

    The rollout also holds the prompt, every tool result and the operator's
    account ids; only the model leaves this function. Nothing is followed
    through a symlink, and the read is capped like kimi's.
    """
    tid = thread_id(stdout)
    if tid is None:
        return ""
    home = Path(home)
    lines: list[str] = []
    with contextlib.suppress(OSError):
        for day in _recent_days(home / "sessions", home):
            names = [
                n
                for n in _files(day, home)
                if n.startswith("rollout-") and n.endswith(f"-{tid}.jsonl")
            ]
            if not names:
                continue
            data = _read_regular(day / names[0], home, _MAX_LOG_BYTES)
            for line in data.decode("utf-8", errors="replace").splitlines():
                if _TURN_CONTEXT not in line:
                    continue
                try:
                    event = json.loads(line)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(event, dict):
                    continue
                payload = event.get("payload")
                model = payload.get("model") if isinstance(payload, dict) else None
                if event.get("type") == "turn_context" and isinstance(model, str):
                    lines.append(json.dumps({"type": "turn_context", "payload": {"model": model}}))
            break
    return "\n".join(lines)
