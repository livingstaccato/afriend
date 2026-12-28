"""Optional `provide-telemetry` instrumentation with zero-dependency no-op fallback.

Base `afriend` stays stdlib-only (`dependencies = []`). When the optional
`provide-telemetry` package (`afriend[telemetry]`) is installed AND telemetry
is opted in via environment variables (`AFRIEND_TELEMETRY=1`,
`PROVIDE_TELEMETRY_*`, or `OTEL_EXPORTER_OTLP_*`), this module emits structured
DA(R)S events, distributed spans, and metrics for runs, rounds, friend
dispatches (runtime, response bytes, confinement, retries, token usage), and
local chat operations.

Spans nest run -> round -> friend dispatch. A worker thread does not inherit
the submitting thread's context, so `_run_pool` runs each worker under the
round's span (`worker_span`); a dispatch span the worker opens is then the
round's child rather than a new root. Events carry `run_id` explicitly, so
an event emitted from a worker still names its run.

Every hook is best-effort and never raises: telemetry cannot abort or corrupt
a review or `--json` stdout output.
"""

from __future__ import annotations

import base64
from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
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


_probe_depth = 0


@contextmanager
def marked_probe() -> Iterator[None]:
    """Mark the runs started inside as probes: synthetic checks, not reviews.

    `doctor --probe` runs a real `afriend run` in-process, so without this
    its run would count in the same totals as a review someone asked for.
    """
    global _probe_depth
    _probe_depth += 1
    try:
        yield
    finally:
        _probe_depth -= 1


def is_probe() -> bool:
    return _probe_depth > 0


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
    global _backend, _active, _probe_depth
    with _lock:
        _backend = None
        _active = False
        _instruments.clear()
        _probe_depth = 0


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


def _otel_api() -> Any | None:
    """The installed OpenTelemetry trace/context API, or None without the extra."""
    try:
        import opentelemetry.context as otel_context
        import opentelemetry.trace as otel_trace

        return otel_context, otel_trace
    except Exception:
        return None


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


def mark_span_error(sp: Any, description: str) -> None:
    """Record a failure on an open span so it stops reading as a success.

    A span's status is what trace backends alert and filter on. Without this
    a dispatch that failed is stored as `UNSET`, indistinguishable from one
    that answered, however many failure attributes it carries. The message
    names the friend and the bounded failure category, never its raw output.
    """
    if sp is None or not is_active():
        return
    with suppress(Exception):
        api = _otel_api()
        if api is None:
            return
        otel_trace = api[1]
        sp.set_status(otel_trace.StatusCode.ERROR, description)


class SpanScope:
    """A span whose lifetime is bound to an object rather than a `with` block.

    A round opens when it is announced and closes when its last friend
    returns, from another thread; the reporter owns that pair of moments.
    `handle` is what `trace_span` would have yielded, None when inactive, so
    callers never branch on whether telemetry is on.
    """

    __slots__ = ("_cm", "handle")

    def __init__(self, name: str, **attrs: Any) -> None:
        self.handle: Any | None = None
        self._cm: Any = None
        if not is_active():
            return
        cm = trace_span(name, **attrs)
        try:
            self.handle = cm.__enter__()
        except BaseException:
            self.handle = None
            return
        self._cm = cm

    @property
    def open(self) -> bool:
        return self._cm is not None

    def set(self, **attrs: Any) -> None:
        set_span_attrs(self.handle, **attrs)

    def close(self, **attrs: Any) -> None:
        """End the span; a second call does nothing."""
        cm, self._cm = self._cm, None
        if cm is None:
            return
        set_span_attrs(self.handle, **attrs)
        with suppress(BaseException):
            cm.__exit__(None, None, None)

    def __enter__(self) -> SpanScope:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


