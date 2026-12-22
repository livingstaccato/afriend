"""Issue #11: pi's context-window overflow is named, and treated as final.

pi ends an over-long prompt with `stopReason: "length"` turns and a failed
`compaction_end` (reason "overflow", willRetry false, errorMessage). That
matched neither of pi's envelope rules, so the friend was reported as "the
adapter may need an envelope path" -- the wrong diagnosis -- and was sent
the same (and then a larger) prompt again every round.

The fixture follows the event sequence in the issue: three assistant
`message_end`s ending "length" with usage.input 187369, a "pending" one,
then compaction_start/compaction_end for the overflow and agent_settled.
"""

from pathlib import Path
import sys

import pytest

from afriend import envelopes, spawn
from afriend.adapters import load_adapters
from afriend.errors import UsageError
from afriend.failures import RepeatTracker
from afriend.paths import ADAPTER_DIR

FIXTURES = Path(__file__).resolve().parent / "fixtures"
OVERFLOW = FIXTURES / "pi_context_overflow.ndjson"


@pytest.fixture
def pi():
    return load_adapters(ADAPTER_DIR)["pi"]


def _replay(tmp_path: Path, fixture: Path, adapter) -> spawn.SpawnResult:
    """Run a process that prints `fixture` and exits 0, as pi's JSON mode does."""
    return spawn.run_process(
        [sys.executable, "-c", f"import sys; sys.stdout.write(open({str(fixture)!r}).read())"],
        None,
        30,
        tmp_path,
        envelope=adapter.envelope,
        structured_output=adapter.structured_output,
    )


def test_the_overflow_is_reported_as_a_context_window_failure(tmp_path, pi):
    result = _replay(tmp_path, OVERFLOW, pi)

    # pi exits 0. Under load the runner may stop the replay itself once it
    # has seen `agent_settled`, the terminal event; either way, the exit is
    # not the failure.
    assert result.exit_code == 0 or result.stopped_after_answer
    assert result.failure_reason is not None
    assert result.failure_reason == (
        "prompt exceeded the model's context window (input 187369 tokens)"
    )
    # pi's own sentence travels beside it, as every provider error does.
    assert result.provider_error is not None
    assert result.provider_error.startswith("Context overflow recovery failed")
    assert "envelope path" not in result.failure_reason
    assert result.deterministic == spawn.DETERMINISTIC_CONTEXT_OVERFLOW


def test_the_overflow_disables_the_friend_after_one_round(tmp_path, pi):
    tracker = RepeatTracker()
    tracker.record("pi-ops-0", _replay(tmp_path, OVERFLOW, pi))

    assert tracker.is_disabled("pi-ops-0")
    assert "context window" in tracker.note("pi-ops-0")


def test_without_usage_the_diagnostic_omits_the_token_count(tmp_path, pi):
    lines = [
        line for line in OVERFLOW.read_text().splitlines(keepends=True) if '"usage"' not in line
    ]
    fixture = tmp_path / "no-usage.ndjson"
    fixture.write_text("".join(lines))
    result = _replay(tmp_path, fixture, pi)

    assert result.failure_reason is not None
    assert result.failure_reason == "prompt exceeded the model's context window"


@pytest.mark.parametrize(
    "fixture",
    ["pi_success_findings.ndjson", "pi_turn_aborted.ndjson", "pi_failure_auth.ndjson"],
)
def test_other_endings_are_not_mistaken_for_an_overflow(tmp_path, pi, fixture):
    result = _replay(tmp_path, FIXTURES / fixture, pi)

    assert result.deterministic is None
    assert "context window" not in (result.failure_reason or "")


def test_a_length_turn_is_still_never_accepted_as_the_answer(pi):
    """pi.toml's note on the answer rule: a length-truncated turn can carry
    text that parses as findings, and accepting it would merge a silent
    subset exactly when the run degraded. Only "stop" is an answer."""
    stream = OVERFLOW.read_text().replace(
        '"content":[],',
        '"content":[{"type":"text","text":"{\\"findings\\": []}"}],',
    )
    assert envelopes.unwrap_envelope_answers(stream, pi.envelope) == []


def test_a_recovered_overflow_is_not_a_failure(tmp_path, pi):
    """compaction that succeeds carries no errorMessage, and pi then answers."""
    answer = (FIXTURES / "pi_success_findings.ndjson").read_text()
    recovered = (
        '{"type":"compaction_start","reason":"overflow"}\n'
        '{"type":"compaction_end","reason":"overflow","aborted":false,"willRetry":true}\n'
    )
    fixture = tmp_path / "recovered.ndjson"
    fixture.write_text(recovered + answer)
    result = _replay(tmp_path, fixture, pi)

    assert result.failure_reason is None
    assert result.deterministic is None


def test_kind_is_only_accepted_on_error_rules():
    with pytest.raises(UsageError, match="kind"):
        envelopes.parse_envelope(
            {
                "kind": "ndjson",
                "rules": [{"type": "x", "field": "y", "kind": "context-overflow"}],
            }
        )


def test_an_unknown_error_rule_kind_is_refused():
    with pytest.raises(UsageError, match="kind"):
        envelopes.parse_envelope(
            {
                "kind": "ndjson",
                "error_rules": [{"type": "x", "field": "y", "kind": "overflowish"}],
            }
        )
