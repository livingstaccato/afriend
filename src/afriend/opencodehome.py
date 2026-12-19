"""A private, tool-free OpenCode configuration for one friend launch.

Measured against installed opencode 2.5.1 (see adapters/opencode.toml for the
canary runs): `OPENCODE_CONFIG_DIR` REPLACES the global configuration
directory rather than adding to it, `OPENCODE_DISABLE_PROJECT_CONFIG=1` drops
every `opencode.json` and `.opencode/` found from the working directory up,
and `OPENCODE_DISABLE_CLAUDE_CODE=1` drops the Claude Code skills and prompt
files opencode otherwise imports. `OPENCODE_CONFIG` and
`OPENCODE_CONFIG_CONTENT` ADD a layer on top, so both are withheld.

With all of that applied, a canary MCP server, plugin and custom tool placed
in the user configuration directory and in the reviewed repository were not
started; without it, every one of them was.

So the friend gets a fresh directory holding one `opencode.json` that carries
only what selects its provider and model -- copied out of the operator's own
configuration, never out of the repository -- and none of the operator's MCP
servers, plugins, agents, commands or tools. `{file:...}` references are
resolved here, on the operator's side, so the sandbox needs no grant on the
operator's configuration directory (which also holds MCP bearer tokens).
"""

from collections.abc import Mapping
import json
import os
from pathlib import Path
import re
from typing import Any

from . import kimihome

# What selects the provider, the model and its credentials. Everything else
# in an opencode configuration -- `mcp`, `plugin`, `agent`, `command`,
# `tools`, `permission`, `instructions` -- is left behind.
SEED_KEYS = (
    "$schema",
    "provider",
    "providers",
    "model",
    "small_model",
    "enabled_providers",
    "disabled_providers",
)
# Global configuration file names, in the order opencode merges them. 2.5.1
# reads the last two; older releases also read config.json.
CONFIG_NAMES = ("config.json", "opencode.json", "opencode.jsonc")
# The isolation itself. Values are fixed: an operator who wants their own
# tools in a friend grants it with --allow-external-tools instead.
ISOLATION_ENV = {
    "OPENCODE_DISABLE_PROJECT_CONFIG": "1",
    "OPENCODE_DISABLE_CLAUDE_CODE": "1",
}
# Each of these adds a configuration layer the private directory cannot see.
WITHHELD_ENV = ("OPENCODE_CONFIG", "OPENCODE_CONFIG_CONTENT")
DIR_NAME = "opencode-config"

_FILE_REF = re.compile(r"\{file:([^}]+)\}")


def source_dir(environ: Mapping[str, str]) -> Path:
    """The operator's global opencode configuration directory."""
    configured = environ.get("OPENCODE_CONFIG_DIR")
    if configured:
        return Path(configured).expanduser().absolute()
    xdg = environ.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return (base / "opencode").absolute()


def strip_jsonc(text: str) -> str:
    """Remove `//` and `/* */` comments and trailing commas outside strings."""
    out: list[str] = []
    i, n = 0, len(text)
    in_string = False
    while i < n:
        ch = text[i]
        if in_string:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
        elif text.startswith("//", i):
            end = text.find("\n", i)
            i = n if end == -1 else end
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            i = n if end == -1 else end + 2
        else:
            out.append(ch)
            i += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def _load(path: Path) -> dict[str, Any]:
    data = json.loads(strip_jsonc(path.read_text(encoding="utf-8")))
    if not isinstance(data, dict):
        raise ValueError(f"{path}: opencode configuration is not a JSON object")
    return data


def _merge(base: dict[str, Any], layer: Mapping[str, Any]) -> None:
    for key, value in layer.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            _merge(base[key], value)
        else:
            base[key] = value


def _resolve_files(value: Any, origin: Path) -> Any:
    """Inline `{file:...}` references the way opencode would, relative to `origin`."""
    if isinstance(value, dict):
        return {key: _resolve_files(item, origin) for key, item in value.items()}
    if isinstance(value, list):
        return [_resolve_files(item, origin) for item in value]
    if not isinstance(value, str):
        return value

    def substitute(match: re.Match[str]) -> str:
        raw = match.group(1)
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = origin / path
        return path.read_text(encoding="utf-8").strip()

    return _FILE_REF.sub(substitute, value)


def seed_config(environ: Mapping[str, str]) -> dict[str, Any]:
    """The provider/model subset of the operator's opencode configuration."""
    layers: list[tuple[dict[str, Any], Path]] = []
    directory = source_dir(environ)
    for name in CONFIG_NAMES:
        path = directory / name
        if path.is_file():
            layers.append((_load(path), path.parent))
    explicit = environ.get("OPENCODE_CONFIG")
    if explicit:
        path = Path(explicit).expanduser().absolute()
        if path.is_file():
            layers.append((_load(path), path.parent))
    inline = environ.get("OPENCODE_CONFIG_CONTENT")
    if inline:
        data = json.loads(strip_jsonc(inline))
        if isinstance(data, dict):
            layers.append((data, Path.cwd()))
    seeded: dict[str, Any] = {}
    for data, origin in layers:
        subset = {key: data[key] for key in SEED_KEYS if key in data}
        _merge(seeded, _resolve_files(subset, origin))
    return seeded


def private_dir(private_root: Path, environ: Mapping[str, str]) -> Path:
    """Write `<private_root>/opencode-config/opencode.json` and return its directory."""
    directory = private_root / DIR_NAME
    if directory.exists() or directory.is_symlink():
        kimihome.remove(directory)
    private_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    directory.mkdir(mode=0o700)
    try:
        payload = json.dumps(seed_config(environ), indent=2, sort_keys=True)
        target = directory / "opencode.json"
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
    except BaseException:
        kimihome.remove(directory)
        raise
    return directory