@contextmanager
def worker_span(parent: Any | None) -> Iterator[None]:
    """Make `parent` the current span in this thread for the duration.

    A thread does not inherit the contextvars of the thread that started it,
    so a dispatch span a worker opens would be a new root beside the round
    it belongs to. Attaching the round's context here is what makes it that
    round's child. `parent` is the handle an open `trace_span` yielded.
    """
    if parent is None or not is_active():
        yield
        return
    api = _otel_api()
    if api is None:
        yield
        return
    otel_context, otel_trace = api
    token: Any = None
    entered = False
    try:
        token = otel_context.attach(otel_trace.set_span_in_context(parent))
        entered = True
    except Exception:
        token = None
    try:
        yield
    finally:
        if entered and token is not None:
            with suppress(Exception):
                otel_context.detach(token)


def record_run_started(
    run_id: str, *, mode: str, profile: str, scope: str, probe: bool = False
) -> None:
    emit_event(
        "afriend.run.started",
        run_id=run_id,
        mode=mode,
        profile=profile,
        scope=scope,
        probe=probe,
    )


@dataclass(frozen=True)
class RunSummary:
    """How a finished run ended, beyond its status: the gate, the ceiling, the ledger.

    Every field is a count or a value from a fixed vocabulary (`ceiling_hit`
    names a supported ceiling, `gate_decision` is blocked/clear/None), so
    each is safe as a metric attribute.
    """

    ceiling_hit: str | None
    gate_decision: str | None
    blocking_count: int
    rounds_run: int
    claims_total: int
    unresolved_count: int


def record_run_finished(
    run_id: str,
    *,
    mode: str,
    profile: str,
    status: str,
    next_action: str,
    duration_s: float,
    probe: bool = False,
    summary: RunSummary | None = None,
) -> None:
    # A `doctor --probe` run is a synthetic check, not a review someone asked
    # for; its own `kind` keeps it out of the totals a dashboard builds on.
    kind = "probe" if probe else "run"
    _inc(
        "afriend.runs.total",
        1,
        description="Total afriend review runs completed",
        mode=mode,
        profile=profile,
        status=status,
        kind=kind,
        ceiling_hit=summary.ceiling_hit if summary else None,
        gate_decision=summary.gate_decision if summary else None,
    )
    _observe(
        "afriend.run.duration_seconds",
        max(0.0, float(duration_s)),
        description="Wall-clock duration of an afriend review run",
        unit="s",
        mode=mode,
        profile=profile,
        status=status,
        kind=kind,
    )
    emit_event(
        "afriend.run.finished",
        run_id=run_id,
        mode=mode,
        profile=profile,
        status=status,
        next_action=next_action,
        duration_s=round(max(0.0, float(duration_s)), 3),
        kind=kind,
        ceiling_hit=summary.ceiling_hit if summary else None,
        gate_decision=summary.gate_decision if summary else None,
        blocking_count=summary.blocking_count if summary else None,
        rounds_run=summary.rounds_run if summary else None,
        claims_total=summary.claims_total if summary else None,
        unresolved_count=summary.unresolved_count if summary else None,
    )


def record_round_finished(
    run_id: str,
    *,
    round_no: int,
    kind: str,
    status: str,
    answered: int | None = None,
    failed: int | None = None,
    claims_added: int | None = None,
    severity_counts: Mapping[str, int] | None = None,
    state_counts: Mapping[str, int] | None = None,
) -> None:
    _inc(
        "afriend.rounds.total",
        1,
        description="Total review rounds completed",
        kind=kind,
        status=status,
    )
    emit_event(
        "afriend.round.completed",
        run_id=run_id,
        round=round_no,
        kind=kind,
        status=status,
        answered=answered,
        failed=failed,
        claims_added=claims_added,
        severity_counts=severity_counts,
        state_counts=state_counts,
    )


