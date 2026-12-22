"""User-level enabled/model/port defaults for provider adapters.

`ports` (per provider) and `default_ports` (every provider) are extra
outbound TCP ports an OS-confined friend may connect to -- see netpolicy.
They live here, under `$XDG_CONFIG_HOME/afriend`, and nowhere else: the
repository under review must never be able to widen a friend's egress.

`allow_external_tools` (per provider, never for every provider at once) is
the operator's standing grant of that provider's own MCP servers, plugins and
tools -- what `run --allow-external-tools=NAME` grants for one run. It lives
here for the same reason: neither the reviewed repository nor a host agent
can write it.

`max_tokens` (per provider) is a per-run dispatch cutoff for that provider,
one total shared by all of its friends: no new call once it is reached, but
calls already running finish, so actual spend can exceed it; and `run_max_tokens` is every run's `--max-tokens` unless a
flag or the profile sets one (see tokenbudget). Here for the same reason
again: a repository under review must not be able to lift a spending limit.
"""

from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path

from . import configstore, netpolicy
from .errors import UsageError
from .jsonio import load_json_object
from .trust import MODEL_RE

CONFIG_VERSION = 1
_TOP_LEVEL_KEYS = frozenset({"version", "providers"})
_OPTIONAL_TOP_LEVEL_KEYS = frozenset({"default_ports", "run_max_tokens"})
_PROVIDER_KEYS = frozenset({"enabled", "model", "ports", "allow_external_tools", "max_tokens"})
# The largest integer JSON consumers read exactly.
_MAX_TOKENS_VALUE = 2**53 - 1
_NO_VALUE = object()
MAX_PROVIDER_CONFIG_BYTES = 256 * 1024


@dataclass(frozen=True)
class ProviderSetting:
    enabled: bool = True
    model: str | None = None
    ports: tuple[int, ...] | None = None
    allow_external_tools: bool = False
    max_tokens: int | None = None


@dataclass(frozen=True)
class ProviderPolicy:
    providers: dict[str, ProviderSetting]
    default_ports: tuple[int, ...] = ()
    run_max_tokens: int | None = None

    def token_caps(self) -> dict[str, int]:
        """Provider -> its token cap (shared by its friends), for every provider with one."""
        return {name: s.max_tokens for name, s in sorted(self.providers.items()) if s.max_tokens}

    def net_ports(self) -> tuple[tuple[str, tuple[int, ...]], ...]:
        """(provider-or-"*", ports) pairs, the shape AuthorityPolicy carries."""
        pairs: list[tuple[str, tuple[int, ...]]] = []
        if self.default_ports:
            pairs.append(("*", self.default_ports))
        pairs += [(name, s.ports) for name, s in sorted(self.providers.items()) if s.ports]
        return tuple(pairs)

    def setting(self, name: str) -> ProviderSetting:
        return self.providers.get(name, ProviderSetting())

    def external_tool_grants(self) -> tuple[str, ...]:
        """Providers the operator granted external tools to, standing."""
        return tuple(name for name, s in sorted(self.providers.items()) if s.allow_external_tools)


def config_path(env: Mapping[str, str] | None = None) -> Path:
    return configstore.user_config_dir(env) / "config.json"


def _invalid(path: Path, field: str, detail: str, *, got: object = _NO_VALUE) -> UsageError:
    suffix = "" if got is _NO_VALUE else f"; got {got!r}"
    return UsageError(f"{path}: {field}: {detail}{suffix}")


def _validate_model(path: Path, field: str, model: object) -> str | None:
    if model is None:
        return None
    if not isinstance(model, str) or MODEL_RE.fullmatch(model) is None:
        raise _invalid(
            path,
            field,
            f"must be null or match {MODEL_RE.pattern!r}",
            got=model,
        )
    return model


def _validate_ports(path: Path, field: str, ports: object) -> tuple[int, ...] | None:
    if ports is None:
        return None
    if not isinstance(ports, list) or not ports:
        raise _invalid(path, field, "must be null or a nonempty list of ports", got=ports)
    if any(isinstance(port, bool) or not isinstance(port, int) for port in ports):
        raise _invalid(path, field, "ports must be integers from 1 to 65535", got=ports)
    return netpolicy.normalize_ports(ports, source=f"{path}: {field}")


