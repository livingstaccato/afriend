"""Install optional, dormant host tools. Keep joins and listener startup separate."""

from contextlib import suppress
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tomllib
from uuid import uuid4

from .. import skillsync
from ..cli_homes import omp_source_home
from ..execresolve import safe_which
from ..secureio import (
    secure_create_bytes,
    secure_init_root,
    secure_read_bytes,
    secure_replace,
    secure_unlink,
)
from . import turnhook
from .common import NOTICE_HOSTS, ChatError, Fields

_ASSETS = Path(__file__).resolve().parents[1] / "assets"
_SERVER = "afriend-chat"


def render(host: str, executable: Path) -> bytes:
    root = _ASSETS / "receivers"
    # oh-my-pi listens through its own bash tool, so it gets no listening tool.
    names = ["notice", *([] if host == "omp" else ["receiver"]), host]
    source = "\n".join((root / f"{name}.ts").read_text(encoding="utf-8") for name in names)
    return source.replace("__AFRIEND_EXECUTABLE__", json.dumps(str(executable))).encode()


def _managed(content: bytes, markdown: bool) -> bytes:
    tag = b"afriend chat setup " + hashlib.sha256(content).hexdigest().encode()
    return content + (b"\n<!-- " + tag + b" -->\n" if markdown else b"\n// " + tag + b"\n")


def _clear(directory: Path) -> None:
    """Remove a directory setup made for its own file, once nothing is in it.

    An empty one left behind reads as a separately installed skill, so a later
    install would add a second copy beside the plugin's. Directories shared
    with other tools, such as `skills` or `extensions`, are left alone.
    """
    if directory.name in ("chat", "afriend"):
        with suppress(OSError):
            directory.rmdir()


def _file(path: Path, content: bytes, install: bool, *, uninstall: bool = False) -> str:
    root = Path(path.anchor)
    markdown = path.suffix == ".md"
    payload = _managed(content, markdown)
    try:
        prior = secure_read_bytes(path, root=root, max_bytes=128 * 1024)
    except FileNotFoundError:
        if uninstall:
            _clear(path.parent)
            return "absent"
        if not install:
            return "missing"
        secure_init_root(path.parent)
        secure_create_bytes(path, payload, root=root)
        return "installed"
    if markdown and prior == content:
        return "external"
    if prior == payload and not uninstall:
        return "ready"
    if prior != _managed(prior.rsplit(b"\n", 2)[0], markdown):
        return "conflict"
    if uninstall:
        secure_unlink(path, root=root)
        _clear(path.parent)
        return "removed"
    if not install:
        return "outdated"
    tmp = path.with_name(".afriend-" + uuid4().hex)
    secure_create_bytes(tmp, payload, root=root)
    try:
        secure_replace(tmp, path, root=root)
    finally:
        secure_unlink(tmp, root=root, missing_ok=True)
    return "updated"


def _codex_home() -> Path:
    return _directory("CODEX_HOME", Path.home() / ".codex")


def _servers() -> Fields:
    """The MCP servers in Codex's own configuration, empty without one."""
    # Only read here, so a file linked from elsewhere is as good as Codex's own.
    path = _resolved(_codex_home() / "config.toml")
    try:
        raw = secure_read_bytes(path, root=Path(path.anchor), max_bytes=2**20)
    except FileNotFoundError:
        return {}
    servers = tomllib.loads(raw.decode()).get("mcp_servers", {})
    if not isinstance(servers, dict):
        raise ValueError("mcp_servers is not a table")
    return servers


def _plain_server(command: str) -> bool:
    # The CLI listing can omit per-tool approval rules. Never remove or
    # recreate a registration with user options, even on an explicit repair.
    try:
        table = _servers()[_SERVER]
    except (OSError, ValueError, KeyError):
        return False
    return isinstance(table, dict) and table == {"command": command, "args": ["chat", "mcp"]}


def _codex(
    binary: str, executable: Path, install: bool, *, repair: bool = False, uninstall: bool = False
) -> str:
    env = dict(os.environ)
    if env.get("CODEX_HOME"):
        # A relative one would name another place from the home directory.
        env["CODEX_HOME"] = str(_codex_home())

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [binary, "mcp", *args],
            cwd=Path.home(),
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
        )

    result = run("get", _SERVER, "--json")
    if result.returncode:
        if f"No MCP server named '{_SERVER}' found" not in result.stderr:
            return "unavailable"
        if uninstall:
            return "absent"
        if not install:
            return "missing"
    else:
        config = json.loads(result.stdout)
        transport = config.get("transport", {}) if isinstance(config, dict) else None
        if not isinstance(transport, dict):
            return "unavailable"
        command = transport.get("command")
        if not (
            config.get("enabled")
            and isinstance(command, str)
            and Path(command).is_absolute()
            and Path(command).name in ("afriend", "afriend.exe")
            and transport.get("args") == ["chat", "mcp"]
            and not config.get("disabled_tools")
            and (config.get("enabled_tools") is None or "afriend_chat" in config["enabled_tools"])
        ):
            return "conflict"
        if command == str(executable) and not uninstall:
            return "ready"
        if not _plain_server(command):
            return "conflict"
        if uninstall:
            return "removed" if run("remove", _SERVER).returncode == 0 else "unavailable"
        if not repair:
            return "moved"
    added = run("add", _SERVER, "--", str(executable), "chat", "mcp")
    if added.returncode:
        return "unavailable"
    return "installed" if _codex(binary, executable, False) == "ready" else "unavailable"


