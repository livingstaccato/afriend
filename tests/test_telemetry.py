"""Tests for optional provide-telemetry integration and zero-dependency fallback."""

from __future__ import annotations

import contextlib
from contextlib import contextmanager
import json
from pathlib import Path
import sys
import threading
import tomllib
import types
from typing import Any

import pytest

from afriend import telemetry
from afriend.cliargs import build_parser
from afriend.progress import Progress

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


def _real_backend(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Start the real backend with tracing on and an in-memory span reader."""
    if telemetry._load_backend() is None:
        pytest.skip("provide-telemetry optional extra not installed")
    monkeypatch.delenv("OPENOBSERVE_URL", raising=False)
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    monkeypatch.setenv("AFRIEND_TELEMETRY", "1")
    monkeypatch.setenv("PROVIDE_LOG_LEVEL", "ERROR")
    monkeypatch.setenv("PROVIDE_TRACE_ENABLED", "true")
    assert telemetry.init_from_env() is True
    from opentelemetry import trace as otel_trace
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    otel_trace.get_tracer_provider().add_span_processor(SimpleSpanProcessor(exporter))
    return exporter


def _span_tree(exporter: Any) -> dict[str, str]:
    """Finished spans as {name: parent name}; ROOT for a span with no parent.

    Names are unique within each test below, so the name is enough to read
    the hierarchy a trace backend would show.
    """
    finished = exporter.get_finished_spans()
    names = {span.context.span_id: span.name for span in finished}
    tree: dict[str, str] = {}
    for span in finished:
        parent = span.parent.span_id if span.parent is not None else None
        tree[span.name] = names.get(parent, "ROOT")
    return tree


def _dispatch_under(round_handle: Any) -> None:
    with telemetry.worker_span(round_handle), telemetry.trace_span("afriend.friend.dispatch"):
        pass


def test_a_dispatch_span_opened_in_a_worker_thread_is_a_child_of_its_round(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """run -> round -> each friend's dispatch, across the thread boundary.

    A worker thread does not inherit the round's context, so without
    `worker_span` every dispatch would be its own root.
    """
    exporter = _real_backend(monkeypatch)
    run = telemetry.SpanScope("afriend.run")
    rnd = telemetry.SpanScope("afriend.round", round=1)
    workers = [threading.Thread(target=_dispatch_under, args=(rnd.handle,)) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join()
    rnd.close(status="completed")
    run.close(status="completed")
    assert _span_tree(exporter) == {
        "afriend.run": "ROOT",
        "afriend.round": "afriend.run",
        "afriend.friend.dispatch": "afriend.round",
    }


def test_reporter_spans_follow_the_run_and_round_lifecycle(monkeypatch) -> None:
    """What `Progress` opens and closes, and the status each span ends with."""
    exporter = _real_backend(monkeypatch)
    reporter = Progress(enabled=False)
    reporter.run_started("crossexam", "quick", "doc")
    reporter.round_started(1, "critique", ["a"])
    round_handle = reporter.round_span(1).handle
    assert round_handle is not None
    _dispatch_under(round_handle)
    reporter.round_finished(1, "done")
    reporter.run_finished("completed", "inspect_report", duration_s=1.0)
    reporter.close()
    assert _span_tree(exporter) == {
        "afriend.run": "ROOT",
        "afriend.round": "afriend.run",
        "afriend.friend.dispatch": "afriend.round",
    }
    attributes = {s.name: s.attributes for s in exporter.get_finished_spans()}
    assert attributes["afriend.round"]["status"] == "completed"
    assert attributes["afriend.run"]["status"] == "completed"
    assert attributes["afriend.run"]["run_id"] == "unknown"


def test_a_failed_dispatch_marks_its_span_as_an_error(monkeypatch) -> None:
    """A dispatch that failed must not be stored as a clean span.

    Trace backends alert and filter on span status. The failure was recorded
    only as attributes, so a failed friend read as a success to anything that
    looked at status.
    """
    from afriend import dispatch
    from afriend.adapters import FriendSpec
    from afriend.normalize import NormalizeResult
    from afriend.spawn import SpawnResult

    exporter = _real_backend(monkeypatch)
    spec = FriendSpec("codex-ops-0", "codex", "ops", None, None, "doc", 60)

    def record(failure_reason: str | None, stdout: str) -> None:
        outcome = SpawnResult(
            argv=["codex"],
            exit_code=1 if failure_reason else 0,
            stdout=stdout,
            stderr="",
            duration_s=1.5,
            timed_out=False,
            result=NormalizeResult(None, [], True),
            failure_reason=failure_reason,
            orphans_suspected=False,
        )
        with telemetry.trace_span("afriend.friend.dispatch", friend=spec.name) as sp:
            dispatch._record_dispatch_telemetry(sp, spec, None, outcome, os_confined=True)

    record("the CLI reported an error in place of an answer", "secret friend output")
    record(None, '{"claims": []}')
    failed, answered = sorted(exporter.get_finished_spans(), key=lambda s: s.start_time)
    from opentelemetry.trace import StatusCode

    assert failed.status.status_code is StatusCode.ERROR
    assert failed.status.description == "dispatch failed (process_error): codex-ops-0"
    assert failed.attributes["succeeded"] is False
    assert failed.attributes["failure_category"] == "process_error"
    # The friend's own output is never copied into the status message.
    assert "secret friend output" not in (failed.status.description or "")
    assert answered.status.status_code is StatusCode.UNSET
    assert answered.attributes["succeeded"] is True


def test_a_successful_dispatch_leaves_its_span_unmarked(monkeypatch) -> None:
    from afriend import dispatch
    from afriend.adapters import FriendSpec
    from afriend.normalize import NormalizeResult
    from afriend.spawn import SpawnResult

    exporter = _real_backend(monkeypatch)
    outcome = SpawnResult(
        argv=["codex"],
        exit_code=0,
        stdout="{}",
        stderr="",
        duration_s=1.0,
        timed_out=False,
        result=NormalizeResult(None, [], True),
        failure_reason=None,
        orphans_suspected=False,
    )
    with telemetry.trace_span("afriend.friend.dispatch", friend="codex-ops-0") as sp:
        dispatch._record_dispatch_telemetry(
            sp,
            FriendSpec("codex-ops-0", "codex", "ops", None, None, "doc", 60),
            None,
            outcome,
            os_confined=True,
        )

    from opentelemetry.trace import StatusCode

    (span,) = exporter.get_finished_spans()
    assert span.status.status_code is StatusCode.UNSET
    assert span.attributes["succeeded"] is True


def test_dispatch_round_nests_each_friends_span_under_the_round(monkeypatch, tmp_path) -> None:
    """The real pool path: `_run_pool` runs each worker under the round's span.

    A unit test that opens the span by hand cannot catch the pool handing
    the worker the wrong handle, which is what happened first.
    """
    exporter = _real_backend(monkeypatch)
    from afriend import rounds
    from afriend.adapters import Capability, FriendSpec
    from afriend.authority import DENY_ALL
    from afriend.normalize import NormalizeResult
    from afriend.runstore import RunStore
    from afriend.spawn import SpawnResult

    specs = [FriendSpec(f"fake-ops-{i}", "fake", "ops", None, None, "doc", 60) for i in range(2)]
    store = RunStore(tmp_path, "run-nested")
    artifact = tmp_path / "artifact.md"
    artifact.write_text("# artifact\n")
    prompts = {}
    for spec in specs:
        prompt = store.friend_prompt_path(1, spec.name)
        prompt.write_text("prompt\n")
        prompts[spec.name] = prompt
    seen: list[Any] = []

    def fake_dispatch(spec, *_args, **_kwargs):
        from opentelemetry import trace as otel_trace

        with telemetry.trace_span("afriend.friend.dispatch", friend=spec.name):
            seen.append(otel_trace.get_current_span())
        answered = SpawnResult(
            argv=["fake"],
            exit_code=0,
            stdout="",
            stderr="",
            duration_s=0.1,
            timed_out=False,
            result=NormalizeResult(None, [], True),
            failure_reason=None,
            orphans_suspected=False,
        )
        return spec, Capability(False, True, "none"), answered, DENY_ALL.for_provider("fake")

    monkeypatch.setattr(rounds, "_dispatch", fake_dispatch)
    reporter = Progress(enabled=False)
    reporter.run_started("report", "quick", "doc")
    batch = rounds.dispatch_round(
        specs,
        1,
        prompts,
        store,
        {},
        None,
        tmp_path / "schema.json",
        artifact,
        None,
        None,
        threading.Event(),
        reporter=reporter,
        max_concurrency=2,
    )
    assert [result[0].name for result in batch.results] == [spec.name for spec in specs]
    reporter.run_finished("completed", "inspect_report", duration_s=0.1)
    assert _span_tree(exporter) == {
        "afriend.run": "ROOT",
        "afriend.round": "afriend.run",
        "afriend.friend.dispatch": "afriend.round",
    }
    # Each worker opened its dispatch span under the round, in its own thread.
    finished = {s.name: s for s in exporter.get_finished_spans()}
    round_span_id = finished["afriend.round"].context.span_id
    assert len(seen) == 2
    assert {span.parent.span_id for span in seen} == {round_span_id}


def test_a_reporter_closed_before_its_run_finished_marks_open_spans_interrupted(
    monkeypatch,
) -> None:
    """A run stopped by a signal or a crash never reaches `run_finished`."""
    exporter = _real_backend(monkeypatch)
    reporter = Progress(enabled=False)
    reporter.run_started("report", "quick", "doc")
    reporter.round_started(1, "critique", ["a"])
    reporter.close()
    attributes = {s.name: s.attributes for s in exporter.get_finished_spans()}
    assert attributes["afriend.round"]["status"] == "interrupted"
    assert attributes["afriend.run"]["status"] == "interrupted"
    reporter.close()


def test_a_probe_run_is_tagged_so_it_stays_out_of_review_totals(monkeypatch) -> None:
    counters: list[tuple[str, int | float, dict[str, Any]]] = []

    class _Counter:
        def __init__(self, name: str) -> None:
            self.name = name

        def inc(self, amount: int | float, **attrs: Any) -> None:
            counters.append((self.name, amount, attrs))

    fake = types.SimpleNamespace(
        __version__="0.12.0",
        setup_telemetry=lambda cfg=None: None,
        get_logger=lambda name: types.SimpleNamespace(info=lambda *a, **k: None),
        span=lambda name, **kw: contextlib.nullcontext(),
        counter=lambda name, **kw: _Counter(name),
        histogram=lambda name, **kw: _Counter(name),
    )
    monkeypatch.setattr(telemetry, "_load_backend", lambda: fake)
    assert telemetry.init_from_env({"AFRIEND_TELEMETRY": "1"}) is True
    with telemetry.marked_probe():
        assert telemetry.is_probe() is True
        reporter = Progress(enabled=False)
        reporter.run_started("report", "quick", "doc")
        reporter.run_finished("completed", "inspect_report", duration_s=1.0)
    assert telemetry.is_probe() is False
    # No ceiling was hit and no gate was judged, so neither attribute exists:
    # a None attribute would be its own series beside "ceiling_hit=max-rounds".
    runs = [attrs for name, _amt, attrs in counters if name == "afriend.runs.total"]
    assert runs == [{"mode": "report", "profile": "quick", "status": "completed", "kind": "probe"}]


def test_run_finished_carries_the_gate_ceiling_and_ledger_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[tuple[str, dict[str, Any]]] = []

    class _Logger:
        def info(self, name: str, **kwargs: Any) -> None:
            events.append((name, kwargs))

        def warning(self, name: str, **kwargs: Any) -> None:
            events.append((name, kwargs))

    fake = types.SimpleNamespace(
        __version__="0.12.0",
        setup_telemetry=lambda cfg=None: None,
        get_logger=lambda name: _Logger(),
    )
    monkeypatch.setattr(telemetry, "_load_backend", lambda: fake)
    assert telemetry.init_from_env({"AFRIEND_TELEMETRY": "1"}) is True
    telemetry.record_run_finished(
        "run-1",
        mode="gate",
        profile="quick",
        status="blocked",
        next_action="resolve",
        duration_s=30.0,
        summary=telemetry.RunSummary(
            ceiling_hit="max-rounds",
            gate_decision="blocked",
            blocking_count=2,
            rounds_run=3,
            claims_total=7,
            unresolved_count=2,
        ),
    )
    finished = dict(events)["afriend.run.finished"]
    assert (finished["kind"], finished["ceiling_hit"], finished["gate_decision"]) == (
        "run",
        "max-rounds",
        "blocked",
    )
    assert (finished["blocking_count"], finished["rounds_run"]) == (2, 3)
    assert (finished["claims_total"], finished["unresolved_count"]) == (7, 2)


def test_failure_category_comes_from_flags_and_declared_verdicts_only() -> None:
    assert (
        telemetry.failure_category(failure_reason=None, timed_out=False, output_truncated=False)
        == "none"
    )
    assert (
        telemetry.failure_category(failure_reason="exit 1", timed_out=True, output_truncated=False)
        == "timeout"
    )
    assert (
        telemetry.failure_category(failure_reason="exit 1", timed_out=False, output_truncated=True)
        == "output_truncated"
    )
    # The text mentions a quota, but only an adapter marker may say so.
    assert (
        telemetry.failure_category(
            failure_reason="Error: quota exceeded for this key",
            timed_out=False,
            output_truncated=False,
        )
        == "unusable_output"
    )
    # A friend that exited with an error is not one that answered unusably.
    assert (
        telemetry.failure_category(
            failure_reason="exit 1", timed_out=False, output_truncated=False, exit_code=1
        )
        == "process_error"
    )
    assert (
        telemetry.failure_category(
            failure_reason="no verdict", timed_out=False, output_truncated=False, exit_code=0
        )
        == "unusable_output"
    )
    assert (
        telemetry.failure_category(
            failure_reason="Error: x", timed_out=False, output_truncated=False, verdict="auth"
        )
        == "auth"
    )
    assert (
        telemetry.failure_category(
            failure_reason="Error: x", timed_out=False, output_truncated=False, spawned=False
        )
        == "refused_before_spawn"
    )


def test_friend_dispatch_records_prompt_size_and_failure_category(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    histograms: list[tuple[str, float, dict[str, Any]]] = []

    class _Logger:
        def info(self, name: str, **kwargs: Any) -> None:
            events.append((name, kwargs))

    class _Histogram:
        def __init__(self, name: str) -> None:
            self.name = name

        def observe(self, value: float, **attrs: Any) -> None:
            histograms.append((self.name, value, attrs))

    class _Counter:
        def __init__(self, name: str) -> None:
            self.name = name

        def inc(self, amount: int | float, **attrs: Any) -> None:
            pass

    fake = types.SimpleNamespace(
        __version__="0.12.0",
        setup_telemetry=lambda cfg=None: None,
        get_logger=lambda name: _Logger(),
        counter=lambda name, **kw: _Counter(name),
        histogram=lambda name, **kw: _Histogram(name),
    )
    monkeypatch.setattr(telemetry, "_load_backend", lambda: fake)
    assert telemetry.init_from_env({"AFRIEND_TELEMETRY": "1"}) is True
    telemetry.record_friend_dispatch(
        friend="codex-ops-0",
        provider="codex",
        lens="ops",
        model=None,
        transport="exec",
        os_confined=True,
        duration_s=3.0,
        exit_code=None,
        succeeded=False,
        timed_out=True,
        output_truncated=False,
        response_bytes=0,
        stderr_bytes=0,
        failure_reason="timed out after 3s",
        prompt_bytes=2048,
    )
    failed = dict(events)["afriend.friend.dispatch.failed"]
    assert failed["failure_category"] == "timeout"
    assert failed["prompt_bytes"] == 2048
    assert (
        "afriend.friend.prompt_bytes",
        2048.0,
        {"lens": "ops", "provider": "codex"},
    ) in histograms
    assert (
        "afriend.friend.duration_seconds",
        3.0,
        {"lens": "ops", "status": "timed_out", "provider": "codex", "failure_category": "timeout"},
    ) in histograms


def test_friend_usage_reports_turns_total_and_a_missing_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[tuple[str, str, dict[str, Any]]] = []
    counters: list[tuple[str, int | float, dict[str, Any]]] = []

    class _Logger:
        def info(self, name: str, **kwargs: Any) -> None:
            events.append(("info", name, kwargs))

        def warning(self, name: str, **kwargs: Any) -> None:
            events.append(("warning", name, kwargs))

    class _Counter:
        def __init__(self, name: str) -> None:
            self.name = name

        def inc(self, amount: int | float, **attrs: Any) -> None:
            counters.append((self.name, amount, attrs))

    fake = types.SimpleNamespace(
        __version__="0.12.0",
        setup_telemetry=lambda cfg=None: None,
        get_logger=lambda name: _Logger(),
        counter=lambda name, **kw: _Counter(name),
    )
    monkeypatch.setattr(telemetry, "_load_backend", lambda: fake)
    assert telemetry.init_from_env({"AFRIEND_TELEMETRY": "1"}) is True
    telemetry.record_friend_usage(
        friend="claude-ops-0",
        provider="claude",
        round_no=1,
        reported_model="claude-x",
        usage={"input_tokens": 100, "output_tokens": 20, "total_tokens": 120, "turns": 4},
    )
    recorded = [kw for _lvl, name, kw in events if name == "afriend.friend.usage.recorded"]
    assert recorded == [
        {
            "friend": "claude-ops-0",
            "provider": "claude",
            "round": 1,
            "reported_model": "claude-x",
            "usage_unavailable": False,
            "input_tokens": 100,
            "output_tokens": 20,
            "turns": 4,
            "total_tokens": 120,
        }
    ]
    events.clear()
    telemetry.record_friend_usage(
        friend="pi-ops-1",
        provider="pi",
        round_no=1,
        reported_model=None,
        usage=None,
        usage_unavailable="no usage in output",
    )
    unavailable = [kw for _lvl, name, kw in events if name == "afriend.friend.usage.recorded"]
    assert unavailable == [
        {"friend": "pi-ops-1", "provider": "pi", "round": 1, "usage_unavailable": True}
    ]
    assert ("afriend.friend.usage_unavailable.total", 1, {"provider": "pi"}) in counters
    # The free-text reason is not a metric or event field.
    assert "no usage in output" not in str(events)


def test_round_claims_count_only_what_the_round_added(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[tuple[str, dict[str, Any]]] = []
    counters: list[tuple[str, int | float, dict[str, Any]]] = []

    class _Logger:
        def info(self, name: str, **kwargs: Any) -> None:
            events.append((name, kwargs))

    class _Counter:
        def __init__(self, name: str) -> None:
            self.name = name

        def inc(self, amount: int | float, **attrs: Any) -> None:
            counters.append((self.name, amount, attrs))

    fake = types.SimpleNamespace(
        __version__="0.12.0",
        setup_telemetry=lambda cfg=None: None,
        get_logger=lambda name: _Logger(),
        counter=lambda name, **kw: _Counter(name),
    )
    monkeypatch.setattr(telemetry, "_load_backend", lambda: fake)
    assert telemetry.init_from_env({"AFRIEND_TELEMETRY": "1"}) is True
    telemetry.record_round_claims(
        "run-1",
        round_no=1,
        kind="critique",
        claims_total=5,
        severity_added={"high": 2, "medium": 1},
    )
    telemetry.record_round_claims(
        "run-1",
        round_no=2,
        kind="judging",
        claims_total=5,
        severity_added={},
        states_now={"settled-upheld": 2, "contested": 1, "unproven": 2},
    )
    added = [
        (attrs["severity"], amount)
        for name, amount, attrs in counters
        if name == "afriend.claims.added"
    ]
    assert added == [("high", 2), ("medium", 1)]
    judged = [
        kw for name, kw in events if name == "afriend.round.claims" and kw["kind"] == "judging"
    ]
    assert judged[0]["states"] == {"contested": 1, "settled-upheld": 2, "unproven": 2}
    assert judged[0]["severity_added"] == {}


def _capturing_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[list[tuple[str, dict[str, Any]]], list[tuple[str, int | float, dict[str, Any]]]]:
    """A fake backend recording every event and counter call."""
    events: list[tuple[str, dict[str, Any]]] = []
    counters: list[tuple[str, int | float, dict[str, Any]]] = []

    class _Logger:
        def info(self, name: str, **kwargs: Any) -> None:
            events.append((name, kwargs))

        def warning(self, name: str, **kwargs: Any) -> None:
            events.append((name, kwargs))

    class _Counter:
        def __init__(self, name: str) -> None:
            self.name = name

        def inc(self, amount: int | float, **attrs: Any) -> None:
            counters.append((self.name, amount, attrs))

        def observe(self, value: float, **attrs: Any) -> None:
            counters.append((self.name, value, attrs))

    fake = types.SimpleNamespace(
        __version__="0.12.0",
        setup_telemetry=lambda cfg=None: None,
        get_logger=lambda name: _Logger(),
        counter=lambda name, **kw: _Counter(name),
        histogram=lambda name, **kw: _Counter(name),
    )
    monkeypatch.setattr(telemetry, "_load_backend", lambda: fake)
    assert telemetry.init_from_env({"AFRIEND_TELEMETRY": "1"}) is True
    return events, counters


def test_resolve_records_each_resolution_and_what_it_left_open(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`afriend resolve` on the command line: one event per claim resolved."""
    from afriend.commands.resolve import cmd_resolve
    from afriend.ledger import Claim, Ledger

    events, counters = _capturing_backend(monkeypatch)
    run = tmp_path / "run-resolve"
    run.mkdir()
    (run / "run.json").write_text(json.dumps({"rounds_run": 1}), encoding="utf-8")
    ledger = Ledger(run / "claims.jsonl")
    for index in (1, 2):
        ledger.append(
            Claim(
                id=f"c-000{index}@1",
                supersedes=None,
                origin=["fake/security"],
                lens="security",
                round=1,
                advisory=False,
                severity="high",
                claim="a problem",
                location="auth.py:2",
                evidence="auth.py:2 demonstrates the problem",
                failure_scenario="untrusted input reaches handler",
                suggested_fix="validate before dispatch",
            )
        )
    args = build_parser().parse_args(
        [
            "resolve",
            str(run),
            "--claim",
            "c-0001@1",
            "--disposition",
            "accepted-risk",
            "--evidence",
            "auth.py:2",
        ]
    )

    assert cmd_resolve(args) == 1  # one claim still blocks

    recorded = [kw for name, kw in events if name == "afriend.resolve.claim.recorded"]
    assert recorded == [
        {
            "run_id": "run-resolve",
            "disposition": "accepted-risk",
            "verified": "unverifiable",
            "interactive": False,
            "unresolved_after": 1,
            "gate_clear": False,
        }
    ]
    assert (
        "afriend.resolve.claims.total",
        1,
        {"disposition": "accepted-risk", "verified": "unverifiable"},
    ) in counters


def test_export_records_size_and_destination(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`afriend export`: one event naming the run, the size, and where it went."""
    from afriend import cli
    from afriend.commands.export import cmd_export

    artifact = tmp_path / "spec.md"
    artifact.write_text("# spec\n\nA design with problems.\n", encoding="utf-8")
    fake = Path(__file__).parent / "fake_friend.py"
    monkeypatch.setenv("AF_FAKE_FRIEND", f"{sys.executable} {fake}")
    monkeypatch.setenv("AFRIEND_TELEMETRY", "0")
    assert (
        cli.main(["run", str(artifact), "--friend", "fake:good", "--out", str(tmp_path / "runs")])
        == 0
    )
    (run,) = (tmp_path / "runs").iterdir()
    capsys.readouterr()

    events, counters = _capturing_backend(monkeypatch)
    root = str(tmp_path / "runs")
    target = tmp_path / "review.json"

    assert cmd_export(build_parser().parse_args(["export", run.name, "--out", root])) == 0
    printed = len(capsys.readouterr().out.encode("utf-8"))
    assert printed > 0
    assert (
        cmd_export(
            build_parser().parse_args(["export", run.name, "--out", root, "--output", str(target)])
        )
        == 0
    )
    on_disk = target.stat().st_size

    finished = [kw for name, kw in events if name == "afriend.export.finished"]
    assert [(kw["run_id"], kw["wrote_file"]) for kw in finished] == [
        (run.name, False),
        (run.name, True),
    ]
    assert (finished[0]["bytes_out"], finished[1]["bytes_out"]) == (printed, on_disk)
    assert ("afriend.exports.total", 1, {"output": "stdout"}) in counters
    assert ("afriend.exports.total", 1, {"output": "file"}) in counters
