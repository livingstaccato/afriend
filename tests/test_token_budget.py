"""The token ceiling (#22): a run's `--max-tokens` and each provider's
per-friend cap, checked before a round rather than discovered after it.

Usage only arrives when a friend's CLI finishes, so the run ceiling is a
prediction: tokens spent so far plus the next round's estimate. These tests
drive that arithmetic directly; the end-to-end tests drive the run.
"""

from afriend import outcomes
from afriend.adapters import FriendSpec
from afriend.ceilings import Budget
from afriend.failures import RepeatTracker
from afriend.tokenbudget import TokenLedger, row_tokens


def _spec(name: str, cli: str = "fake") -> FriendSpec:
    return FriendSpec(
        name=name, cli=cli, lens="ops", model=None, effort=None, scope="doc", timeout=60
    )


def _row(name: str, round_no: int, total: int | None, *, status: str = "ok") -> dict:
    usage = (
        None
        if total is None
        else {
            "input_tokens": total - 100,
            "cache_read_tokens": 0,
            "output_tokens": 100,
            "total_tokens": total,
        }
    )
    row = {"name": name, "round": round_no, "status": status, "usage": usage}
    if usage is None:
        row["usage_unavailable"] = "no token usage reported in this output"
    return row


def test_rows_are_counted_once_however_often_they_are_offered():
    """The run loop hands the ledger every row it holds at each check; a row
    must not be charged twice because it was seen twice."""
    ledger = TokenLedger(max_tokens=10_000)
    rows = [_row("a", 1, 1_000), _row("b", 1, 2_000)]
    ledger.spend(rows)
    ledger.spend(rows)
    ledger.spend([*rows, _row("a", 2, 500)])
    assert ledger.spent == 3_500
    assert ledger.by_friend == {"a": 1_500, "b": 2_000}


def test_a_skipped_friend_spends_nothing_and_an_unreported_one_marks_the_count_incomplete():
    ledger = TokenLedger(max_tokens=10_000)
    ledger.spend(
        [
            _row("a", 1, 1_000),
            _row("b", 1, None),
            _row("c", 1, None, status="skipped: disabled"),
        ]
    )
    assert ledger.spent == 1_000
    assert ledger.complete is False
    assert ledger.payload()["incomplete_friends"] == ["b"]
    assert "c" not in ledger.by_friend


def test_partial_usage_counts_what_was_reported_and_is_labelled_estimated():
    """kimi and some opencode runs report part of the picture: count what
    they reported, never invent the rest, and say the total is incomplete."""
    tokens, complete = row_tokens(
        {"usage": {"input_tokens": 700, "output_tokens": 300, "total_tokens": None}}
    )
    assert (tokens, complete) == (1_000, False)
    assert row_tokens({"usage": None}) == (0, False)


def test_the_next_round_is_refused_when_its_estimate_would_cross_the_ceiling():
    budget = Budget(max_calls=100)
    budget.tokens = TokenLedger(max_tokens=10_000)
    budget.tokens.spend([_row("a", 1, 4_000), _row("b", 1, 4_000)])
    # Two judges at this run's own 4,000 per call: 16,000 > 10,000.
    assert budget.would_exceed_tokens([_spec("a"), _spec("b")], "round 2") is True
    assert budget.exhausted_by is not None
    assert budget.exhausted_by.startswith("--max-tokens=10000 reached before round 2")
    assert "8000 tokens spent" in budget.exhausted_by
    check = budget.tokens.payload()["checks"][-1]
    assert check["result"] == "stopped"
    assert check["estimate"] == 8_000


def test_a_round_that_fits_is_dispatched_and_the_check_is_recorded():
    budget = Budget(max_calls=100)
    budget.tokens = TokenLedger(max_tokens=10_000)
    budget.tokens.spend([_row("a", 1, 2_000)])
    assert budget.would_exceed_tokens([_spec("a")], "round 2") is False
    assert budget.exhausted_by is None
    assert budget.tokens.payload()["checks"][-1]["result"] == "ok"


