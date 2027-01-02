"""Predicting a friend's token usage from the run store's history (#7)."""

import io
import json
from pathlib import Path
import sys
import time

import pytest

from afriend import estimate
from afriend.adapters import FriendSpec
from afriend.progress import Progress

SPEC = FriendSpec(
    name="codex-security-0",
    cli="codex",
    lens="security",
    model="gpt-6",
    effort="high",
    scope="doc",
    timeout=60,
)


def _write_run(
    root: Path,
    index: int,
    friends: list[tuple[FriendSpec, int | None]],
    *,
    artifact_bytes: int | None = 1000,
    round_no: int = 1,
    status: str = "ok",
) -> Path:
    """A minimal run.json in the shape finish_run writes."""
    run_dir = root / f"run-20261201T{index:06d}-{index:08x}"
    run_dir.mkdir(parents=True)
    meta: dict = {
        "schema_version": 5,
        "roster": [{"name": spec.name, "lens": spec.lens} for spec, _ in friends],
        "friends": [
            {
                "name": spec.name,
                "cli": spec.cli,
                "model": spec.model,
                "effort": spec.effort,
                "declared_scope": spec.scope,
                "round": round_no,
                "status": status,
                **(
                    {
                        "usage": {
                            "input_tokens": total - 10,
                            "cache_read_tokens": None,
                            "output_tokens": 10,
                            "total_tokens": total,
                        }
                    }
                    if total is not None
                    else {"usage": None, "usage_unavailable": "x"}
                ),
            }
            for spec, total in friends
        ],
    }
    if artifact_bytes is not None:
        meta["artifact_bytes"] = artifact_bytes
    (run_dir / "run.json").write_text(json.dumps(meta))
    return run_dir


def test_no_history_means_no_estimate(tmp_path):
    history = estimate.load_history(tmp_path / "absent")
    result = estimate.estimate(SPEC, 2000, history)
    assert result.tokens is None
    assert estimate.describe(result) == "no estimate yet"


def test_exact_identity_needs_three_samples_and_scales_with_artifact_size(tmp_path):
    _write_run(tmp_path, 1, [(SPEC, 4000)])
    _write_run(tmp_path, 2, [(SPEC, 5000)])
    two = estimate.estimate(SPEC, 2000, estimate.load_history(tmp_path))
    assert two.tokens is None
    _write_run(tmp_path, 3, [(SPEC, 6000)])
    three = estimate.estimate(SPEC, 2000, estimate.load_history(tmp_path))
    # median 5 tokens per artifact byte, times a 2,000-byte artifact; the
    # quartiles of 4, 5 and 6 are 4.5 and 5.5
    assert three.tokens == 10000
    assert (three.low, three.high) == (9000, 11000)
    assert three.basis == "exact"
    assert three.samples == 3
    assert estimate.describe(three) == "~9,000\u201311,000 tokens (3 past runs)"


def test_falls_back_to_cli_and_model_and_says_so(tmp_path):
    other_lens = FriendSpec(**{**SPEC.__dict__, "lens": "ops", "name": "codex-ops-0"})
    other_model = FriendSpec(**{**SPEC.__dict__, "model": "gpt-5", "name": "codex-x"})
    for index in range(1, 4):
        _write_run(tmp_path, index, [(other_lens, 3000), (other_model, 99000)])
    _write_run(tmp_path, 4, [(SPEC, 1000)])
    result = estimate.estimate(SPEC, 1000, estimate.load_history(tmp_path))
    assert result.basis == "cli+model"
    assert result.tokens == 3000
    # rates 3, 3, 3 and 1 tokens per byte: the quartiles are 2.5 and 3
    assert (result.low, result.high) == (2500, 3000)
    assert result.samples == 4
    assert result.exact_samples == 1
    text = estimate.describe(result)
    assert text.startswith("~2,500\u20133,000 tokens (codex+gpt-6 history only")
    assert "codex+gpt-6 history only" in text
    assert "1 with this lens/effort/scope" in text


def _rates_history(rates):
    return [
        estimate.Sample(SPEC.cli, SPEC.model, SPEC.lens, SPEC.effort, SPEC.scope, rate)
        for rate in rates
    ]


