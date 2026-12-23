"""Install optional, dormant host tools. Keep joins and listener startup separate."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

from ..execresolve import safe_which
from ..secureio import (
    secure_create_bytes,
    secure_mkdir,
    secure_read_bytes,
    secure_replace,
    secure_unlink,
)
from .common import ChatError, Fields

_ASSETS = Path(__file__).resolve().parents[1] / "assets"
_SERVER = "afriend-chat"


def render(host: str, executable: Path) -> bytes:
    root = _ASSETS / "receivers"
    source = (root / "receiver.ts").read_text(encoding="utf-8")
    source = source.replace("__AFRIEND_EXECUTABLE__", json.dumps(str(executable)))
    return (source + "\n" + (root / (host + ".ts")).read_text(encoding="utf-8")).encode()


def _managed(content: bytes, markdown: bool) -> bytes:
    tag = b"afriend chat setup " + hashlib.sha256(content).hexdigest().encode()
    return content + (b"\n<!-- " + tag + b" -->\n" if markdown else b"\n// " + tag + b"\n")


def _file(path: Path, content: bytes, install: bool) -> str:
    root = Path(path.anchor)
    markdown = path.suffix == ".md"
    payload = _managed(content, markdown)
    try:
        prior = secure_read_bytes(path, root=root, max_bytes=128 * 1024)
    except FileNotFoundError:
        if not install:
            return "missing"
        if not path.parent.exists():
            secure_mkdir(path.parent, root=root, parents=True)
        secure_create_bytes(path, payload, root=root)
        return "installed"
    if prior == payload or (markdown and prior == content):
        return "ready"
    if prior != _managed(prior.rsplit(b"\n", 2)[0], markdown):
        return "conflict"
    if not install:
        return "outdated"
    tmp = path.with_name(".afriend-" + uuid4().hex)
    secure_create_bytes(tmp, payload, root=root)
    try:
        secure_replace(tmp, path, root=root)
    finally:
        secure_unlink(tmp, root=root, missing_ok=True)
    return "updated"


def _codex(binary: str, executable: Path, install: bool) -> str:
    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [binary, "mcp", *args],
            cwd=Path.home(),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
        )

    result = run("get", _SERVER, "--json")
    if result.returncode:
        if f"No MCP server named '{_SERVER}' found" not in result.stderr:
            return "unavailable"
        if not install:
            return "missing"
        added = run("add", _SERVER, "--", str(executable), "chat", "mcp")
        if added.returncode:
            return "unavailable"
        return "installed" if _codex(binary, executable, False) == "ready" else "unavailable"
    config = json.loads(result.stdout)
    transport = config.get("transport", {})
    if (
        config.get("enabled")
        and transport.get("command") == str(executable)
        and transport.get("args") == ["chat", "mcp"]
        and not config.get("disabled_tools")
        and (config.get("enabled_tools") is None or "afriend_chat" in config["enabled_tools"])
    ):
        return "ready"
    return "conflict"


def _directory(variable: str, default: Path) -> Path:
    value = Path(os.environ.get(variable, ""))
    return value if value.is_absolute() else default


def setup(hosts: list[str] | None, install: bool) -> Fields:
    executable = Path(sys.argv[0]).absolute()
    if executable.name not in ("afriend", "afriend.exe") or not executable.is_file():
        raise ChatError("unavailable", "Run setup using the installed afriend executable.")
    home = Path.home()
    pi = _directory("PI_CODING_AGENT_DIR", home / ".pi/agent")
    oc = _directory("XDG_CONFIG_HOME", home / ".config") / "opencode"
    skill = (_ASSETS / "entrypoints/chat/SKILL.md").read_bytes()
    files = {
        "pi": [(pi / "extensions/afriend.ts", render("pi", executable))],
        "opencode": [
            (oc / "plugins/afriend/index.ts", render("opencode", executable)),
            (oc / "skills/chat/SKILL.md", skill),
        ],
        "agy": [(home / ".gemini/config/skills/chat/SKILL.md", skill)],
    }
    rows: list[Fields] = []
    for host in dict.fromkeys(hosts or ["codex", *files]):
        binary = safe_which(host)
        if not binary or (host in ("pi", "opencode") and os.name != "posix"):
            rows.append(
                dict(host=host, target=host, status="unsupported" if binary else "off PATH")
            )
            continue
        if host == "codex":
            try:
                status = _codex(binary, executable, install)
            except (OSError, ValueError, subprocess.TimeoutExpired):
                status = "unavailable"
            rows.append(dict(host=host, target="MCP · " + _SERVER, status=status))
            continue
        for path, content in files[host]:
            try:
                status = _file(path, content, install)
            except OSError:
                status = "unavailable"
            rows.append(dict(host=host, target=str(path), status=status))
    return dict(receivers=rows, install=install)
