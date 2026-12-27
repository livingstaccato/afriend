"""Tests for optional provide-telemetry integration and zero-dependency fallback."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import tomllib
import types
from typing import Any

import pytest

from afriend import telemetry

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _clean_telemetry():
    telemetry.reset_for_tests()
    yield
    telemetry.shutdown()
    telemetry.reset_for_tests()


def test_pyproject_keeps_base_zero_dependency_and_declares_telemetry_extra() -> None:
    data = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    project = data["project"]
    assert project["dependencies"] == []
    extras = project["optional-dependencies"]
    assert list(extras) == ["telemetry"]
    assert any(dep.startswith("provide-telemetry[otel]") for dep in extras["telemetry"])


def test_is_requested_opt_in_and_explicit_disable() -> None:
    assert telemetry.is_requested({}) is False
    assert telemetry.is_requested({"AFRIEND_TELEMETRY": "1"}) is True
    assert telemetry.is_requested({"AFRIEND_TELEMETRY": "true"}) is True
    assert telemetry.is_requested({"OTEL_EXPORTER_OTLP_ENDPOINT": "http://localhost:4318"}) is True
    assert telemetry.is_requested({"PROVIDE_TELEMETRY_SERVICE_NAME": "my-afriend"}) is True
    assert (
        telemetry.is_requested(
            {"AFRIEND_TELEMETRY": "0", "OTEL_EXPORTER_OTLP_ENDPOINT": "http://localhost:4318"}
        )
        is False
    )


def test_noop_when_provide_telemetry_is_not_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(telemetry, "_load_backend", lambda: None)
    assert telemetry.init_from_env({"AFRIEND_TELEMETRY": "1"}) is False
    assert telemetry.is_active() is False
    snap = telemetry.status({"AFRIEND_TELEMETRY": "1"})
    assert snap == {"installed": False, "requested": True, "active": False, "version": None}

    with telemetry.trace_span("afriend.run", mode="crossexam") as sp:
        assert sp is None
        telemetry.set_span_attrs(sp, foo="bar")
    telemetry.record_run_started("r1", mode="crossexam", profile="balanced", scope="repo")
    telemetry.record_friend_dispatch(
        friend="codex-security-0",
        provider="codex",
        lens="security",
        model=None,
        transport="exec",
        os_confined=True,
        duration_s=12.4,
        exit_code=0,
        succeeded=True,
        timed_out=False,
        output_truncated=False,
        response_bytes=4096,
        stderr_bytes=12,
    )
    telemetry.record_friend_usage(
        friend="codex-security-0",
        provider="codex",
        round_no=1,
        reported_model="gpt-6.3-astra",
        usage={"input_tokens": 1000, "output_tokens": 250},
    )
    telemetry.record_run_finished(
        "r1",
        mode="crossexam",
        profile="balanced",
        status="completed",
        next_action="inspect_report",
        duration_s=45.0,
    )
    telemetry.record_chat_operation(operation="send", duration_s=0.012, succeeded=True)
    telemetry.shutdown()


def test_active_backend_records_spans_events_and_metrics(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[tuple[str, str, dict[str, Any]]] = []
    spans: list[tuple[str, dict[str, Any]]] = []
    counters: list[tuple[str, int | float, dict[str, Any]]] = []
    histograms: list[tuple[str, float, dict[str, Any]]] = []
    lifecycle: list[str] = []

    class _Logger:
        def info(self, name: str, **kwargs: Any) -> None:
            events.append(("info", name, kwargs))

        def warning(self, name: str, **kwargs: Any) -> None:
            events.append(("warning", name, kwargs))

    class _Counter:
        def __init__(self, name: str) -> None:
            self.name = name

        def inc(self, amount: int | float = 1, **attrs: Any) -> None:
            counters.append((self.name, amount, attrs))

    class _Histogram:
        def __init__(self, name: str) -> None:
            self.name = name

        def observe(self, value: float, **attrs: Any) -> None:
            histograms.append((self.name, value, attrs))

    @contextmanager
    def _span(name: str, **attrs: Any):
        rec: dict[str, Any] = dict(attrs)
        spans.append((name, rec))
        yield rec

    def _set_attrs(sp: dict[str, Any], **attrs: Any) -> None:
        sp.update(attrs)

    fake = types.SimpleNamespace(
        __version__="0.12.0",
        setup_telemetry=lambda cfg=None: lifecycle.append("setup"),
        flush_telemetry=lambda: lifecycle.append("flush"),
        shutdown_telemetry=lambda: lifecycle.append("shutdown"),
        get_logger=lambda name: _Logger(),
        span=_span,
        set_attrs=_set_attrs,
        counter=lambda name, **kw: _Counter(name),
        histogram=lambda name, **kw: _Histogram(name),
    )

    monkeypatch.setattr(telemetry, "_load_backend", lambda: fake)
    assert telemetry.init_from_env({"AFRIEND_TELEMETRY": "1"}) is True
    assert telemetry.is_active() is True
    assert lifecycle == ["setup"]

    with telemetry.trace_span("afriend.friend.dispatch", provider="codex") as sp:
        telemetry.set_span_attrs(sp, os_confined=True, exit_code=0)

    telemetry.record_friend_dispatch(
        friend="codex-security-0",
        provider="codex",
        lens="security",
        model="gpt-6.3-astra",
        transport="exec",
        os_confined=True,
        duration_s=18.25,
        exit_code=0,
        succeeded=True,
        timed_out=False,
        output_truncated=False,
        response_bytes=8192,
        stderr_bytes=64,
    )
    telemetry.record_friend_usage(
        friend="codex-security-0",
        provider="codex",
        round_no=1,
        reported_model="gpt-6.3-astra",
        usage={"input_tokens": 1200, "output_tokens": 300, "cache_read_tokens": 500},
    )
    telemetry.record_run_finished(
        "run-1",
        mode="crossexam",
        profile="balanced",
        status="completed",
        next_action="inspect_report",
        duration_s=52.1,
    )
    telemetry.record_chat_operation(operation="reply", duration_s=0.025, succeeded=True)
    telemetry.shutdown()

    assert lifecycle == ["setup", "flush", "shutdown"]
    assert spans == [
        ("afriend.friend.dispatch", {"provider": "codex", "os_confined": True, "exit_code": 0})
    ]
    event_names = [name for _lvl, name, _kw in events]
    assert "afriend.friend.dispatch.finished" in event_names
    assert "afriend.friend.usage.recorded" in event_names
    assert "afriend.run.finished" in event_names
    assert "afriend.chat.operation.finished" in event_names

    counter_names = [name for name, _amt, _attrs in counters]
    assert "afriend.friend.dispatches.total" in counter_names
    assert "afriend.friend.tokens.total" in counter_names
    assert "afriend.runs.total" in counter_names
    assert "afriend.chat.operations.total" in counter_names

    hist_names = [name for name, _val, _attrs in histograms]
    assert "afriend.friend.duration_seconds" in hist_names
    assert "afriend.friend.response_bytes" in hist_names
    assert "afriend.run.duration_seconds" in hist_names
    assert "afriend.chat.duration_seconds" in hist_names


def test_lens_sanitization_bounds_cardinality_and_hides_custom_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert telemetry.safe_lens("security") == "security"
    assert telemetry.safe_lens("ops") == "ops"
    assert telemetry.safe_lens("check my secret token=abc123") == "configured"

    events: list[tuple[str, dict[str, Any]]] = []
    counters: list[tuple[str, dict[str, Any]]] = []

    class _Logger:
        def info(self, name: str, **kwargs: Any) -> None:
            events.append((name, kwargs))

    class _Counter:
        def __init__(self, name: str) -> None:
            self.name = name

        def add(self, amount: int, attributes: dict[str, str] | None = None) -> None:
            counters.append((self.name, dict(attributes or {})))

    fake = types.SimpleNamespace(
        __version__="0.12.0",
        setup_telemetry=lambda cfg=None: None,
        get_logger=lambda name: _Logger(),
        counter=lambda name, **kw: _Counter(name),
    )
    monkeypatch.setattr(telemetry, "_load_backend", lambda: fake)
    assert telemetry.init_from_env({"AFRIEND_TELEMETRY": "1"}) is True
    telemetry.record_friend_dispatch(
        friend="codex-custom-0",
        provider="codex",
        lens="check my secret token=abc123",
        model=None,
        transport="exec",
        os_confined=True,
        duration_s=1.0,
        exit_code=0,
        succeeded=True,
        timed_out=False,
        output_truncated=False,
        response_bytes=128,
        stderr_bytes=0,
    )
    assert counters[0][1]["lens"] == "configured"
    assert counters[0][1]["os_confined"] == "true"
    assert events[0][1]["lens"] == "configured"


def test_trace_span_never_raises_on_backend_enter_or_exit_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _BrokenEnter:
        def __enter__(self) -> None:
            raise RuntimeError("enter boom")

        def __exit__(self, *args: object) -> None:
            raise RuntimeError("exit boom")

    class _BrokenExit:
        def __enter__(self) -> str:
            return "span-handle"

        def __exit__(self, *args: object) -> None:
            raise RuntimeError("exit boom")

    fake_enter = types.SimpleNamespace(
        setup_telemetry=lambda cfg=None: None,
        span=lambda name, **kw: _BrokenEnter(),
    )
    monkeypatch.setattr(telemetry, "_load_backend", lambda: fake_enter)
    assert telemetry.init_from_env({"AFRIEND_TELEMETRY": "1"}) is True
    with telemetry.trace_span("afriend.broken_enter") as sp:
        assert sp is None

    telemetry.reset_for_tests()
    fake_exit = types.SimpleNamespace(
        setup_telemetry=lambda cfg=None: None,
        span=lambda name, **kw: _BrokenExit(),
    )
    monkeypatch.setattr(telemetry, "_load_backend", lambda: fake_exit)
    assert telemetry.init_from_env({"AFRIEND_TELEMETRY": "1"}) is True
    with telemetry.trace_span("afriend.broken_exit") as sp:
        assert sp == "span-handle"

    with (
        pytest.raises(ValueError, match="caller error"),
        telemetry.trace_span("afriend.propagates_caller"),
    ):
        raise ValueError("caller error")


def test_init_from_env_passes_mapping_without_mutating_os_environ(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[dict[str, str]] = []

    class _Cfg:
        @classmethod
        def from_env(cls, env: dict[str, str] | None = None) -> dict[str, str]:
            assert env is not None
            seen.append(dict(env))
            return env

    fake = types.SimpleNamespace(
        TelemetryConfig=_Cfg,
        setup_telemetry=lambda cfg=None: None,
    )
    monkeypatch.setattr(telemetry, "_load_backend", lambda: fake)
    monkeypatch.delenv("PROVIDE_TELEMETRY_SERVICE_NAME", raising=False)
    assert telemetry.init_from_env({"AFRIEND_TELEMETRY": "1", "PROVIDE_LOG_LEVEL": "ERROR"}) is True
    assert "PROVIDE_TELEMETRY_SERVICE_NAME" not in __import__("os").environ
    assert seen[0]["PROVIDE_TELEMETRY_SERVICE_NAME"] == "afriend"
    assert seen[0]["PROVIDE_LOG_LEVEL"] == "ERROR"


def test_openobserve_env_bridges_to_otlp_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    import base64

    assert telemetry.is_requested({"OPENOBSERVE_URL": "http://localhost:5080/api/default"}) is True
    assert (
        telemetry.is_requested(
            {"AFRIEND_TELEMETRY": "0", "OPENOBSERVE_URL": "http://localhost:5080/api/default"}
        )
        is False
    )

    seen: list[dict[str, str]] = []

    class _Cfg:
        @classmethod
        def from_env(cls, env: dict[str, str] | None = None) -> dict[str, str]:
            assert env is not None
            seen.append(dict(env))
            return env

    fake = types.SimpleNamespace(TelemetryConfig=_Cfg, setup_telemetry=lambda cfg=None: None)
    monkeypatch.setattr(telemetry, "_load_backend", lambda: fake)

    # URL already containing /api/default is preserved verbatim
    assert (
        telemetry.init_from_env(
            {
                "OPENOBSERVE_URL": "http://localhost:5080/api/default/",
                "OPENOBSERVE_USER": "root@example.com",
                "OPENOBSERVE_PASSWORD": "secret",
            }
        )
        is True
    )
    expected_tok = base64.b64encode(b"root@example.com:secret").decode("ascii")
    assert seen[0]["OTEL_EXPORTER_OTLP_ENDPOINT"] == "http://localhost:5080/api/default"
    assert (
        seen[0]["OTEL_EXPORTER_OTLP_HEADERS"]
        == f"Authorization=Basic {expected_tok},stream-name=default"
    )

    # Base host URL without /api/ appends /api/<org>; explicit OTEL endpoint wins
    telemetry.reset_for_tests()
    assert (
        telemetry.init_from_env(
            {
                "OPENOBSERVE_URL": "http://localhost:5080",
                "OPENOBSERVE_ORG": "myorg",
                "OPENOBSERVE_STREAM": "afriend",
            }
        )
        is True
    )
    assert seen[1]["OTEL_EXPORTER_OTLP_ENDPOINT"] == "http://localhost:5080/api/myorg"
    assert seen[1]["OTEL_EXPORTER_OTLP_HEADERS"] == "stream-name=afriend"


def test_doctor_reports_telemetry_status(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    from afriend import cli

    monkeypatch.setenv("AFRIEND_SKILLS_CHECK", "0")
    cli.main(["doctor", "--json"])
    payload = json.loads(capsys.readouterr().out)
    assert "telemetry" in payload
    assert set(payload["telemetry"]) == {"installed", "requested", "active", "version"}

    cli.main(["doctor"])
    out = capsys.readouterr().out
    assert "telemetry:" in out


def test_real_provide_telemetry_when_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    """When `provide-telemetry` is installed (e.g. `uv sync --all-extras`),
    init_from_env configures it cleanly and real Counter/Histogram metrics record."""
    mod = telemetry._load_backend()
    if mod is None:
        pytest.skip("provide-telemetry optional extra not installed")

    monkeypatch.delenv("OPENOBSERVE_URL", raising=False)
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    monkeypatch.setenv("AFRIEND_TELEMETRY", "1")
    monkeypatch.setenv("PROVIDE_LOG_LEVEL", "ERROR")
    monkeypatch.setenv("PROVIDE_TRACE_ENABLED", "false")
    monkeypatch.setenv("PROVIDE_METRICS_ENABLED", "true")

    assert telemetry.init_from_env() is True
    assert telemetry.is_active() is True
    with telemetry.trace_span("afriend.test", mode="report") as sp:
        telemetry.set_span_attrs(sp, ok=True)
    telemetry.record_run_finished(
        "run-real",
        mode="report",
        profile="quick",
        status="completed",
        next_action="inspect_report",
        duration_s=1.2,
    )
    run_counter = telemetry._instruments.get("counter:afriend.runs.total")
    run_hist = telemetry._instruments.get("histogram:afriend.run.duration_seconds")
    assert run_counter is not None and run_counter.value >= 1
    assert run_hist is not None and run_hist.count >= 1
    telemetry.shutdown()
    assert telemetry.is_active() is False