def test_the_range_is_the_interquartile_range_of_the_recent_samples():
    # Newest first, as load_history returns them: twenty recent samples count,
    # and the older outliers behind them do not.
    recent = [float(n) for n in range(1, 21)]
    history = _rates_history([*recent, 1000.0, 0.001])
    result = estimate.estimate(SPEC, 100, history)
    assert result.samples == 20
    # inclusive quartiles of 1..20 are 5.75, 10.5 and 15.25 tokens per byte
    assert (result.low, result.tokens, result.high) == (580, 1000, 1500)
    assert result.low <= result.tokens <= result.high
    assert estimate.describe(result) == "~580\u20131,500 tokens (20 past runs)"


def test_a_spread_that_rounds_to_one_figure_is_shown_as_one_figure():
    result = estimate.estimate(SPEC, 1000, _rates_history([3.0, 3.0, 3.0, 3.0]))
    assert (result.low, result.tokens, result.high) == (3000, 3000, 3000)
    assert estimate.describe(result) == "~3,000 tokens (4 past runs)"


def test_a_range_is_never_inverted_or_negative_whatever_the_samples():
    for rates in ([0.0, 0.0, 0.0], [0.0, 5.0, 9.0], [100.0, 0.1, 100.0], [2.0, 2.0, 40.0]):
        result = estimate.estimate(SPEC, 777, _rates_history(rates))
        assert 0 <= result.low <= result.tokens <= result.high


def test_only_critique_rows_with_reported_usage_count(tmp_path):
    for index in range(1, 4):
        _write_run(tmp_path, index, [(SPEC, None)])
    for index in range(4, 7):
        _write_run(tmp_path, index, [(SPEC, 9000)], round_no=2)
    for index in range(7, 10):
        _write_run(tmp_path, index, [(SPEC, 9000)], artifact_bytes=None)
    assert estimate.estimate(SPEC, 1000, estimate.load_history(tmp_path)).tokens is None


def test_failed_and_zero_token_critiques_are_not_samples(tmp_path):
    """A failed or timed-out round 1 can still carry usage; it is not what a
    completed critique costs, and would drag the range down (or up)."""
    for index in range(1, 4):
        _write_run(tmp_path, index, [(SPEC, 5000)])
    for index in range(4, 8):
        _write_run(tmp_path, index, [(SPEC, 40)], status="failed: timed out after 60s")
    for index in range(8, 12):
        _write_run(tmp_path, index, [(SPEC, 0)])
    result = estimate.estimate(SPEC, 1000, estimate.load_history(tmp_path))
    assert (result.low, result.tokens, result.high, result.samples) == (5000, 5000, 5000, 3)


def test_ok_with_diagnostics_still_counts(tmp_path):
    for index in range(1, 4):
        _write_run(tmp_path, index, [(SPEC, 5000)], status="ok (diagnostics: x; full text in y)")
    assert estimate.estimate(SPEC, 1000, estimate.load_history(tmp_path)).tokens == 5000


def test_an_absurd_token_count_is_skipped_not_raised(tmp_path):
    """Estimates are informational and never raise: a 400-digit total used to
    raise OverflowError while dividing, and a merely huge one overflowed the
    prediction, aborting the run before it started."""
    for index in range(1, 4):
        _write_run(tmp_path, index, [(SPEC, 10**400)], artifact_bytes=1)
    for index in range(4, 7):
        _write_run(tmp_path, index, [(SPEC, 10**300)], artifact_bytes=1)
    results = estimate.roster_estimates([SPEC], 1000, tmp_path)
    assert results[0].tokens is None


def test_scan_is_bounded_to_the_most_recent_runs(tmp_path):
    for index in range(1, 4):
        _write_run(tmp_path, index, [(SPEC, 1000)])
    for index in range(4, 4 + estimate.MAX_HISTORY_RUNS):
        _write_run(tmp_path, index, [(SPEC, 7000)])
    history = estimate.load_history(tmp_path)
    assert estimate.estimate(SPEC, 1000, history).tokens == 7000
    assert len(history) == estimate.MAX_HISTORY_RUNS


def test_current_run_is_excluded(tmp_path):
    runs = [_write_run(tmp_path, index, [(SPEC, 1000)]) for index in range(1, 4)]
    history = estimate.load_history(tmp_path, exclude=runs[-1].name)
    assert estimate.estimate(SPEC, 1000, history).tokens is None


