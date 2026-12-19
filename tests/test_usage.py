"""Token usage read from each friend CLI's own output (#6).

Every expected number below is arithmetic on a captured fixture, never a
guess at what a CLI might print. The normalized fields mean the same thing
for every adapter:

* ``input_tokens``      -- every prompt token, cached or not;
* ``cache_read_tokens`` -- the cached part of ``input_tokens`` (a SUBSET,
  never added on top: issue #8's first draft double-counted it);
* ``output_tokens``     -- everything generated, reasoning included;
* ``total_tokens``      -- ``input_tokens + output_tokens``.

`opencode_step_finish_usage.ndjson` and `pi_turn_end_usage.ndjson` were
trimmed on 2026-12-19 from real raw captures in a local run store: the
usage-bearing events only, message text removed, every number untouched.
"""

from pathlib import Path

import pytest

from afriend import usage
from afriend.adapters import load_adapters
from afriend.errors import UsageError
from afriend.paths import ADAPTER_DIR

FIXTURES = Path(__file__).parent / "fixtures"
REGISTRY = load_adapters(ADAPTER_DIR)


def _extract(cli: str, fixture: str) -> tuple[dict | None, str | None]:
    raw = (FIXTURES / fixture).read_text(encoding="utf-8")
    return usage.extract(raw, REGISTRY[cli].usage)


def _tokens(input_tokens, cache_read, output):
    return {
        "input_tokens": input_tokens,
        "cache_read_tokens": cache_read,
        "output_tokens": output,
        "total_tokens": input_tokens + output,
    }


def test_every_shipped_adapter_declares_a_usage_source_or_says_why_not():
    """Silence is not allowed: an adapter either names where its usage lives
    or states why it cannot, so `null` in run.json always has a reason."""
    for name, adapter in REGISTRY.items():
        spec = adapter.usage
        assert spec is not None, f"{name} declares no [usage] table"
        assert bool(spec.unavailable) != bool(spec.input or spec.output), name


@pytest.mark.parametrize(
    ("cli", "fixture", "expected"),
    [
        # claude: input_tokens excludes BOTH cache kinds, so input is all three.
        ("claude", "claude_stdout_captured.json", _tokens(2 + 17381 + 15908, 15908, 11)),
        (
            "claude",
            "claude_structured_output_captured.json",
            _tokens(2 + 7809 + 47943, 47943, 4698),
        ),
        # codex: OpenAI semantics, cached_input_tokens is already inside input.
        ("codex", "codex_stdout_captured.jsonl", _tokens(16834, 11008, 11)),
        ("codex", "codex_progress_then_findings.ndjson", _tokens(546227, 461568, 7110)),
        # agy: cache_read_tokens is larger than input_tokens, so it cannot
        # be a subset of it; its own total_tokens omits the cache.
        ("agy", "agy_success_response_ok.ndjson", _tokens(16464, 0, 91)),
        ("agy", "agy_error_captured.ndjson", _tokens(86639 + 438873, 438873, 16061)),
        # pi: one turn_end per model call, summed. message_start/_update/_end
        # repeat the same numbers and must not be counted again.
        ("pi", "pi_success_findings.ndjson", _tokens(2000, 0, 60)),
        ("pi", "pi_thinking_then_text.ndjson", _tokens(4000, 0, 120)),
        ("pi", "pi_turn_end_usage.ndjson", _tokens(304194, 230400, 11403)),
        # opencode: part.tokens per step_finish; input excludes cache and
        # output excludes reasoning.
        (
            "opencode",
            "opencode_step_finish_usage.ndjson",
            _tokens(13772 + 6016 + 3330 + 23552, 6016 + 23552, 63 + 3756 + 97 + 3182),
        ),
    ],
)
def test_fixture_usage(cli, fixture, expected):
    found, reason = _extract(cli, fixture)
    assert reason is None
    assert found == expected


def test_pi_total_matches_the_cli_own_total_over_a_real_multi_turn_capture():
    """pi states totalTokens = input + output + cacheRead per turn, which is
    the cross-check that cacheRead is NOT already inside pi's `input`."""
    found, _ = _extract("pi", "pi_turn_end_usage.ndjson")
    assert found is not None
    assert found["total_tokens"] == 315597


def test_a_reported_zero_is_zero_not_unknown():
    found, reason = _extract("pi", "pi_failure_auth.ndjson")
    assert reason is None
    assert found == _tokens(0, 0, 0)


@pytest.mark.parametrize(
    ("cli", "fixture"),
    [
        ("codex", "codex_usage_limit.ndjson"),
        ("opencode", "opencode_text_findings.ndjson"),
        # The older opencode fixture keeps tokens at the event's top level;
        # every real capture puts them under part.tokens. It matches nothing,
        # and that reads as "not reported", never as zero.
        ("opencode", "opencode_step_finish_only.ndjson"),
    ],
)
def test_output_without_a_usage_event_is_unreported_not_zero(cli, fixture):
    found, reason = _extract(cli, fixture)
    assert found is None
    assert reason == usage.NOT_REPORTED


