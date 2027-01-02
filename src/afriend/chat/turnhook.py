"""Add afriend's entries to a host's own hook file, and touch nothing else in it.

Each host keeps its hooks in its own format. Claude Code and Codex list groups
per event, Antigravity names each set of hooks, and Kimi keeps `[[hooks]]`
tables in its main configuration. Every entry runs the same command, and the
host tells it which event fired.
"""

from collections.abc import Callable
from contextlib import suppress
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import tomllib
from uuid import uuid4

from ..secureio import (
    secure_create_bytes,
    secure_init_root,
    secure_read_bytes,
    secure_replace,
    secure_unlink,
)
from .common import Fields
from .hook import EVENTS

_FILES = {"claude": "settings.json", "kimi": "config.toml"}
_TIMEOUT = 5
_MAX_BYTES = 1024 * 1024
# Antigravity's name for afriend's set of hooks.
_NAME = "afriend-chat"

# Kimi refuses its whole hook list over one event it does not know, the user's
# own hooks included. This one came with 2.12.
_SINCE = {"PostToolBatch": (2, 12)}
_VERSION = re.compile(r"(\d+)\.(\d+)")

# (event, command) pairs in the order the file holds them.
Entries = list[tuple[str, str]]


def path(host: str, root: Path) -> Path:
    return root / _FILES.get(host, "hooks.json")


def command(host: str, executable: Path) -> str:
    quoted = (
        subprocess.list2cmdline([str(executable)])
        if os.name == "nt"
        else shlex.quote(str(executable))
    )
    return quoted + _suffix(host)


def events(host: str, binary: str | None) -> list[str]:
    """The events this installed host can run a hook for."""
    names = list(EVENTS[host])
    if not any(name in _SINCE for name in names):
        return names
    version = (0, 0)
    with suppress(OSError, subprocess.SubprocessError):
        if binary:
            done = subprocess.run(
                [binary, "--version"],
                cwd=Path.home(),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=15,
            )
            if found := _VERSION.search(done.stdout):
                version = (int(found[1]), int(found[2]))
    return [name for name in names if version >= _SINCE.get(name, (0, 0))]


def _suffix(host: str) -> str:
    return f" chat notice --hook {host}"


def _write(target: Path, text: str, *, exists: bool) -> None:
    root = Path(target.anchor)
    payload = text.encode()
    if not exists:
        secure_init_root(target.parent)
        secure_create_bytes(target, payload, root=root)
        return
    tmp = target.with_name(".afriend-" + uuid4().hex)
    secure_create_bytes(tmp, payload, root=root)
    try:
        secure_replace(tmp, target, root=root)
    finally:
        secure_unlink(tmp, root=root, missing_ok=True)


def _dump(settings: Fields) -> str:
    return json.dumps(settings, indent=2, ensure_ascii=False) + "\n"


# ---- one function per format: (text, suffix, wanted) -> (entries found, new text) ----
# Each raises ValueError for a file it does not understand.


def _groups(text: str, suffix: str, wanted: Entries) -> tuple[Entries, str]:
    """Claude Code and Codex: {"hooks": {EVENT: [{"hooks": [HANDLER]}]}}."""
    settings = json.loads(text) if text.strip() else {}
    if not isinstance(settings, dict) or not isinstance(settings.get("hooks", {}), dict):
        raise ValueError("unexpected settings")
    found: Entries = []
    events: Fields = {}
    for event, groups in settings.get("hooks", {}).items():
        if not isinstance(groups, list):
            raise ValueError("unexpected event")
        kept = []
        for group in groups:
            handlers = group.get("hooks", []) if isinstance(group, dict) else None
            if not isinstance(handlers, list) or not all(isinstance(h, dict) for h in handlers):
                raise ValueError("unexpected group")
            rest = [h for h in handlers if not str(h.get("command", "")).endswith(suffix)]
            found += [(event, str(h["command"])) for h in handlers if h not in rest]
            # A group goes only when removing ours leaves it empty.
            if rest or not handlers:
                kept.append({**group, "hooks": rest} if "hooks" in group else group)
        if kept or not groups:
            events[event] = kept
    for event, line in wanted:
        entry = {"hooks": [{"type": "command", "command": line, "timeout": _TIMEOUT}]}
        events.setdefault(event, []).append(entry)
    if events or not found:
        if events:
            settings["hooks"] = events
    else:
        settings.pop("hooks", None)
    return found, _dump(settings)