def failure_category(
    *,
    failure_reason: str | None,
    timed_out: bool,
    output_truncated: bool,
    verdict: str | None = None,
    spawned: bool = True,
    exit_code: int | None = None,
) -> str:
    """A bounded label for why a friend did not answer.

    Only adapter-declared classifications (`failures.classify`) and flags
    the runner sets itself feed this; the failure text is never mined for
    keywords, so a provider's wording cannot widen the vocabulary or leak a
    credential into a metric attribute.

    `exit_code` separates a friend that exited with an error from one that
    exited cleanly and still produced nothing usable.
    """
    if failure_reason is None:
        return "none"
    if verdict == "auth":
        return "auth"
    if verdict == "quota":
        return "quota"
    if timed_out:
        return "timeout"
    if output_truncated:
        return "output_truncated"
    if not spawned:
        return "refused_before_spawn"
    if exit_code not in (None, 0):
        return "process_error"
    return "unusable_output"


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
    prompt_bytes: int | None = None,
    failure_kind: str | None = None,
) -> None:
    state = "succeeded" if succeeded else ("timed_out" if timed_out else "failed")
    bounded_lens = safe_lens(lens)
    category = failure_kind or failure_category(
        failure_reason=failure_reason,
        timed_out=timed_out,
        output_truncated=output_truncated,
        exit_code=exit_code,
    )
    _inc(
        "afriend.friend.dispatches.total",
        1,
        description="Total friend invocations dispatched",
        provider=provider,
        lens=bounded_lens,
        status=state,
        transport=transport,
        os_confined=os_confined,
        failure_category=category,
    )
    _observe(
        "afriend.friend.duration_seconds",
        max(0.0, float(duration_s)),
        description="Wall-clock runtime of one friend invocation",
        unit="s",
        provider=provider,
        lens=bounded_lens,
        status=state,
        failure_category=category,
    )
    _observe(
        "afriend.friend.response_bytes",
        max(0.0, float(response_bytes)),
        description="Raw stdout bytes returned by one friend invocation",
        unit="By",
        provider=provider,
        status=state,
    )
    if prompt_bytes is not None:
        _observe(
            "afriend.friend.prompt_bytes",
            max(0.0, float(prompt_bytes)),
            description="Bytes of prompt handed to one friend invocation",
            unit="By",
            provider=provider,
            lens=bounded_lens,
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
        failure_category=category,
        timed_out=timed_out,
        output_truncated=output_truncated,
        response_bytes=response_bytes,
        stderr_bytes=stderr_bytes,
        prompt_bytes=prompt_bytes,
        has_failure=failure_reason is not None,
    )


def record_round_claims(
    run_id: str,
    *,
    round_no: int,
    kind: str,
    claims_total: int,
    severity_added: Mapping[str, int],
    states_now: Mapping[str, int] | None = None,
) -> None:
    """What a round changed in the ledger, and how big the ledger then was.

    `severity_added` counts only the claims this round introduced, by
    `Claim.severity` (a schema enum: high/medium/low), so the counter sums
    to the run's claim count. `states_now` is the snapshot after the round
    by cross-examination state (a fixed vocabulary), carried on the event
    only: a snapshot re-added each round would double-count.
    """
    emit_event(
        "afriend.round.claims",
        run_id=run_id,
        round=round_no,
        kind=kind,
        claims_total=claims_total,
        severity_added=dict(sorted(severity_added.items())),
        states=dict(sorted(states_now.items())) if states_now is not None else None,
    )
    for severity, count in sorted(severity_added.items()):
        _inc(
            "afriend.claims.added",
            count,
            description="Claims a round added to the ledger, by severity",
            kind=kind,
            severity=severity,
        )


def record_friend_verdict(
    *,
    friend: str,
    provider: str,
    lens: str,
    verdict: str,
) -> None:
    """The adapter-declared classification of one friend's failure.

    Emitted once per failed friend after the round, when `failures.classify`
    has compared the CLI's own output against its captured markers. This is
    the only auth/quota signal, and it is deliberately separate from the
    dispatch record: that one is written before the classification runs.
    """
    if verdict in {"auth", "quota"}:
        _inc(
            "afriend.friend.failures.total",
            1,
            description="Friends that failed for a declared, recognized reason",
            provider=provider,
            lens=safe_lens(lens),
            verdict=verdict,
        )
    emit_event(
        "afriend.friend.classified",
        level="warning" if verdict != "unknown" else "info",
        friend=friend,
        provider=provider,
        lens=safe_lens(lens),
        verdict=verdict,
    )


