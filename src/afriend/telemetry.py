"""Optional `provide-telemetry` instrumentation with zero-dependency no-op fallback.

Base `afriend` stays stdlib-only (`dependencies = []`). When the optional
`provide-telemetry` package (`afriend[telemetry]`) is installed AND telemetry
is opted in via environment variables (`AFRIEND_TELEMETRY=1`,
`PROVIDE_TELEMETRY_*`, or `OTEL_EXPORTER_OTLP_*`), this module emits structured
DA(R)S events, distributed spans, and metrics for runs, rounds, friend
dispatches (runtime, response bytes, confinement, retries, token usage), and
local chat operations.

Every hook is best-effort and never raises: telemetry cannot abort or corrupt
a review or `--json` stdout output.
"""

from __future__ import annotations

import base64
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
import importlib
import os
import threading
from typing import Any

from . import __version__

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_FALSY = frozenset({"0", "false", "no", "off"})
_ENV_PREFIXES = ("PROVIDE_TELEMETRY_", "PROVIDE_OTLP_", "OTEL_EXPORTER_OTLP_", "OPENOBSERVE_URL")
_PUBLIC_LENSES = frozenset(
    {"ops", "security", "testability", "spec-vs-reality", "assumptions", "scope"}
)
_CUSTOM_LENS_LABEL = "configured"

_lock = threading.Lock()
_backend: Any | None = None
_active: bool = False
_instruments: dict[str, Any] = {}


def is_requested(env: Mapping[str, str] | None = None) -> bool:
    """Return True when the operator opted in to telemetry via environment."""
    source = os.environ if env is None else env
    explicit = source.get("AFRIEND_TELEMETRY", "").strip().lower()
    if explicit in _FALSY:
        return False
    if explicit in _TRUTHY:
        return True
    return any(
        bool(value.strip())
        for key, value in source.items()
        if any(key.startswith(prefix) for prefix in _ENV_PREFIXES)
    )


def _load_backend() -> Any | None:
    try:
        return importlib.import_module("provide.telemetry")
    except Exception:
        return None


def safe_lens(lens: str) -> str:
    """Bound lens cardinality and prevent leaking free-text prompts/secrets."""
    return lens if lens in _PUBLIC_LENSES else _CUSTOM_LENS_LABEL


def status(env: Mapping[str, str] | None = None) -> dict[str, object]:
    """Read-only snapshot of telemetry installation and activation state."""
    mod = _backend if _backend is not None else _load_backend()
    return {
        "installed": mod is not None,
        "requested": is_requested(env),
        "active": _active,
        "version": getattr(mod, "__version__", None) if mod is not None else None,
    }


def summary_line(env: Mapping[str, str] | None = None) -> str:
    """Single-line human summary for `afriend doctor`."""
    snap = status(env)
    if not snap["installed"]:
        return "telemetry: not installed (optional; install with afriend[telemetry])"
    version = f" {snap['version']}" if snap["version"] else ""
    if snap["active"]:
        return f"telemetry: provide-telemetry{version} active"
    if snap["requested"]:
        return f"telemetry: provide-telemetry{version} installed (requested via env)"
    return (
        f"telemetry: provide-telemetry{version} installed (off; set AFRIEND_TELEMETRY=1 to enable)"
    )


def is_active() -> bool:
    return _active and _backend is not None


def _apply_openobserve_defaults(merged: dict[str, str]) -> None:
    """Bridge OPENOBSERVE_URL (+ optional USER/PASSWORD/ORG/STREAM) to OTLP env vars
    when OTEL_EXPORTER_OTLP_ENDPOINT is not already set."""
    oo_url = merged.get("OPENOBSERVE_URL", "").strip().rstrip("/")
    if not oo_url or merged.get("OTEL_EXPORTER_OTLP_ENDPOINT", "").strip():
        return
    org = merged.get("OPENOBSERVE_ORG", "default").strip() or "default"
    endpoint = oo_url if "/api/" in oo_url else f"{oo_url}/api/{org}"
    merged["OTEL_EXPORTER_OTLP_ENDPOINT"] = endpoint
    if not merged.get("OTEL_EXPORTER_OTLP_HEADERS", "").strip():
        headers: list[str] = []
        user = merged.get("OPENOBSERVE_USER", "")
        pw = merged.get("OPENOBSERVE_PASSWORD", "")
        if user and pw:
            token = base64.b64encode(f"{user}:{pw}".encode()).decode("ascii")
            headers.append(f"Authorization=Basic {token}")
        stream = merged.get("OPENOBSERVE_STREAM", "default").strip() or "default"
        headers.append(f"stream-name={stream}")
        merged["OTEL_EXPORTER_OTLP_HEADERS"] = ",".join(headers)