@pytest.mark.parametrize(
    ("cli", "fixture"),
    [
        ("kimi", "kimi_success_findings.ndjson"),
        ("omp", "omp_text_findings.ndjson"),
        ("ollama", "opencode_text_findings.ndjson"),
    ],
)
def test_adapters_without_a_proven_usage_shape_are_flagged(cli, fixture):
    found, reason = _extract(cli, fixture)
    assert found is None
    assert reason == REGISTRY[cli].usage.unavailable
    assert cli in reason


def test_no_spec_at_all_is_unavailable():
    assert usage.extract('{"usage": {"input_tokens": 3}}', None) == (None, usage.NO_SOURCE)


def test_unparseable_and_hostile_output_never_raises():
    spec = REGISTRY["codex"].usage
    for raw in ("", "not json", "[1,2]", '{"type":"turn.completed","usage":[]}', "{" * 5000):
        assert usage.extract(raw, spec) == (None, usage.NOT_REPORTED)
    bad = '{"type":"turn.completed","usage":{"input_tokens":true,"output_tokens":-4}}'
    assert usage.extract(bad, spec) == (None, usage.NOT_REPORTED)


def test_fake_friend_spec_sums_steps():
    raw = (
        '{"findings": []}\n'
        '{"type":"fake.usage","usage":{"input_tokens":10,"cache_read_tokens":4,"output_tokens":2}}\n'
        '{"type":"fake.usage","usage":{"input_tokens":5,"cache_read_tokens":1,"output_tokens":1}}\n'
    )
    assert usage.extract(raw, usage.spec_for("fake", REGISTRY)) == (_tokens(15, 5, 3), None)


@pytest.mark.parametrize(
    "table",
    [
        "not a table",
        {"input": "usage.x"},
        {"input": ["usage.x"], "bogus": 1},
        {"input": ["usage.x"], "match": "turn"},
        {"match_field": "type", "input": ["usage.x"]},
        {"input": ["usage.x"], "unavailable": "and yet"},
        {"output": ["usage.y"]},
        {"unavailable": ""},
        {},
    ],
)
def test_malformed_usage_tables_are_refused(table):
    with pytest.raises(UsageError):
        usage.parse_usage(table, source="x.toml")


def _row(name, status="ok", round_no=1, **extra):
    return {"name": name, "round": round_no, "status": status, **extra}


def test_summary_totals_distinguish_unknown_from_zero():
    rows = [
        _row("a", usage=_tokens(100, 40, 10)),
        _row("a", round_no=2, usage=_tokens(50, 0, 5)),
        _row("b", usage=None, usage_unavailable="kimi reports no usage"),
        _row("c", usage=_tokens(0, 0, 0)),
        _row("d", status="skipped: disabled"),
        _row("e"),  # written before usage was recorded
    ]
    summary = usage.summarize(rows)
    assert summary["input_tokens"] == 150
    assert summary["cache_read_tokens"] == 40
    assert summary["output_tokens"] == 15
    assert summary["total_tokens"] == 165
    assert summary["reported"] == 3
    assert summary["unreported"] == 2
    assert summary["complete"] is False
    assert summary["by_friend"]["a"]["total_tokens"] == 165
    assert summary["by_friend"]["c"]["total_tokens"] == 0
    assert summary["by_friend"]["b"]["total_tokens"] is None
    assert "d" not in summary["by_friend"]


def test_summary_with_nothing_reported_is_null_not_zero():
    summary = usage.summarize([_row("b", usage=None, usage_unavailable="x")])
    assert summary["total_tokens"] is None
    assert summary["reported"] == 0
    assert summary["complete"] is False


def test_row_usage_validation_accepts_old_and_new_rows_and_refuses_garbage():
    assert usage.row_usage_error(_row("old")) is None
    assert usage.row_usage_error(_row("n", usage=_tokens(1, 0, 1))) is None
    assert usage.row_usage_error(_row("n", usage=None, usage_unavailable="why")) is None
    assert usage.row_usage_error(_row("n", usage={"input_tokens": 1})) is not None
    assert usage.row_usage_error(_row("n", usage={**_tokens(1, 0, 1), "input_tokens": -1}))
    assert usage.row_usage_error(_row("n", usage={**_tokens(1, 0, 1), "output_tokens": True}))
    assert usage.row_usage_error(_row("n", usage=None, usage_unavailable=3)) is not None
    assert usage.row_usage_error(_row("n", usage=None)) is not None
    assert usage.row_usage_error(_row("n", usage=[])) is not None


def test_saved_rows_with_and_without_usage_pass_the_resume_contract():
    from afriend.runmeta_contract import normalize_friend_rows

    base = {"model": None, "effort": None}
    old = _row("a", **base)
    new = _row("a", round_no=2, usage=_tokens(5, 1, 2), **base)
    assert normalize_friend_rows([old, new], {"a"}) == [old, new]
    with pytest.raises(UsageError, match="usage"):
        normalize_friend_rows([_row("a", usage={"input_tokens": "9"}, **base)], {"a"})
