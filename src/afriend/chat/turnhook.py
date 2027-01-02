"""Show the unread line at the start of a host's next turn, without starting one.

Claude Code and Codex run `UserPromptSubmit` hooks when the user sends a
prompt and add what the hook prints to that turn. Setup adds one entry to the
user's own hook file and touches nothing else in it.
"""

import json
import os
from pathlib import Path
import shlex
import subprocess
from uuid import uuid4

from ..secureio import (
    secure_create_bytes,
    secure_init_root,
    secure_read_bytes,
    secure_replace,
    secure_unlink,
)
from .common import Fields

EVENT = "UserPromptSubmit"
HOSTS = ("claude", "codex")
_TIMEOUT = 5
_MAX_BYTES = 1024 * 1024


def path(host: str, root: Path) -> Path:
    return root / ("settings.json" if host == "claude" else "hooks.json")


def command(host: str, executable: Path) -> str:
    quoted = (
        subprocess.list2cmdline([str(executable)])
        if os.name == "nt"
        else shlex.quote(str(executable))
    )
    return quoted + _suffix(host)


def _suffix(host: str) -> str:
    return f" chat notice --hook {host}"


def _write(target: Path, settings: Fields, *, exists: bool) -> None:
    root = Path(target.anchor)
    payload = (json.dumps(settings, indent=2, ensure_ascii=False) + "\n").encode()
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


def _shaped(settings: object) -> bool:
    """Whether the parts this module edits are what the host itself accepts."""
    if not isinstance(settings, dict) or not isinstance(settings.get("hooks", {}), dict):
        return False
    groups = settings.get("hooks", {}).get(EVENT, [])
    return isinstance(groups, list) and all(
        isinstance(group, dict)
        and isinstance(group.get("hooks", []), list)
        and all(isinstance(hook, dict) for hook in group.get("hooks", []))
        for group in groups
    )


def _without_ours(groups: list[Fields], host: str) -> list[Fields]:
    """Drop afriend's entry, and a group only when that leaves it empty."""
    kept = []
    for group in groups:
        hooks = [
            hook
            for hook in group.get("hooks", [])
            if not str(hook.get("command", "")).endswith(_suffix(host))
        ]
        if hooks or not group.get("hooks"):
            kept.append({**group, "hooks": hooks} if "hooks" in group else group)
    return kept


def apply(host: str, target: Path, executable: Path, install: bool, *, uninstall: bool) -> str:
    """Report, add, refresh or remove the entry. Returns a setup status."""
    try:
        raw = secure_read_bytes(target, root=Path(target.anchor), max_bytes=_MAX_BYTES)
    except FileNotFoundError:
        raw = None
    try:
        settings = json.loads(raw) if raw and raw.strip() else {}
    except ValueError:
        return "conflict"
    if not _shaped(settings):
        return "conflict"
    wanted = command(host, executable)
    groups = settings.get("hooks", {}).get(EVENT, [])
    found = [
        str(hook.get("command", ""))
        for group in groups
        for hook in group.get("hooks", [])
        if str(hook.get("command", "")).endswith(_suffix(host))
    ]
    if uninstall:
        if not found:
            return "absent"
        rest = _without_ours(groups, host)
        if rest:
            settings["hooks"][EVENT] = rest
        else:
            del settings["hooks"][EVENT]
            if not settings["hooks"]:
                del settings["hooks"]
        _write(target, settings, exists=True)
        return "removed"
    if found == [wanted]:
        return "ready"
    if not install:
        return "outdated" if found else "missing"
    entry = {"hooks": [{"type": "command", "command": wanted, "timeout": _TIMEOUT}]}
    settings.setdefault("hooks", {})[EVENT] = [*_without_ours(groups, host), entry]
    _write(target, settings, exists=raw is not None)
    return "updated" if found else "installed"