def init_from_env(env: Mapping[str, str] | None = None) -> bool:
    """Initialize `provide-telemetry` once when installed and requested."""
    global _backend, _active
    if not is_requested(env):
        return False
    with _lock:
        if _active and _backend is not None:
            return True
        mod = _load_backend()
        if mod is None:
            return False
        try:
            config_cls = getattr(mod, "TelemetryConfig", None)
            setup = getattr(mod, "setup_telemetry", None)
            if callable(setup):
                if config_cls is not None and hasattr(config_cls, "from_env"):
                    # Supply sensible defaults for service name/version without
                    # mutating global os.environ or dropping caller-supplied env.
                    merged = dict(os.environ if env is None else env)
                    _apply_openobserve_defaults(merged)
                    if not merged.get("PROVIDE_TELEMETRY_SERVICE_NAME"):
                        merged["PROVIDE_TELEMETRY_SERVICE_NAME"] = "afriend"
                    if not merged.get("PROVIDE_TELEMETRY_VERSION"):
                        merged["PROVIDE_TELEMETRY_VERSION"] = __version__
                    try:
                        cfg = config_cls.from_env(merged)
                    except TypeError:
                        cfg = config_cls.from_env()
                    setup(cfg)
                else:
                    setup()
            _backend = mod
            _active = True
            return True
        except Exception:
            _backend = None
            _active = False
            return False


def shutdown() -> None:
    """Flush and shut down telemetry if active; never raises."""
    global _active
    with _lock:
        mod = _backend
        was_active = _active
        _active = False
        _instruments.clear()
    if not was_active or mod is None:
        return
    for fn_name in ("flush_telemetry", "shutdown_telemetry"):
        fn = getattr(mod, fn_name, None)
        if callable(fn):
            with suppress(Exception):
                fn()


def reset_for_tests() -> None:
    """Clear module-level state between tests."""
    global _backend, _active
    with _lock:
        _backend = None
        _active = False
        _instruments.clear()


def _metric(kind: str, name: str, description: str, unit: str = "") -> Any | None:
    key = f"{kind}:{name}"
    with _lock:
        if not (_active and _backend is not None):
            return None
        cached = _instruments.get(key)
        if cached is not None:
            return cached
        factory = getattr(_backend, kind, None)
        if not callable(factory):
            return None
        try:
            inst = (
                factory(name, description=description, unit=unit)
                if unit
                else factory(name, description=description)
            )
            _instruments[key] = inst
            return inst
        except Exception:
            return None


def _metric_attrs(attrs: Mapping[str, Any]) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in attrs.items():
        if v is None:
            continue
        out[k] = ("true" if v else "false") if isinstance(v, bool) else str(v)
    return out


def _inc(name: str, amount: int | float, *, description: str, unit: str = "", **attrs: Any) -> None:
    inst = _metric("counter", name, description, unit)
    if inst is None:
        return
    clean = {k: v for k, v in attrs.items() if v is not None}
    try:
        if hasattr(inst, "inc"):
            inst.inc(amount, **clean)
        elif hasattr(inst, "add"):
            inst.add(amount, _metric_attrs(clean))
    except Exception:
        pass


def _observe(name: str, value: float, *, description: str, unit: str = "", **attrs: Any) -> None:
    inst = _metric("histogram", name, description, unit)
    if inst is None:
        return
    clean = {k: v for k, v in attrs.items() if v is not None}
    try:
        if hasattr(inst, "observe"):
            inst.observe(value, **clean)
        elif hasattr(inst, "record"):
            inst.record(value, _metric_attrs(clean))
    except Exception:
        pass


def emit_event(event_name: str, *, level: str = "info", **fields: Any) -> None:
    """Emit a structured DA(R)S event when telemetry is active."""
    if not is_active():
        return
    clean = {k: v for k, v in fields.items() if v is not None}
    try:
        get_logger = getattr(_backend, "get_logger", None)
        log = get_logger("afriend") if callable(get_logger) else getattr(_backend, "logger", None)
        if log is None:
            return
        method = getattr(log, level, None) or getattr(log, "info", None)
        if callable(method):
            method(event_name, **clean)
    except Exception:
        pass


@contextmanager
def trace_span(name: str, **attrs: Any) -> Iterator[Any]:
    """Open a `provide.telemetry.span` when active; no-op context otherwise."""
    if not is_active():
        yield None
        return
    span_fn = getattr(_backend, "span", None)
    if not callable(span_fn):
        yield None
        return
    clean = {k: v for k, v in attrs.items() if v is not None}
    cm: Any = None
    sp: Any = None
    entered = False
    try:
        cm = span_fn(name, **clean)
        sp = cm.__enter__()
        entered = True
    except Exception:
        cm = None
        sp = None
    if not entered:
        yield None
        return
    try:
        yield sp
    except BaseException as exc:
        with suppress(Exception):
            cm.__exit__(type(exc), exc, exc.__traceback__)
        raise
    else:
        with suppress(Exception):
            cm.__exit__(None, None, None)


