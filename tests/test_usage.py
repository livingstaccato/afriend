"""Token usage read from each friend CLI's own output (#6).

Every expected number below is arithmetic on a captured fixture, never a
guess at what a CLI might print. The normalized fields mean the same thing
for every adapter:

* ``input_tokens``      -- every prompt token, cached or not;
* ``cache_read_tokens`` -- the cached part of ``input_tokens`` (a SUBSET,
  never added on top: issue #8's first draft double-counted it);
* ``output_tokens``     -- everything generated, reasoning included;
* ``total_tokens``      -- ``input_tokens + output_tokens``.

Two more are recorded only where the CLI reports them, and are left out of the
record (not zero) where it does not (#8): ``reasoning_tokens``, a SUBSET of
``output_tokens``, and ``turns``, the number of model calls behind the run.

`opencode_step_finish_usage.ndjson` and `pi_turn_end_usage.ndjson` were
trimmed on 2026-12-19 from real raw captures in a local run store: the
usage-bearing events only, message text removed, every number untouched.
"""

import json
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


def _tokens(input_tokens, cache_read, output, reasoning=None, turns=None):
    found = {
        "input_tokens": input_tokens,
        "cache_read_tokens": cache_read,
        "output_tokens": output,
        "total_tokens": input_tokens + output,
    }
    if reasoning is not None:
        found["reasoning_tokens"] = reasoning
    if turns is not None:
        found["turns"] = turns
    return found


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
        (
            "claude",
            "claude_stdout_captured.json",
            _tokens(2 + 17381 + 15908, 15908, 11, reasoning=0, turns=1),
        ),
        (
            "claude",
            "claude_structured_output_captured.json",
            _tokens(2 + 7809 + 47943, 47943, 4698, reasoning=2170, turns=2),
        ),
        # codex: OpenAI semantics, cached_input_tokens is already inside input.
        ("codex", "codex_stdout_captured.jsonl", _tokens(16834, 11008, 11, reasoning=0)),
        (
            "codex",
            "codex_progress_then_findings.ndjson",
            _tokens(546227, 461568, 7110, reasoning=4328),
        ),
        # agy: cache_read_tokens is larger than input_tokens, so it cannot
        # be a subset of it; its own total_tokens omits the cache.
        # thinking_tokens is inside output_tokens; num_turns is its own count.
        ("agy", "agy_success_response_ok.ndjson", _tokens(16464, 0, 91, 90, 1)),
        (
            "agy",
            "agy_error_captured.ndjson",
            _tokens(86639 + 438873, 438873, 16061, 14271, 1),
        ),
        # agy 1.6.1, captured 2026-12-19: 16241 + 25 = its own total 16266.
        ("agy", "agy_result_usage_thinking.ndjson", _tokens(16241, 0, 25, 23, 1)),
        # omp 19.8.2: pi's turn_end shape, `input` excludes the cache (the
        # second run's 2049 + 34 + 84784 = its totalTokens 86867) and the
        # reasoning field is `reasoningTokens`.
        (
            "omp",
            "omp_turn_end_usage.ndjson",
            _tokens(86833 + 2049 + 84784, 84784, 32 + 34, 30 + 32, 2),
        ),
        # ollama 0.32.14: prompt_eval_count and eval_count on the reply.
        ("ollama", "ollama_generate_schema_think.json", _tokens(23, None, 26)),
        # kimi 2.5.0: usage.record events from its session log, one per
        # model call; 40319 + 40 = kimi's own token_counting total 40359.
        ("kimi", "kimi_session_usage.jsonl", _tokens(40319, 0, 40, turns=1)),
        # pi: one turn_end per model call, summed. message_start/_update/_end
        # repeat the same numbers and must not be counted again.
        ("pi", "pi_success_findings.ndjson", _tokens(2000, 0, 60, turns=1)),
        ("pi", "pi_thinking_then_text.ndjson", _tokens(4000, 0, 120, turns=2)),
        # Eight turns, each with its own `message.usage.reasoning`
        # (91+3+19+655+19+28+1508+7045).
        ("pi", "pi_turn_end_usage.ndjson", _tokens(304194, 230400, 11403, 9368, 8)),
        # opencode: part.tokens per step_finish; input excludes cache and
        # output excludes reasoning.
        (
            "opencode",
            "opencode_step_finish_usage.ndjson",
            _tokens(
                13772 + 6016 + 3330 + 23552,
                6016 + 23552,
                63 + 3756 + 97 + 3182,
                reasoning=3756 + 3182,
            ),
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
    assert found == _tokens(0, 0, 0, turns=1)


@pytest.mark.parametrize(
    ("cli", "fixture"),
    [
        # The older opencode fixture keeps tokens at the event's top level;
        # every real capture puts them under part.tokens. Its step_finish
        # carries no counts, and that reads as "not reported", never as zero.
        ("opencode", "opencode_step_finish_only.ndjson"),
    ],
)
def test_an_event_without_counts_is_unreported_not_zero(cli, fixture):
    found, reason = _extract(cli, fixture)
    assert found is None
    assert reason == usage.NOT_REPORTED


def test_every_shipped_adapter_now_has_a_proven_usage_shape():
    """kimi (session log), omp and ollama were `unavailable` until their
    output was captured carrying counts; none is left."""
    assert [name for name, a in REGISTRY.items() if a.usage.unavailable] == []


def test_an_unavailable_declaration_is_still_reported_as_its_reason():
    spec = usage.parse_usage({"unavailable": "this CLI prints no counts"})
    assert usage.extract('{"x": 1}', spec) == (None, "this CLI prints no counts")


def test_no_spec_at_all_is_unavailable():
    assert usage.extract('{"usage": {"input_tokens": 3}}', None) == (None, usage.NO_SOURCE)


def test_unparseable_and_hostile_output_never_raises():
    spec = REGISTRY["codex"].usage
    for raw in ("", "not json", "[1,2]", "{" * 5000):
        assert usage.extract(raw, spec) == (None, usage.missing_event_reason("turn.completed"))
    assert usage.extract('{"type":"turn.completed","usage":[]}', spec) == (
        None,
        usage.NOT_REPORTED,
    )
    bad = '{"type":"turn.completed","usage":{"input_tokens":true,"output_tokens":-4}}'
    assert usage.extract(bad, spec) == (None, usage.NOT_REPORTED)


def test_fake_friend_spec_sums_steps():
    raw = (
        '{"findings": []}\n'
        '{"type":"fake.usage","usage":{"input_tokens":10,"cache_read_tokens":4,"output_tokens":2}}\n'
        '{"type":"fake.usage","usage":{"input_tokens":5,"cache_read_tokens":1,"output_tokens":1}}\n'
    )
    assert usage.extract(raw, usage.spec_for("fake", REGISTRY)) == (
        _tokens(15, 5, 3, turns=2),
        None,
    )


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
        {"input": ["a"], "output": ["b"], "scope_field": "usageScope"},
        {"input": ["a"], "output": ["b"], "scope": "turn"},
        {"input": ["a"], "output": ["b"], "scope_field": 1, "scope": "turn"},
        {"unavailable": "none", "scope_field": "s", "scope": "turn"},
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


def test_reasoning_and_turns_are_absent_not_zero_when_a_cli_does_not_report_them():
    found, _ = _extract("ollama", "ollama_generate_schema_think.json")
    assert found is not None
    assert "reasoning_tokens" not in found and "turns" not in found


def test_reasoning_larger_than_output_is_dropped_not_believed():
    raw = '{"type":"turn.completed","usage":{"input_tokens":9,"output_tokens":2,"reasoning_output_tokens":50}}'
    found, _ = usage.extract(raw, REGISTRY["codex"].usage)
    assert found == _tokens(9, None, 2)


def test_new_fields_are_summed_across_rounds_and_stay_lower_bounds():
    rows = [
        _row("a", usage=_tokens(100, 40, 10, 6, 4)),
        _row("a", round_no=2, usage=_tokens(50, 0, 5)),  # reported neither
        _row("b", usage=_tokens(10, 0, 5, 1, 2)),
    ]
    summary = usage.summarize(rows)
    assert summary["reasoning_tokens"] == 7 and summary["turns"] == 6
    assert summary["by_friend"]["a"]["reasoning_tokens"] == 6
    assert usage.summarize([_row("c", usage=_tokens(1, 0, 1))])["turns"] is None


def test_row_validation_accepts_old_rows_and_checks_the_new_fields():
    assert usage.row_usage_error(_row("n", usage=_tokens(1, 0, 4, 2, 3))) is None
    assert usage.row_usage_error(_row("n", usage=_tokens(1, 0, 4, 5)))  # reasoning > output
    assert usage.row_usage_error(_row("n", usage={**_tokens(1, 0, 4), "turns": -1}))
    assert usage.row_usage_error(_row("n", usage={**_tokens(1, 0, 4), "turns": True}))
    assert usage.row_usage_error(_row("n", usage={**_tokens(1, 0, 4), "mystery": 1}))


@pytest.mark.parametrize(
    "table",
    [
        {"input": ["usage.x"], "output": ["usage.y"], "count_turns": "yes"},
        {"input": ["usage.x"], "output": ["usage.y"], "reasoning": "usage.z"},
        {"unavailable": "no", "turns": ["num_turns"]},
    ],
)
def test_malformed_reasoning_and_turn_declarations_are_refused(table):
    with pytest.raises(UsageError):
        usage.parse_usage(table, source="x.toml")


def test_a_pre_existing_run_row_still_loads_and_reports():
    """A row written by #6 (four fields, no reasoning or turns) is valid."""
    assert usage.row_usage_error(_row("old", usage=_tokens(5, 1, 2))) is None
    assert usage.summarize([_row("old", usage=_tokens(5, 1, 2))])["total_tokens"] == 7


@pytest.mark.parametrize(
    ("cli", "fixture", "event"),
    [
        # opencode 2.1.4 exited 0 after its `text` event, before any
        # `step_finish`, in 75 of 88 captured runs (see the adapter's [usage]
        # note). The reason must say that, not "no usage reported".
        ("opencode", "opencode_exits_before_step_finish.ndjson", "step_finish"),
        ("opencode", "opencode_text_findings.ndjson", "step_finish"),
        ("codex", "codex_usage_limit.ndjson", "turn.completed"),
    ],
)
def test_a_missing_final_usage_event_is_named_not_called_unreported(cli, fixture, event):
    found, reason = _extract(cli, fixture)
    assert found is None
    assert reason == usage.missing_event_reason(event)
    assert f"no '{event}' event in this output" in reason
    assert reason != usage.NOT_REPORTED


def test_a_session_log_source_names_the_log_not_the_output():
    """kimi's counts come from its session log; a run whose log yielded no
    usage.record says that, not that kimi cut its stdout short."""
    found, reason = _extract("kimi", "kimi_success_findings.ndjson")
    assert found is None
    assert reason == usage.missing_event_reason("usage.record", usage.SESSION_LOG)
    assert "session log" in reason


def test_an_unknown_usage_source_is_refused():
    with pytest.raises(UsageError, match=r"usage\.source"):
        usage.parse_usage({"source": "elsewhere", "input": ["a"], "output": ["b"]})


def test_a_specless_whole_object_cli_keeps_the_generic_reason():
    """claude has no match event, so there is no event to name."""
    assert usage.extract('{"result": "x"}', REGISTRY["claude"].usage) == (None, usage.NOT_REPORTED)


def _kimi_record(scope, inp, out):
    line = {
        "type": "usage.record",
        "usage": {"inputOther": inp, "output": out, "inputCacheRead": 0, "inputCacheCreation": 0},
    }
    if scope is not None:
        line["usageScope"] = scope
    return json.dumps(line)


def test_kimi_counts_only_per_turn_usage_records_never_a_session_total():
    """A usage.record with any usageScope but "turn" is a figure that already
    includes the per-turn ones: summing it too would double-count."""
    raw = "\n".join(
        [
            _kimi_record("turn", 100, 10),
            _kimi_record("turn", 200, 20),
            _kimi_record("session", 300, 30),
        ]
    )
    assert usage.extract(raw, REGISTRY["kimi"].usage) == (_tokens(300, 0, 30, turns=2), None)


def test_kimi_usage_records_without_a_scope_are_still_counted():
    raw = "\n".join([_kimi_record(None, 100, 10), _kimi_record("turn", 5, 1)])
    assert usage.extract(raw, REGISTRY["kimi"].usage) == (_tokens(105, 0, 11, turns=2), None)


def test_only_out_of_scope_records_leave_usage_unreported():
    raw = _kimi_record("session", 300, 30)
    assert usage.extract(raw, REGISTRY["kimi"].usage) == (
        None,
        usage.missing_event_reason("usage.record", usage.SESSION_LOG),
    )


def test_a_session_log_cli_is_read_from_its_log_alone():
    """stdout and the session log were concatenated whatever the declared
    source, so a kimi that also printed its records would count each twice."""
    spec = load_adapters(ADAPTER_DIR)["kimi"].usage
    record = (
        '{"type":"usage.record","usage":{"inputOther":10,"output":5,'
        '"inputCacheRead":0,"inputCacheCreation":0},"usageScope":"turn"}'
    )
    found = usage.row_fields(usage.source_text(spec, record, record), spec)["usage"]
    assert found["total_tokens"] == 15 and found["turns"] == 1
    assert usage.source_text(spec, record, "") == ""
    stdout_spec = load_adapters(ADAPTER_DIR)["codex"].usage
    assert usage.source_text(stdout_spec, "out", "log") == "out"
    assert usage.source_text(None, "out", "log") == "out"
