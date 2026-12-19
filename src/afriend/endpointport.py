"""The TCP port a friend's own configuration points its model endpoint at.

egresshint names a refused port only when the friend's error prints one, and
the CLIs most often pointed at a self-hosted endpoint print none: under the
real Landlock launcher, with the endpoint on a port outside the allowlist,

* opencode 2.5.1 writes `{"type":"provider.transport","message":"EACCES: Was
  there a typo in the url or port?"}` on stdout, on every retry and at the end;
* kimi 2.5.0 writes `turn.step.retrying` events whose `error_name` is
  `APIConnectionError` ("Connection error.") on stdout, retrying ten times;
* codex prints `Connection failed: error sending request` (egresshint).

The port is still knowable: it is in the same configuration the friend read.
This module reads it -- the provider the friend's model resolves to, and that
provider's base URL -- from the files afriend itself seeds the friend's private
home from, so it is the endpoint the friend actually dialled.

**Advice only**, like egresshint: a port found here becomes a suggestion in the
report and never widens anything. Every reader is best-effort and returns ()
on a file it cannot read or a shape it does not expect.
"""

from collections.abc import Mapping
import json
from pathlib import Path
import re
import tomllib
from typing import Any
from urllib.parse import urlsplit

_SCHEME_PORTS = {"http": 80, "https": 443}
# Errors that say a connection failed without naming a port. Matched only for
# a friend whose network was filtered and which failed; see module docstring.
CONNECTION_FAILED = re.compile(
    r"EACCES: Was there a typo in the url or port\?"
    r"|\"error_name\":\s*\"APIConnectionError\""
    r"|\bConnection failed: error sending request\b"
)
SCAN_CHARS = 64 * 1024


def connection_failed(*texts: str | None) -> bool:
    """Whether a friend's output says a connection failed (port or not)."""
    return any(text and CONNECTION_FAILED.search(text[-SCAN_CHARS:]) for text in texts)


def url_port(url: object) -> int | None:
    if not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        return None
    if port is None:
        port = _SCHEME_PORTS.get(parts.scheme.lower())
    return port if port is not None and 1 <= port <= 65535 else None


def _get(data: object, *keys: str) -> object:
    for key in keys:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def _toml(path: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return {}


def kimi_port(model: str | None, environ: Mapping[str, str]) -> int | None:
    """kimi: `models.<model>.provider` -> `providers.<provider>.base_url`."""
    from . import kimihome

    config = _toml(kimihome.source_home(dict(environ)) / "config.toml")
    key = model or _get(config, "default_model")
    if not isinstance(key, str):
        return None
    provider = _get(config, "models", key, "provider")
    if not isinstance(provider, str):
        return None
    return url_port(_get(config, "providers", provider, "base_url"))


def opencode_port(model: str | None, environ: Mapping[str, str]) -> int | None:
    """opencode: `provider/model` -> `provider.<provider>.options.baseURL`."""
    from . import opencodehome

    try:
        config = opencodehome.seed_config(environ)
    except (OSError, ValueError):
        return None
    chosen = model or _get(config, "model")
    if not isinstance(chosen, str) or "/" not in chosen:
        return None
    provider = chosen.split("/", 1)[0]
    return url_port(_get(config, "provider", provider, "options", "baseURL"))


def codex_port(model: str | None, environ: Mapping[str, str]) -> int | None:
    """codex: `model_provider` -> `model_providers.<provider>.base_url`."""
    del model  # codex picks its provider by name, not from the model
    from .cli_homes import codex_source_home

    config = _toml(codex_source_home(environ) / "config.toml")
    provider = _get(config, "model_provider")
    if not isinstance(provider, str):
        return None
    return url_port(_get(config, "model_providers", provider, "base_url"))


_READERS = {"kimi": kimi_port, "opencode": opencode_port, "codex": codex_port}


def configured_port(cli: str, model: str | None, environ: Mapping[str, str]) -> int | None:
    """The port of the endpoint `cli` is configured to call, or None."""
    reader = _READERS.get(cli)
    if reader is None:
        return None
    try:
        return reader(model, environ)
    except (OSError, ValueError, RecursionError, json.JSONDecodeError):
        return None