def _named(text: str, suffix: str, wanted: Entries) -> tuple[Entries, str]:
    """Antigravity: {NAME: {EVENT: [HANDLER]}}. The name is afriend's own."""
    settings = json.loads(text) if text.strip() else {}
    if not isinstance(settings, dict):
        raise ValueError("unexpected settings")
    ours = settings.pop(_NAME, {})
    if not isinstance(ours, dict):
        raise ValueError("unexpected entry")
    found: Entries = []
    for event, handlers in ours.items():
        if (
            not isinstance(handlers, list)
            or not all(isinstance(h, dict) for h in handlers)
            or not all(str(h.get("command", "")).endswith(suffix) for h in handlers)
        ):
            # Including `enabled: false`: the user switched it off on purpose.
            raise ValueError("edited entry")
        found += [(event, str(h["command"])) for h in handlers]
    if wanted:
        settings[_NAME] = {
            event: [{"type": "command", "command": line, "timeout": _TIMEOUT}]
            for event, line in wanted
        }
    return found, _dump(settings)


_KEY = re.compile(r"\s*(event|command|matcher|timeout)\s*=")


def _without_tables(text: str, suffix: str) -> str:
    """Cut the lines of our own `[[hooks]]` tables and keep every other line."""
    lines = text.splitlines(keepends=True)
    kept: list[str] = []
    index = 0
    while index < len(lines):
        end = index + 1
        if lines[index].strip() == "[[hooks]]":
            while end < len(lines) and _KEY.match(lines[end]):
                end += 1
            try:
                table = tomllib.loads("".join(lines[index:end]))["hooks"][0]
            except tomllib.TOMLDecodeError:
                table = {}
            if str(table.get("command", "")).endswith(suffix):
                # With the blank line that set it apart.
                if kept and not kept[-1].strip():
                    kept.pop()
                index = end
                continue
        kept += lines[index:end]
        index = end
    return "".join(kept)


def _tables(text: str, suffix: str, wanted: Entries) -> tuple[Entries, str]:
    """Kimi: `[[hooks]]` tables in TOML the user also edits, comments and all."""
    settings = tomllib.loads(text)
    hooks = settings.get("hooks", [])
    if not isinstance(hooks, list) or not all(isinstance(h, dict) for h in hooks):
        raise ValueError("unexpected hooks")
    mine = [h for h in hooks if str(h.get("command", "")).endswith(suffix)]
    added = [dict(event=event, command=line, timeout=_TIMEOUT) for event, line in wanted]
    changed = _without_tables(text, suffix) if mine else text
    for entry in added:
        if changed and not changed.endswith("\n"):
            changed += "\n"
        changed += ("\n" if changed else "") + "[[hooks]]\n"
        # A JSON string is a valid TOML basic string.
        changed += "".join(
            f"{key} = {json.dumps(value, ensure_ascii=False)}\n" for key, value in entry.items()
        )
    # The text was edited by hand, so prove that nothing else changed.
    expected = {**settings, "hooks": [h for h in hooks if h not in mine] + added}
    if not expected["hooks"]:
        del expected["hooks"]
    if tomllib.loads(changed) != expected:
        raise ValueError("cannot edit this file safely")
    return [(str(h.get("event", "")), str(h["command"])) for h in mine], changed


_FORMATS: dict[str, Callable[[str, str, Entries], tuple[Entries, str]]] = {
    "claude": _groups,
    "codex": _groups,
    "agy": _named,
    "kimi": _tables,
}
# The other hosts in EVENTS take an extension instead, which setup installs.
HOSTS = tuple(_FORMATS)


def apply(
    host: str,
    target: Path,
    executable: Path,
    install: bool,
    *,
    uninstall: bool,
    wants: list[str] | None = None,
) -> str:
    """Report, add, refresh or remove the entries. Returns a setup status."""
    try:
        raw = secure_read_bytes(target, root=Path(target.anchor), max_bytes=_MAX_BYTES)
    except FileNotFoundError:
        raw = None
    line = command(host, executable)
    wanted = [(event, line) for event in (EVENTS[host] if wants is None else wants)]
    try:
        # Decoded as it is, so a file with Windows line endings keeps them.
        found, text = _FORMATS[host](
            (raw or b"").decode("utf-8"), _suffix(host), [] if uninstall else wanted
        )
    except ValueError:
        return "conflict"
    if uninstall:
        if not found:
            return "absent"
    elif sorted(found) == sorted(wanted):
        return "ready"
    elif not install:
        return "outdated" if found else "missing"
    _write(target, text, exists=raw is not None)
    if uninstall:
        return "removed"
    return "updated" if found else "installed"
