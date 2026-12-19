"""What models a provider says it offers.

Asked of the installed CLI, never inferred. A model list that afriend made up
would be worse than none: it would be quoted back at an operator choosing a
replacement for a provider that just ran out of quota, and a name the CLI
does not accept fails at dispatch rather than here.

A CLI that has no such command is reported as having none. codex is that
case today.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import subprocess

from . import childenv, execresolve
from .adapters import Adapter
from .errors import UsageError

# Long enough for a CLI that fetches its catalogue over the network (agy
# does), short enough that a hung provider does not hold up the answer.
MODELS_TIMEOUT_S = 30
MAX_MODELS = 500


@dataclass(frozen=True)
class ProviderModels:
    """What one provider answered, including "it cannot be asked"."""

    provider: str
    supported: bool
    models: tuple[str, ...] = ()
    error: str | None = None


def _parse_json(text: str) -> tuple[str, ...]:
    try:
        payload = json.loads(text)
    except ValueError:
        return ()
    if isinstance(payload, dict):
        items = payload.get("models")
    elif isinstance(payload, list):
        items = payload
    else:
        return ()
    if not isinstance(items, list):
        return ()
    found: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        selector = item.get("selector")
        if isinstance(selector, str) and selector.strip():
            candidate = selector.strip()
        else:
            provider = item.get("provider")
            model_id = item.get("id")
            if (
                not isinstance(provider, str)
                or not provider.strip()
                or not isinstance(model_id, str)
                or not model_id.strip()
            ):
                continue
            candidate = f"{provider.strip()}/{model_id.strip()}"
        if any(char.isspace() for char in candidate):
            continue
        if candidate not in found:
            found.append(candidate)
        if len(found) >= MAX_MODELS:
            break
    return tuple(found)


def _parse(text: str, models_format: str) -> tuple[str, ...]:
    if models_format == "json":
        return _parse_json(text)
    found: list[str] = []
    columns_started = False
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        if models_format == "columns":
            # Pi prints prose (and exits successfully) when no models are
            # available. Only consume complete rows after its table header.
            parts = line.split()
            if parts == ["provider", "model", "context", "max-out", "thinking", "images"]:
                columns_started = True
                continue
            if (
                not columns_started
                or len(parts) != 6
                or parts[4] not in {"yes", "no"}
                or parts[5] not in {"yes", "no"}
            ):
                continue
            # Provider is part of the selectable identity. Model IDs may
            # themselves contain slashes; preserve the entire ID unchanged.
            candidate = f"{parts[0]}/{parts[1]}"
        elif models_format == "tsv":
            # No tab means the CLI is talking to the operator, not listing.
            if "\t" not in line:
                continue
            candidate = line.split("\t", 1)[0].strip()
        else:
            candidate = line
        # A model id is one token. Anything with whitespace inside it is
        # prose that happened to reach this far.
        if not candidate or any(char.isspace() for char in candidate):
            continue
        if candidate not in found:
            found.append(candidate)
        if len(found) >= MAX_MODELS:
            break
    return tuple(found)


def list_models(adapter: Adapter, *, timeout_s: int = MODELS_TIMEOUT_S) -> ProviderModels:
    """Ask one provider for its models, or report why it cannot be asked."""
    if not adapter.models_argv:
        return ProviderModels(adapter.name, supported=False)
    if not adapter.binary:
        # ollama is the HTTP transport and declares no binary. Declaring
        # models_argv for it would exec the empty string.
        return ProviderModels(
            adapter.name, supported=True, error="this provider has no executable to ask"
        )
    argv = [adapter.binary, *adapter.models_argv]
    try:
        executable = execresolve.safe_which(adapter.binary)
        if executable is None:
            raise FileNotFoundError(adapter.binary)
        # CreateProcess must never search again for a bare provider name.
        # PATH entries may themselves be relative, so anchor an accepted
        # match before handing it to the subprocess boundary.
        argv[0] = str(Path(executable).absolute())
        completed = subprocess.run(
            argv,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
            # The same filtered environment every dispatched friend gets. This
            # used to inherit the parent's whole environment, so a listing --
            # a convenience command -- handed a provider CLI every variable
            # that adapter's `env.pass` deliberately withholds from it during
            # a review, and the run record's withheld list was silent about
            # it because no run was involved.
            env=childenv.build(adapter.env_pass),
            # And no terminal. An inherited stdin lets a CLI that decides to
            # prompt block for the full timeout, or swallow keystrokes meant
            # for afriend.
            stdin=subprocess.DEVNULL,
        )
    except FileNotFoundError:
        return ProviderModels(adapter.name, supported=True, error="executable is not installed")
    except subprocess.TimeoutExpired:
        return ProviderModels(
            adapter.name, supported=True, error=f"listing timed out after {timeout_s}s"
        )
    except OSError as exc:
        return ProviderModels(adapter.name, supported=True, error=f"cannot run {argv[0]}: {exc}")
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip().splitlines()
        reason = detail[-1] if detail else f"exit {completed.returncode}"
        return ProviderModels(adapter.name, supported=True, error=reason[:200])
    models = _parse(completed.stdout, adapter.models_format)
    if not models:
        return ProviderModels(
            adapter.name, supported=True, error="listing produced no recognizable model ids"
        )
    return ProviderModels(adapter.name, supported=True, models=models)


def resolve_provider(registry: dict[str, Adapter], name: str) -> Adapter:
    adapter = registry.get(name)
    if adapter is None:
        known = ", ".join(sorted(registry)) or "none"
        raise UsageError(f"unknown provider {name!r}; known providers: {known}")
    return adapter