def set_span_attrs(sp: Any, **attrs: Any) -> None:
    if sp is None or not is_active():
        return
    setter = getattr(_backend, "set_attrs", None)
    if not callable(setter):
        return
    clean = {k: v for k, v in attrs.items() if v is not None}
    if not clean:
        return
    with suppress(Exception):
        setter(sp, **clean)


def record_run_started(run_id: str, *, mode: str, profile: str, scope: str) -> None:
    emit_event("afriend.run.started", run_id=run_id, mode=mode, profile=profile, scope=scope)


def record_run_finished(
    run_id: str,
    *,
    mode: str,
    profile: str,
    status: str,
    next_action: str,
    duration_s: float,
) -> None:
    _inc(
        "afriend.runs.total",
        1,
        description="Total afriend review runs completed",
        mode=mode,
        profile=profile,
        status=status,
    )
    _observe(
        "afriend.run.duration_seconds",
        max(0.0, float(duration_s)),
        description="Wall-clock duration of an afriend review run",
        unit="s",
        mode=mode,
        profile=profile,
        status=status,
    )
    emit_event(
        "afriend.run.finished",
        run_id=run_id,
        mode=mode,
        profile=profile,
        status=status,
        next_action=next_action,
        duration_s=round(max(0.0, float(duration_s)), 3),
    )


def record_round_finished(
    run_id: str,
    *,
    round_no: int,
    kind: str,
    status: str,
) -> None:
    emit_event(
        "afriend.round.completed",
        run_id=run_id,
        round=round_no,
        kind=kind,
        status=status,
    )


def record_friend_dispatch(
    *,
    friend: str,
    provider: str,
    lens: str,
    model: str | None,
    transport: str,
    os_confined: bool,
    duration_s: float,
    exit_code: int | None,
    succeeded: bool,
    timed_out: bool,
    output_truncated: bool,
    response_bytes: int,
    stderr_bytes: int,
    failure_reason: str | None = None,
) -> None:
    state = "succeeded" if succeeded else ("timed_out" if timed_out else "failed")
    bounded_lens = safe_lens(lens)
    _inc(
        "afriend.friend.dispatches.total",
        1,
        description="Total friend invocations dispatched",
        provider=provider,
        lens=bounded_lens,
        status=state,
        transport=transport,
        os_confined=os_confined,
    )
    _observe(
        "afriend.friend.duration_seconds",
        max(0.0, float(duration_s)),
        description="Wall-clock runtime of one friend invocation",
        unit="s",
        provider=provider,
        lens=bounded_lens,
        status=state,
    )
    _observe(
        "afriend.friend.response_bytes",
        max(0.0, float(response_bytes)),
        description="Raw stdout bytes returned by one friend invocation",
        unit="By",
        provider=provider,
        status=state,
    )
    emit_event(
        "afriend.friend.dispatch.finished" if succeeded else "afriend.friend.dispatch.failed",
        level="info" if succeeded else "warning",
        friend=friend,
        provider=provider,
        lens=bounded_lens,
        model=model,
        transport=transport,
        os_confined=os_confined,
        duration_s=round(max(0.0, float(duration_s)), 3),
        exit_code=exit_code,
        status=state,
        timed_out=timed_out,
        output_truncated=output_truncated,
        response_bytes=response_bytes,
        stderr_bytes=stderr_bytes,
        has_failure=failure_reason is not None,
    )


def record_friend_usage(
    *,
    friend: str,
    provider: str,
    round_no: int,
    reported_model: str | None,
    usage: Mapping[str, object] | None,
) -> None:
    if not is_active():
        return
    token_fields: dict[str, int] = {}
    if isinstance(usage, Mapping):
        for key in ("input_tokens", "output_tokens", "cache_read_tokens", "reasoning_tokens"):
            val = usage.get(key)
            if isinstance(val, int) and val > 0:
                token_fields[key] = val
                _inc(
                    "afriend.friend.tokens.total",
                    val,
                    description="Tokens reported by review friends",
                    provider=provider,
                    kind=key.removesuffix("_tokens"),
                )
    if token_fields or reported_model:
        emit_event(
            "afriend.friend.usage.recorded",
            level="info",
            friend=friend,
            provider=provider,
            round=round_no,
            reported_model=reported_model,
            **token_fields,
        )


def record_chat_operation(
    *,
    operation: str,
    duration_s: float,
    succeeded: bool,
) -> None:
    state = "ok" if succeeded else "error"
    _inc(
        "afriend.chat.operations.total",
        1,
        description="Total local afriend chat operations",
        operation=operation,
        status=state,
    )
    _observe(
        "afriend.chat.duration_seconds",
        max(0.0, float(duration_s)),
        description="Duration of local afriend chat operations",
        unit="s",
        operation=operation,
        status=state,
    )
    emit_event(
        "afriend.chat.operation.finished" if succeeded else "afriend.chat.operation.failed",
        level="info" if succeeded else "warning",
        operation=operation,
        status=state,
        duration_s=round(max(0.0, float(duration_s)), 4),
    )
