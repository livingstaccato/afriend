"""Observational model and usage readers never cost a friend its answer
(review r015 B2 c-0001/c-0002/c-0006).

A valid JSON line need not be an object: `["thread.started"]` or the scalar
`"turn_context"` passes the substring prefilter, parses, and used to reach
`event.get` -- an AttributeError raised after the friend had answered.
"""

import json

import pytest

from afriend import sessionusage
from afriend.dispatch import observe_session_log

THREAD = "01a088b3-28b4-7260-ae74-877096a30aed"
STARTED = json.dumps({"type": "thread.started", "thread_id": THREAD})
TURN = json.dumps({"type": "turn_context", "payload": {"model": "gpt-6-astra"}})
NOT_OBJECTS = ('["thread.started"]', '"thread.started"', '["turn_context"]', '"turn_context"')


@pytest.mark.parametrize("junk", NOT_OBJECTS)
def test_a_non_object_line_does_not_hide_codex_s_thread(junk):
    assert sessionusage.thread_id(f"{junk}\n{STARTED}\n") == THREAD


@pytest.mark.parametrize("junk", NOT_OBJECTS)
def test_a_non_object_rollout_line_does_not_hide_the_model(tmp_path, junk):
    home = tmp_path / "codex"
    day = home / "sessions" / "2026" / "09" / "09"
    day.mkdir(parents=True)
    (day / f"rollout-2026-09-09T17-23-57-{THREAD}.jsonl").write_text(f"{junk}\n{TURN}\n")
    log = sessionusage.codex_model_log(home, f"{junk}\n{STARTED}\n")
    assert "gpt-6-astra" in log


@pytest.mark.parametrize("junk", ['["session.resume_hint"]', '"session.resume_hint"'])
def test_a_non_object_line_does_not_break_kimi_s_session_id(junk):
    assert sessionusage.session_id(f"{junk}\n") is None


class _Broken:
    def usage_log(self, *_args):
        raise AttributeError("a reader bug")


def test_a_failing_session_log_reader_is_recorded_not_raised():
    log, error = observe_session_log(_Broken(), None, "answer", {})
    assert log == ""
    assert error is not None and "AttributeError" in error


def test_a_session_log_that_could_not_be_read_is_the_row_s_reason():
    from afriend.adapters import load_adapters
    from afriend.paths import ADAPTER_DIR
    from afriend.reportedmodel import observed_fields

    spec = load_adapters(ADAPTER_DIR)["codex"].reported_model
    failure = "reading this run's session log failed (AttributeError)"
    _usage, reported = observed_fields(STARTED, "", failure, None, spec)
    assert reported == {"reported_model": None, "reported_model_unavailable": failure}


def test_an_extractor_that_raises_is_recorded_not_raised(monkeypatch):
    from afriend import reportedmodel, usage

    def boom(*_args):
        raise AttributeError("extractor bug")

    monkeypatch.setattr(usage, "row_fields", boom)
    monkeypatch.setattr(reportedmodel, "row_fields", boom)
    token_usage, reported = reportedmodel.observed_fields(STARTED, "", None, None, None)
    assert token_usage["usage"] is None and "AttributeError" in token_usage["usage_unavailable"]
    assert reported["reported_model"] is None
    assert "AttributeError" in reported["reported_model_unavailable"]