def record_setup_duration(
    *,
    stage: str,
    duration_s: float,
    scope: str | None = None,
) -> None:
    """How long a run's non-dispatch preparation took (worktree, sandbox, git)."""
    _observe(
        "afriend.setup.duration_seconds",
        max(0.0, float(duration_s)),
        description="Wall-clock time spent preparing a friend's isolation",
        unit="s",
        stage=stage,
        scope=scope,
    )


def record_friend_refused(
    *,
    friend: str,
    provider: str,
    lens: str,
    stage: str,
) -> None:
    """A friend the runner refused to launch, so no process ever started."""
    _inc(
        "afriend.friend.refusals.total",
        1,
        description="Friends refused before any process was spawned",
        provider=provider,
        lens=safe_lens(lens),
        stage=stage,
    )
    emit_event(
        "afriend.friend.refused",
        level="warning",
        friend=friend,
        provider=provider,
        lens=safe_lens(lens),
        stage=stage,
    )


def record_friend_usage(
    *,
    friend: str,
    provider: str,
    round_no: int,
    reported_model: str | None,
    usage: Mapping[str, object] | None,
    usage_unavailable: str | None = None,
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
        turns = usage.get("turns")
        if isinstance(turns, int) and turns >= 0:
            token_fields["turns"] = turns
        total = usage.get("total_tokens")
        if isinstance(total, int) and total > 0:
            token_fields["total_tokens"] = total
    if usage_unavailable is not None:
        # Why is deliberately not carried: the recorded reason is free text.
        _inc(
            "afriend.friend.usage_unavailable.total",
            1,
            description="Friends whose token usage the provider did not report",
            provider=provider,
        )
    if token_fields or reported_model or usage_unavailable is not None:
        emit_event(
            "afriend.friend.usage.recorded",
            level="warning" if usage_unavailable is not None else "info",
            friend=friend,
            provider=provider,
            round=round_no,
            reported_model=reported_model,
            usage_unavailable=usage_unavailable is not None,
            **token_fields,
        )


def record_resolution(
    run_id: str,
    *,
    disposition: str,
    verified: str,
    interactive: bool,
    unresolved_after: int,
) -> None:
    """One claim resolution recorded by `afriend resolve`.

    `disposition` and `verified` are the ledger's own fixed vocabularies, so
    they are safe as metric attributes. A resolution is a local ledger
    append with nothing to time, so there is no duration.
    """
    _inc(
        "afriend.resolve.claims.total",
        1,
        description="Claim resolutions recorded",
        disposition=disposition,
        verified=verified,
    )
    emit_event(
        "afriend.resolve.claim.recorded",
        run_id=run_id,
        disposition=disposition,
        verified=verified,
        interactive=interactive,
        unresolved_after=unresolved_after,
        gate_clear=unresolved_after == 0,
    )


def record_export(run_id: str, *, duration_s: float, wrote_file: bool, bytes_out: int) -> None:
    """One `afriend export` of a finished run."""
    _inc(
        "afriend.exports.total",
        1,
        description="Review exports produced",
        output="file" if wrote_file else "stdout",
    )
    _observe(
        "afriend.export.duration_seconds",
        max(0.0, float(duration_s)),
        description="Wall-clock duration of one export",
        unit="s",
    )
    _observe(
        "afriend.export.bytes",
        max(0.0, float(bytes_out)),
        description="Size of one produced export",
        unit="By",
    )
    emit_event(
        "afriend.export.finished",
        run_id=run_id,
        duration_s=round(max(0.0, float(duration_s)), 4),
        wrote_file=wrote_file,
        bytes_out=bytes_out,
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