def _directory(variable: str, default: Path) -> Path:
    # Hosts read a relative value from the directory they are started in.
    value = os.environ.get(variable)
    return Path(value).expanduser().absolute() if value else default


def _resolved(path: Path) -> Path:
    """The canonical spelling of a place the user keeps their configuration.

    A host's directory is often a link into a dotfiles checkout, or its home
    is. Everything setup writes below it is still walked without following a
    link. A path that cannot be resolved is left for that walk to refuse.
    """
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return path


def _plugins(hosts: list[str]) -> dict[str, str]:
    selected = [
        h
        for h in skillsync.HOSTS
        if h.name in hosts and h.name in ("codex", "kimi", "claude", "agy")
    ]
    if not selected:
        return {}
    _, statuses = skillsync.survey(os.environ, selected)
    return {
        h.host: (
            "unavailable" if h.problem else "update plugin" if skillsync.behind([h]) else "plugin"
        )
        for h in statuses
        # A disabled or half-copied Antigravity plugin supplies no chat skill.
        if h.problem or (h.installed and not h.facts.get("no_chat"))
    }


def _roots() -> dict[str, Path]:
    home = Path.home()
    roots = {
        "pi": _directory("PI_CODING_AGENT_DIR", home / ".pi/agent"),
        "omp": omp_source_home(os.environ),
        "opencode": _directory("XDG_CONFIG_HOME", home / ".config") / "opencode",
        "agy": home / ".gemini/config",
        "codex": _codex_home(),
        "claude": _directory("CLAUDE_CONFIG_DIR", home / ".claude"),
        "kimi": _directory("KIMI_CODE_HOME", home / ".kimi-code"),
    }
    return {host: _resolved(path) for host, path in roots.items()}


def _targets(executable: Path) -> dict[str, list[tuple[Path, bytes]]]:
    skill = (_ASSETS / "entrypoints/chat/SKILL.md").read_bytes()
    roots = _roots()
    files = {host: [(path / "skills/chat/SKILL.md", skill)] for host, path in roots.items()}
    for host in ("pi", "omp"):
        files[host].insert(0, (roots[host] / "extensions/afriend.ts", render(host, executable)))
    files["opencode"].insert(
        0, (roots["opencode"] / "plugins/afriend/index.ts", render("opencode", executable))
    )
    return files


def _skill_link(path: Path, content: bytes) -> str | None:
    if path.name != "SKILL.md" or not path.parent.is_symlink():
        return None
    # Never follow links to write. A matching skill linked by skills update
    # already supplies everything this host needs.
    target = path.resolve(strict=True)
    data = secure_read_bytes(target, root=Path(target.anchor), max_bytes=128 * 1024)
    return "external" if data == content else "conflict"


def setup(
    hosts: list[str] | None, install: bool, *, repair: bool = False, uninstall: bool = False
) -> Fields:
    executable = Path(sys.argv[0]).absolute()
    if os.name == "nt" and executable.name == "afriend" and not executable.is_file():
        executable = executable.with_suffix(".exe")
    if executable.name not in ("afriend", "afriend.exe") or not executable.is_file():
        raise ChatError("unavailable", "Run setup using the installed afriend executable.")
    install = install or repair
    files = _targets(executable)
    selected = list(dict.fromkeys(hosts if hosts is not None else NOTICE_HOSTS))
    binaries = {host: safe_which(host) for host in selected}
    plugins = {} if uninstall else _plugins([h for h in selected if binaries[h]])
    rows: list[Fields] = []
    for host, binary in binaries.items():
        if not binary and not uninstall:
            rows.append(dict(host=host, target=host, status="off PATH"))
            continue
        if host == "codex":
            try:
                if binary:
                    status = _codex(binary, executable, install, repair=repair, uninstall=uninstall)
                else:
                    # Only Codex edits its configuration. Without it, report
                    # a registration that stays behind, not a missing CLI.
                    status = "left behind" if _SERVER in _servers() else "absent"
            except (OSError, ValueError, subprocess.TimeoutExpired):
                status = "unavailable"
            row = dict(host=host, target="MCP · " + _SERVER, status=status)
            if status == "left behind":
                row["config"] = str(_codex_home() / "config.toml")
            rows.append(row)
        for path, content in files[host]:
            if path.name == "SKILL.md" and host in plugins and not path.parent.exists():
                rows.append(dict(host=host, target="afriend plugin", status=plugins[host]))
                continue
            # Their listening tool needs POSIX pipes. oh-my-pi's has only notices.
            listens = path.suffix == ".ts" and host != "omp"
            if listens and os.name != "posix" and not uninstall:
                rows.append(dict(host=host, target=str(path), status="unsupported"))
                continue
            try:
                status = _skill_link(path, content) or _file(
                    path, content, install, uninstall=uninstall
                )
            except (OSError, RuntimeError):
                status = "unavailable"
            rows.append(dict(host=host, target=str(path), status=status))
        if host in turnhook.HOSTS:
            path = turnhook.path(host, _roots()[host])
            try:
                wants = [] if uninstall else turnhook.events(host, binary)
                status = turnhook.apply(
                    host, path, executable, install, uninstall=uninstall, wants=wants
                )
            except (OSError, RuntimeError):
                status = "unavailable"
            rows.append(dict(host=host, target=f"unread mail hooks · {path}", status=status))
    return dict(receivers=rows, install=install, uninstall=uninstall, repair=repair)