def test_unreadable_foreign_and_partial_entries_are_skipped(tmp_path):
    for index in range(1, 4):
        _write_run(tmp_path, index, [(SPEC, 2000)])
    (tmp_path / "notes.txt").write_text("not a run")
    (tmp_path / "not-a-run").mkdir()
    (tmp_path / "not-a-run" / "run.json").write_text(json.dumps({"friends": "x"}))
    partial = tmp_path / "run-20261201T000010-0000000a"
    partial.mkdir()  # a run that died before writing run.json
    torn = _write_run(tmp_path, 11, [(SPEC, 2000)])
    (torn / "run.json").write_text('{"friends": [')
    wrong = _write_run(tmp_path, 12, [(SPEC, 2000)])
    (wrong / "run.json").write_text(json.dumps({"friends": [1, "x", {"round": "1"}], "roster": 3}))
    nested = _write_run(tmp_path, 13, [(SPEC, 2000)])
    (nested / "run.json").unlink()
    (nested / "run.json").mkdir()
    huge = _write_run(tmp_path, 14, [(SPEC, 2000)])
    (huge / "run.json").write_bytes(b" " * (estimate.MAX_RUN_JSON_BYTES + 1))
    if sys.platform != "win32":
        linked = _write_run(tmp_path, 15, [(SPEC, 2000)])
        (linked / "run.json").unlink()
        (linked / "run.json").symlink_to(tmp_path / "run-20261201T000001-00000001" / "run.json")
    history = estimate.load_history(tmp_path)
    result = estimate.estimate(SPEC, 1000, history)
    assert result.tokens == 2000
    assert result.samples == 3


@pytest.mark.posix_only(reason="POSIX permission bits make a file unreadable")
def test_permission_denied_is_skipped(tmp_path):
    for index in range(1, 4):
        _write_run(tmp_path, index, [(SPEC, 2000)])
    locked = _write_run(tmp_path, 4, [(SPEC, 2000)])
    (locked / "run.json").chmod(0)
    try:
        assert estimate.estimate(SPEC, 1000, estimate.load_history(tmp_path)).samples == 3
    finally:
        (locked / "run.json").chmod(0o600)


def test_history_scan_is_fast_enough_to_run_before_every_review(tmp_path):
    friends = [(FriendSpec(**{**SPEC.__dict__, "name": f"f{i}"}), 1000) for i in range(8)]
    for index in range(1, estimate.MAX_HISTORY_RUNS + 20):
        _write_run(tmp_path, index, friends)
    started = time.process_time()
    estimate.load_history(tmp_path)
    assert time.process_time() - started < 2.0


def test_roster_prints_per_friend_estimates_and_a_total():
    stream = io.StringIO()
    progress = Progress(stream=stream)
    known = estimate.Estimate(
        name="a", tokens=4200, samples=12, basis="exact", exact_samples=12, low=2100, high=9800
    )
    fallback = estimate.Estimate(
        name="b",
        tokens=1000,
        samples=3,
        basis="cli+model",
        exact_samples=0,
        cli="pi",
        model=None,
        low=800,
        high=1200,
    )
    unknown = estimate.Estimate(name="c", tokens=None, samples=0, basis=None, exact_samples=0)
    progress.token_estimates([known, fallback, unknown])
    text = stream.getvalue()
    assert "afriend: token estimate (informational, from past runs):" in text
    assert "afriend:   a: ~2,100\u20139,800 tokens (12 past runs)" in text
    assert "afriend:   b: ~800\u20131,200 tokens (pi+cli-default history only" in text
    assert "afriend:   c: no estimate yet" in text
    # The sum of each friend's range, not a range of the sum.
    assert (
        "afriend:   total: ~2,900\u201311,000 tokens for 2 of 3 friends (c: no estimate yet)"
        in text
    )


def test_an_estimate_without_a_range_reads_as_a_point():
    point = estimate.Estimate(name="a", tokens=4200, samples=3, basis="exact", exact_samples=3)
    assert estimate.describe(point) == "~4,200 tokens (3 past runs)"
    assert estimate.total_line([point]) == "total: ~4,200 tokens for 1 of 1 friends"


def test_roster_total_with_no_estimates_says_so():
    stream = io.StringIO()
    progress = Progress(stream=stream)
    progress.token_estimates(
        [estimate.Estimate(name="c", tokens=None, samples=0, basis=None, exact_samples=0)]
    )
    assert "afriend:   total: no estimate yet" in stream.getvalue()
