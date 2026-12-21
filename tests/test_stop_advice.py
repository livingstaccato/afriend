"""What afriend tells the operator to do after a run stops, and the fact the
advice rests on: `afriend run --resume` refuses every terminal run."""

from pathlib import Path

import pytest

from afriend import stopadvice
from afriend.commands.checkpoint import validate_lifecycle_and_snapshot
from afriend.commands.exits import decide_exit
from afriend.commands.runmeta_outcome import _terminal_event_summary
from afriend.errors import UsageError
from afriend.outcomes import StopReason, terminal_outcome

FINAL = ("max-tokens", "max-calls", "max-wall-clock", "max-loop-iterations", "interrupted")


def _outcome(reason: str):
    kwargs: dict = {
        "mode": "loop",
        "converged": False,
        "loop_exhausted": reason == "max-loop-iterations",
        "budget_reason": None,
        "blocking_ids": [],
        "any_success": True,
        "unresolved": False,
    }
    if reason in {"max-tokens", "max-calls", "max-wall-clock"}:
        kwargs["budget_reason"] = f"--{reason}=5 reached before round 2"
    if reason == "interrupted":
        kwargs["abort_signum"] = 15
    return terminal_outcome(**kwargs)


@pytest.mark.parametrize("reason", FINAL)
def test_resume_refuses_every_ceiling_and_signal_stop(tmp_path: Path, reason: str) -> None:
    outcome = _outcome(reason)
    assert outcome.stop_reason.value == reason
    meta = outcome.apply({"mode": "loop"})
    with pytest.raises(UsageError, match="cannot resume"):
        validate_lifecycle_and_snapshot(meta, run_dir=tmp_path)


@pytest.mark.parametrize("reason", FINAL)
def test_the_finished_event_says_retry_not_resume(reason: str) -> None:
    assert _terminal_event_summary(reason) == ("incomplete", "retry")


def test_every_final_stop_is_a_stop_reason() -> None:
    assert frozenset(FINAL) == stopadvice.FINAL_STOPS
    assert {reason.value for reason in StopReason} >= stopadvice.FINAL_STOPS


@pytest.mark.parametrize(
    ("reason", "meta", "expected"),
    [
        (
            "max-tokens",
            {"token_budget": {"max_tokens": 5_000}},
            "start a new run with a higher `--max-tokens` than 5,000, or with none",
        ),
        (
            "max-calls",
            {"invocation": {"max_calls": 12}},
            "start a new run with a higher `--max-calls` than 12",
        ),
        (
            "max-calls",
            {"invocation": {"max_calls": None}},
            "start a new run with a higher `--max-calls`",
        ),
        (
            "max-wall-clock",
            {"invocation": {"max_wall_clock": 7_200}},
            "start a new run with a higher `--max-wall-clock` than 7,200 seconds",
        ),
        (
            "max-loop-iterations",
            {"invocation": {"max_loop_iterations": 3}},
            "start a new run with a higher `--max-loop-iterations` than 3",
        ),
        ("interrupted", {}, "run the review again with `afriend run`"),
    ],
)
def test_each_final_stop_names_what_works_instead(reason, meta, expected) -> None:
    advice = stopadvice.for_run({"stop_reason": reason, **meta})
    assert advice is not None
    assert expected in advice
    assert "cannot be resumed" in advice
    assert "--resume" not in advice


@pytest.mark.parametrize("reason", ["completed", "gate-blocked", "incomplete", "runtime-error"])
def test_other_stops_get_no_advice(reason: str) -> None:
    assert stopadvice.for_run({"stop_reason": reason}) is None
    assert stopadvice.status_next({"stop_reason": reason}, "inspect_report") == (
        "inspect_report",
        None,
    )


def test_status_rewrites_an_old_resume_for_a_final_stop() -> None:
    """Runs written before this fix recorded `resume` in their event."""
    action, step = stopadvice.status_next(
        {"stop_reason": "max-calls", "invocation": {"max_calls": 4}}, "resume"
    )
    assert action == "retry"
    assert step is not None and "`--max-calls` than 4" in step


def test_a_signal_stop_tells_the_operator_to_run_again(capsys) -> None:
    outcome = _outcome("interrupted")
    assert decide_exit(outcome) == 128 + 15
    err = capsys.readouterr().err
    assert "aborted by signal 15" in err
    assert "run the review again with `afriend run`" in err
    assert StopReason.INTERRUPTED.value == "interrupted"