def _validate_tokens(path: Path, field: str, value: object) -> int | None:
    if value is None:
        return None
    if type(value) is not int or not 0 < value <= _MAX_TOKENS_VALUE:
        raise _invalid(path, field, "must be null or a positive integer", got=value)
    return value


def load(known: Iterable[str], env: Mapping[str, str] | None = None) -> ProviderPolicy:
    known_names = set(known)
    path = config_path(env)
    defaults = {name: ProviderSetting() for name in sorted(known_names)}
    # One bounded-read / decode / parse / node-count / is-a-dict pipeline,
    # in jsonio, rather than a hand-rolled copy here and a second one in
    # sessionconfig. Two copies of a security-relevant read path meant a
    # future hardening of jsonio -- a new symlink check, a tighter node
    # bound -- would silently miss both config loaders. The messages jsonio
    # raises differ in wording from the ones this block used to build.
    try:
        data = load_json_object(
            path,
            label="provider configuration",
            max_bytes=MAX_PROVIDER_CONFIG_BYTES,
        )
    except FileNotFoundError:
        return ProviderPolicy(defaults)
    except UsageError:
        raise
    except OSError as exc:
        raise UsageError(f"{path}: cannot read configuration: {exc}") from exc
    if not _TOP_LEVEL_KEYS <= set(data) <= _TOP_LEVEL_KEYS | _OPTIONAL_TOP_LEVEL_KEYS:
        raise _invalid(
            path,
            "top-level keys",
            f"must be exactly {sorted(_TOP_LEVEL_KEYS)}, optionally with "
            f"{sorted(_OPTIONAL_TOP_LEVEL_KEYS)}",
            got=sorted(data),
        )
    version = data["version"]
    if isinstance(version, bool) or not isinstance(version, int) or version != CONFIG_VERSION:
        raise _invalid(path, "version", f"must be {CONFIG_VERSION}", got=version)
    raw_providers = data["providers"]
    if not isinstance(raw_providers, dict):
        raise _invalid(path, "providers", "must be an object", got=raw_providers)

    settings = defaults
    for name, raw_setting in raw_providers.items():
        field = f"providers.{name}"
        if name not in known_names:
            raise _invalid(path, field, "unknown provider", got=name)
        if not isinstance(raw_setting, dict):
            raise _invalid(path, field, "must be an object", got=raw_setting)
        unexpected = set(raw_setting) - _PROVIDER_KEYS
        if unexpected:
            key = sorted(unexpected)[0]
            raise _invalid(
                path, f"{field}.{key}", "unexpected provider keys", got=sorted(unexpected)
            )
        enabled = raw_setting.get("enabled", True)
        if not isinstance(enabled, bool):
            raise _invalid(path, f"{field}.enabled", "must be a boolean", got=enabled)
        model = _validate_model(path, f"{field}.model", raw_setting.get("model"))
        ports = _validate_ports(path, f"{field}.ports", raw_setting.get("ports"))
        grant = raw_setting.get("allow_external_tools", False)
        if not isinstance(grant, bool):
            raise _invalid(path, f"{field}.allow_external_tools", "must be a boolean", got=grant)
        settings[name] = ProviderSetting(
            enabled=enabled,
            model=model,
            ports=ports,
            allow_external_tools=grant,
            max_tokens=_validate_tokens(path, f"{field}.max_tokens", raw_setting.get("max_tokens")),
        )
    default_ports = _validate_ports(path, "default_ports", data.get("default_ports"))
    run_tokens = _validate_tokens(path, "run_max_tokens", data.get("run_max_tokens"))
    return ProviderPolicy(settings, default_ports or (), run_tokens)


def setting_payload(setting: ProviderSetting) -> dict[str, object]:
    payload: dict[str, object] = {"enabled": setting.enabled, "model": setting.model}
    if setting.ports is not None:
        payload["ports"] = list(setting.ports)
    if setting.allow_external_tools:
        payload["allow_external_tools"] = True
    if setting.max_tokens is not None:
        payload["max_tokens"] = setting.max_tokens
    return payload


