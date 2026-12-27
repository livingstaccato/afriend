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


def test_pyproject_keeps_base_zero_dependency_and_declares_telemetry_extras() -> None:
    data = tomllib.loads((REPO / "pyproject.toml").read_text(encoding="utf-8"))
    project = data["project"]
    assert project["dependencies"] == []
    extras = project["optional-dependencies"]
    assert any(dep.startswith("provide-telemetry") for dep in extras["telemetry"])
    assert any(dep.startswith("provide-telemetry[otel]") for dep in extras["telemetry-otel"])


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


def test_real_provide_telemetry_when_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    """When `provide-telemetry` is installed (e.g. `uv sync --all-extras`),
    init_from_env configures it cleanly and all instrumentation calls succeed."""
    mod = telemetry._load_backend()
    if mod is None:
        pytest.skip("provide-telemetry optional extra not installed")

    monkeypatch.setenv("AFRIEND_TELEMETRY", "1")
    monkeypatch.setenv("PROVIDE_LOG_LEVEL", "ERROR")
    monkeypatch.setenv("PROVIDE_TRACE_ENABLED", "false")
    monkeypatch.setenv("PROVIDE_METRICS_ENABLED", "false")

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
    telemetry.shutdown()
    assert telemetry.is_active() is False