def test_the_critique_round_uses_the_history_estimate():
    ledger = TokenLedger(max_tokens=10_000, critique_estimates={"a": 6_000, "b": 6_000})
    estimate, missing = ledger.estimate([_spec("a"), _spec("b")], critique=True)
    assert (estimate, missing) == (12_000, [])


def test_with_no_estimate_and_no_spend_the_round_is_not_blocked_but_the_report_says_so():
    """No history and nothing spent yet: refusing would refuse every first
    run, and guessing would read as knowledge. The check is recorded as
    having had no estimate."""
    budget = Budget(max_calls=100)
    budget.tokens = TokenLedger(max_tokens=10)
    assert budget.would_exceed_tokens([_spec("a")], "round 1", critique=True) is False
    check = budget.tokens.payload()["checks"][-1]
    assert check["estimate"] is None
    assert check["result"] == "no estimate"


def test_without_history_the_run_s_own_tokens_per_call_stand_in():
    ledger = TokenLedger(max_tokens=10_000)
    ledger.spend([_row("a", 1, 3_000), _row("b", 1, 1_000)])
    # A friend with its own calls uses its own average; a new one the run's.
    estimate, missing = ledger.estimate([_spec("a"), _spec("c")], critique=False)
    assert (estimate, missing) == (5_000, [])


def test_spent_at_or_over_the_ceiling_refuses_even_without_an_estimate():
    budget = Budget(max_calls=100)
    budget.tokens = TokenLedger(max_tokens=1_000)
    budget.tokens.spend([_row("a", 1, None), _row("b", 1, 1_000)])
    assert budget.would_exceed_tokens([_spec("a")], "round 2") is True


def test_no_ceiling_never_refuses():
    budget = Budget(max_calls=100)
    budget.tokens.spend([_row("a", 1, 10**9)])
    assert budget.would_exceed_tokens([_spec("a")], "round 2") is False
    assert budget.tokens.payload()["checks"] == []


def test_a_friend_over_its_provider_cap_is_disabled_with_a_token_budget_note():
    ledger = TokenLedger(provider_caps={"pi": 1_500})
    tracker = RepeatTracker()
    ledger.spend([_row("pi-ops-0", 1, 1_600), _row("pi-sec-1", 1, 200), _row("x", 1, 9_999)])
    specs = [_spec("pi-ops-0", "pi"), _spec("pi-sec-1", "pi"), _spec("x")]
    ledger.disable_capped(specs, tracker)
    assert tracker.is_disabled("pi-ops-0")
    assert not tracker.is_disabled("pi-sec-1")
    assert not tracker.is_disabled("x")
    note = tracker.note("pi-ops-0")
    assert "1,600" in note and "1,500" in note
    assert "providers set-max-tokens" in note
    assert "failed identically" not in note
    friends = ledger.payload()["friends"]
    assert friends["pi-ops-0"] == {"spent": 1_600, "cap": 1_500, "capped": True}


def test_a_token_cap_survives_the_tracker_round_trip():
    ledger = TokenLedger(provider_caps={"pi": 10})
    tracker = RepeatTracker()
    ledger.spend([_row("pi-ops-0", 1, 20)])
    ledger.disable_capped([_spec("pi-ops-0", "pi")], tracker)
    restored = RepeatTracker.restore(tracker.snapshot())
    assert restored.is_disabled("pi-ops-0")
    assert "token budget" in restored.note("pi-ops-0")


def test_the_token_ceiling_is_its_own_stop_reason_with_exit_11():
    outcome = outcomes.terminal_outcome(
        mode="crossexam",
        converged=False,
        loop_exhausted=False,
        budget_reason="--max-tokens=10 reached before round 2 (12 tokens spent)",
        blocking_ids=[],
        any_success=True,
        unresolved=True,
    )
    assert outcome.stop_reason is outcomes.StopReason.MAX_TOKENS
    assert outcome.ceiling_hit == "max-tokens"
    assert outcome.exit_code == 11