def _payload(policy: ProviderPolicy) -> dict[str, object]:
    payload: dict[str, object] = {
        "version": CONFIG_VERSION,
        "providers": {
            name: setting_payload(setting) for name, setting in sorted(policy.providers.items())
        },
    }
    if policy.default_ports:
        payload["default_ports"] = list(policy.default_ports)
    if policy.run_max_tokens is not None:
        payload["run_max_tokens"] = policy.run_max_tokens
    return payload


def _write_locked(policy: ProviderPolicy, env: Mapping[str, str] | None = None) -> None:
    configstore.atomic_write_json(config_path(env), _payload(policy), label="configuration")


@contextmanager
def _update_lock(env: Mapping[str, str] | None = None) -> Iterator[None]:
    with configstore.config_lock(config_path(env), label="provider configuration"):
        yield


def _known_provider(name: str, known: set[str], path: Path) -> None:
    if name not in known:
        raise _invalid(path, "provider", f"must be one of {sorted(known)}", got=name)


def set_enabled(
    name: str,
    enabled: bool,
    *,
    known: Iterable[str],
    env: Mapping[str, str] | None = None,
) -> None:
    known_names = set(known)
    path = config_path(env)
    _known_provider(name, known_names, path)
    if not isinstance(enabled, bool):
        raise _invalid(path, f"providers.{name}.enabled", "must be a boolean", got=enabled)
    with _update_lock(env):
        policy = load(known_names, env)
        settings = dict(policy.providers)
        settings[name] = replace(policy.setting(name), enabled=enabled)
        _write_locked(replace(policy, providers=settings), env)


def set_model(
    name: str,
    model: str | None,
    *,
    known: Iterable[str],
    env: Mapping[str, str] | None = None,
) -> None:
    known_names = set(known)
    path = config_path(env)
    _known_provider(name, known_names, path)
    validated = _validate_model(path, f"providers.{name}.model", model)
    with _update_lock(env):
        policy = load(known_names, env)
        settings = dict(policy.providers)
        settings[name] = replace(policy.setting(name), model=validated)
        _write_locked(replace(policy, providers=settings), env)


def set_ports(
    name: str | None,
    ports: Iterable[int] | None,
    *,
    known: Iterable[str],
    env: Mapping[str, str] | None = None,
) -> None:
    """Set (or, with None, clear) extra ports for one provider, or for all
    providers when `name` is None."""
    known_names = set(known)
    path = config_path(env)
    if name is not None:
        _known_provider(name, known_names, path)
    field = "default_ports" if name is None else f"providers.{name}.ports"
    validated = None if ports is None else _validate_ports(path, field, list(ports))
    with _update_lock(env):
        policy = load(known_names, env)
        if name is None:
            _write_locked(replace(policy, default_ports=validated or ()), env)
            return
        settings = dict(policy.providers)
        settings[name] = replace(policy.setting(name), ports=validated)
        _write_locked(replace(policy, providers=settings), env)


def set_external_tools(
    name: str,
    allowed: bool,
    *,
    known: Iterable[str],
    env: Mapping[str, str] | None = None,
) -> None:
    """Record or withdraw the operator's standing external-tool grant for `name`."""
    known_names = set(known)
    path = config_path(env)
    _known_provider(name, known_names, path)
    with _update_lock(env):
        policy = load(known_names, env)
        settings = dict(policy.providers)
        settings[name] = replace(policy.setting(name), allow_external_tools=allowed)
        _write_locked(replace(policy, providers=settings), env)


def set_max_tokens(
    name: str | None,
    tokens: int | None,
    *,
    known: Iterable[str],
    env: Mapping[str, str] | None = None,
) -> None:
    """Set (or, with None, clear) one provider's token cap (shared by its friends), or with
    `name` None the run default `run_max_tokens`."""
    known_names = set(known)
    path = config_path(env)
    if name is not None:
        _known_provider(name, known_names, path)
    field = "run_max_tokens" if name is None else f"providers.{name}.max_tokens"
    validated = _validate_tokens(path, field, tokens)
    with _update_lock(env):
        policy = load(known_names, env)
        if name is None:
            _write_locked(replace(policy, run_max_tokens=validated), env)
            return
        settings = dict(policy.providers)
        settings[name] = replace(policy.setting(name), max_tokens=validated)
        _write_locked(replace(policy, providers=settings), env)
