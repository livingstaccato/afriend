"""The model each friend's CLI named in its own output.

Every fixture is real output, trimmed: pi and claude from the author's run
store, omp/kimi/ollama from captures already in tests/fixtures, and the codex
rollout from a `codex exec` session log. The name is what the CLI said, not
proof of the backend model, and every surface must keep saying so.
"""

import dataclasses
import json
from pathlib import Path

import pytest
from report_helpers import claim, meta

from afriend import reportedmodel, sessionusage
from afriend.adapters import load_adapters
from afriend.errors import UsageError
from afriend.ledger import Verdict
from afriend.paths import ADAPTER_DIR
from afriend.providerruntime import ConfinedSetup, runtime_for
from afriend.report import render as render_review
from afriend.reviewstate import ReviewState

FIXTURES = Path(__file__).parent / "fixtures"
REGISTRY = load_adapters(ADAPTER_DIR)
THREAD = "01a088b3-28b4-7260-ae74-877096a30aed"


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def _found(cli: str, text: str) -> dict | None:
    return reportedmodel.row_fields(text, REGISTRY[cli].reported_model)["reported_model"]


def test_every_shipped_adapter_declares_a_model_source_or_says_why_not():
    for name, adapter in REGISTRY.items():
        assert adapter.reported_model is not None, f"{name} declares no [reported_model]"


@pytest.mark.parametrize(
    ("cli", "fixture", "models"),
    [
        ("omp", "omp_turn_end_usage.ndjson", ["gemini-4-neon"]),
        ("pi", "pi_turn_end_model.ndjson", ["kimi-k3-1-pro"]),
        ("claude", "claude_stdout_captured.json", ["claude-opus-5[1m]"]),
        ("claude", "claude_structured_output_captured.json", ["claude-fable-5"]),
        ("ollama", "ollama_generate_schema_think.json", ["qwen3:0.6b"]),
        ("kimi", "kimi_session_usage.jsonl", ["kimi-k3-1-pro"]),
    ],
)
def test_fixture_reported_model(cli, fixture, models):
    found = _found(cli, _fixture(fixture))
    assert found is not None
    assert found["models"] == models
    assert found["mixed"] is False
    assert found["source"]


def test_several_models_in_one_call_are_all_recorded_and_flagged():
    found = _found("claude", _fixture("claude_model_usage_two_models.json"))
    assert found["models"] == ["claude-haiku-4-5-20251001", "claude-opus-5[1m]"]
    assert found["mixed"] is True


@pytest.mark.parametrize(
    ("cli", "fixture"),
    [
        ("opencode", "opencode_step_finish_usage.ndjson"),
        ("agy", "agy_result_usage_thinking.ndjson"),
    ],
)
def test_a_cli_whose_output_names_no_model_says_so(cli, fixture):
    fields = reportedmodel.row_fields(_fixture(fixture), REGISTRY[cli].reported_model)
    assert fields["reported_model"] is None
    assert "names no model" in fields["reported_model_unavailable"]


def test_codex_stdout_alone_names_no_model():
    fields = reportedmodel.row_fields(
        _fixture("codex_thread_started.ndjson"), REGISTRY["codex"].reported_model
    )
    assert fields["reported_model"] is None
    assert "turn_context" in fields["reported_model_unavailable"]


def _codex_home(tmp_path: Path, rollout: str | None = None) -> Path:
    home = tmp_path / "codex"
    day = home / "sessions" / "2026" / "09" / "09"
    day.mkdir(parents=True)
    (day / f"rollout-2026-09-09T17-23-57-{THREAD}.jsonl").write_text(
        rollout if rollout is not None else _fixture("codex_rollout_turn_context.jsonl"),
        encoding="utf-8",
    )
    return home


def test_codex_model_is_read_from_the_rollout_its_stdout_names(tmp_path):
    home = _codex_home(tmp_path)
    log = sessionusage.codex_model_log(home, _fixture("codex_thread_started.ndjson"))
    # Only the model survives: the rollout also holds the prompt.
    assert "prompt elided" not in log and "cwd" not in log
    found = reportedmodel.row_fields(
        reportedmodel.source_text(REGISTRY["codex"].reported_model, "", log),
        REGISTRY["codex"].reported_model,
    )["reported_model"]
    assert found["models"] == ["gpt-6-astra"]
    assert "session log" in found["source"]


def test_codex_runtime_reads_the_private_home_before_cleanup(tmp_path):
    home = _codex_home(tmp_path)
    setup = ConfinedSetup(adapter_reads=(), seeded_home=home)
    log = runtime_for("codex").usage_log(setup, _fixture("codex_thread_started.ndjson"), {})
    assert "gpt-6-astra" in log


def test_codex_without_a_thread_or_rollout_reads_nothing(tmp_path):
    home = _codex_home(tmp_path)
    assert sessionusage.codex_model_log(home, '{"type":"turn.started"}') == ""
    assert (
        sessionusage.codex_model_log(tmp_path / "absent", _fixture("codex_thread_started.ndjson"))
        == ""
    )
    forged = '{"type":"thread.started","thread_id":"../../etc"}'
    assert sessionusage.codex_model_log(home, forged) == ""


@pytest.mark.posix_only(reason="symlinks")
def test_a_symlinked_rollout_is_not_followed(tmp_path):
    home = _codex_home(tmp_path)
    rollout = next(home.rglob("rollout-*.jsonl"))
    secret = tmp_path / "secret.jsonl"
    secret.write_text(_fixture("codex_rollout_turn_context.jsonl"), encoding="utf-8")
    rollout.unlink()
    rollout.symlink_to(secret)
    assert sessionusage.codex_model_log(home, _fixture("codex_thread_started.ndjson")) == ""


def test_a_name_that_cannot_be_shown_safely_is_dropped():
    raw = '{"type":"turn_end","message":{"model":"evil`|<b>\\n# x"}}\n'
    raw += '{"type":"turn_end","message":{"model":"' + "a" * 500 + '"}}\n'
    fields = reportedmodel.row_fields(raw, REGISTRY["pi"].reported_model)
    assert fields["reported_model"] is None
    assert fields["reported_model_unavailable"]


def test_hostile_output_never_raises():
    for raw in ("", "not json", "[1,2]", '{"modelUsage": [1]}', "{" * 5000):
        reportedmodel.row_fields(raw, REGISTRY["claude"].reported_model)


@pytest.mark.parametrize(
    "table",
    [
        {},
        {"paths": "message.model"},
        {"paths": ["x"], "mystery": 1},
        {"unavailable": "no", "paths": ["x"]},
        {"paths": ["x"], "match": "turn_end"},
        {"paths": ["x"], "source": "elsewhere"},
    ],
)
def test_malformed_declarations_are_refused(table):
    with pytest.raises(UsageError):
        reportedmodel.parse_spec(table, source="x.toml")


def test_row_validation_accepts_old_rows_and_refuses_garbage():
    good = reportedmodel.row_fields(
        _fixture("pi_turn_end_model.ndjson"), REGISTRY["pi"].reported_model
    )
    assert reportedmodel.row_error({"name": "a"}) is None
    assert reportedmodel.row_error(good) is None
    assert (
        reportedmodel.row_error({"reported_model": None, "reported_model_unavailable": "x"}) is None
    )
    assert reportedmodel.row_error({"reported_model": None})
    assert reportedmodel.row_error(
        {"reported_model": {"models": ["a b"], "source": "s", "mixed": False}}
    )
    assert reportedmodel.row_error(
        {"reported_model": {"models": ["a", "b"], "source": "s", "mixed": False}}
    )
    assert reportedmodel.row_error({"reported_model_unavailable": "x"})


def test_saved_rows_pass_the_resume_contract():
    from afriend.runmeta_contract import normalize_friend_rows

    row = {
        "name": "a",
        "round": 1,
        "status": "ok",
        "model": None,
        "effort": None,
        "reported_model": {"models": ["kimi-k3-1-pro"], "source": "stdout", "mixed": False},
    }
    assert normalize_friend_rows([row], {"a"}) == [row]
    with pytest.raises(UsageError, match="reported_model"):
        normalize_friend_rows([{**row, "reported_model": {"models": "x"}}], {"a"})


@pytest.mark.parametrize(
    ("requested", "reported", "differs"),
    [
        ("verda/kimi-k3-1-pro", ["kimi-k3-1-pro"], False),
        ("KIMI-K3-1-PRO", ["kimi-k3-1-pro"], False),
        ("opus", ["claude-opus-5-5"], False),
        ("claude-opus-5[1m]", ["claude-opus-5"], False),
        ("gpt-6.2-sol", ["gpt-6-astra"], True),
        ("gpt-6", ["gpt-6-astra"], True),
        (None, ["gpt-6-astra"], False),
        ("verda/glm-5-4", ["kimi-k3-1-pro", "glm-5-4"], False),
    ],
)
def test_requested_and_reported_are_compared_after_normalising(requested, reported, differs):
    assert reportedmodel.differs(requested, reported) is differs


def _rows():
    return [
        {
            "name": "omp-security-1",
            "cli": "omp",
            "model": None,
            "model_source": "cli-default",
            "effort": None,
            "round": 1,
            "status": "ok",
            "reported_model": {"models": ["gemini-4-neon"], "source": "stdout", "mixed": False},
        },
        {
            "name": "pi-spec-2",
            "cli": "pi",
            "model": "verda/kimi-k3-1-pro",
            "model_source": "provider-setting",
            "effort": None,
            "round": 1,
            "status": "ok",
            "reported_model": {"models": ["kimi-k3-1-pro"], "source": "stdout", "mixed": False},
        },
        {
            "name": "codex-ops-0",
            "cli": "codex",
            "model": "gpt-6.2-sol",
            "model_source": "roster",
            "effort": None,
            "round": 1,
            "status": "ok",
            "reported_model": {"models": ["gpt-6-astra"], "source": "session log", "mixed": False},
        },
        {
            "name": "opencode-old-3",
            "cli": "opencode",
            "model": None,
            "model_source": "cli-default",
            "effort": None,
            "round": 1,
            "status": "ok",
        },
    ]


def _roster():
    return [
        {"name": "omp-security-1", "cli": "omp", "lens": "security", "model": None, "effort": None},
        {
            "name": "pi-spec-2",
            "cli": "pi",
            "lens": "spec",
            "model": "verda/kimi-k3-1-pro",
            "effort": None,
        },
        {
            "name": "codex-ops-0",
            "cli": "codex",
            "lens": "ops",
            "model": "gpt-6.2-sol",
            "effort": None,
        },
    ]


def test_report_shows_requested_and_reported_side_by_side():
    out = render_review(
        ReviewState.replay([claim("c-0001@1")]), meta(friends=_rows(), roster=_roster())
    )
    assert (
        "oh-my-pi CLI default (no --model passed; exact model not verified) → reported gemini-4-neon |"
        in out
    )
    assert "verda/kimi-k3-1-pro → reported kimi-k3-1-pro |" in out
    assert "gpt-6.2-sol → reported gpt-6-astra (differs from requested) |" in out
    assert "→ reported model not recorded |" in out
    assert "not proof of the backend model" in out


def test_findings_and_verdicts_name_the_reported_model():
    found = dataclasses.replace(claim("c-0001@1"), origin=["omp/security"])
    verdict = Verdict(
        "c-0001@1",
        "pi/spec@verda/kimi-k3-1-pro",
        2,
        "refuted",
        "high",
        "confirmed",
        "no",
        None,
        None,
    )
    run_meta = meta(friends=_rows(), roster=_roster(), mode="crossexam", rounds_run=2)
    out = render_review(
        ReviewState.replay([found, verdict]), run_meta, states={"c-0001@1": "deadlocked"}
    )
    assert "**Raised by:** omp/security (gemini-4-neon)" in out
    assert "`pi/spec@verda/kimi-k3-1-pro` (kimi-k3-1-pro)" in out


def test_qualification_lists_reported_models_as_information_only():
    run_meta = meta(
        friends=_rows(),
        roster=_roster(),
        qualification={
            "policy": "distinct-models",
            "qualified": True,
            "provider_families": ["omp", "pi"],
        },
    )
    out = render_review(ReviewState.replay([claim("c-0001@1")]), run_meta)
    section = out.split("## Qualification", 1)[1].split("## ", 1)[0]
    assert "Reported by the CLIs (information only" in section
    assert "gemini-4-neon" in section and "kimi-k3-1-pro" in section


def test_status_and_attribution_helpers_handle_old_rows():
    assert reportedmodel.status_suffix({"reported_models": ["kimi-k3-1-pro"]}) == (
        " reported_model=kimi-k3-1-pro"
    )
    assert reportedmodel.status_suffix({}) == ""
    assert reportedmodel.status_fields({"name": "a"}) == {}
    assert (
        reportedmodel.status_fields(
            {"reported_model": {"models": ["bad name"], "source": "s", "mixed": False}}
        )
        == {}
    )
    mapping = reportedmodel.by_identity({"friends": _rows(), "roster": _roster()})
    assert reportedmodel.attribute("omp/security", mapping) == "omp/security (gemini-4-neon)"
    assert reportedmodel.attribute("opencode/old", mapping) == "opencode/old"


def test_meta_lines_are_json():
    fields = reportedmodel.row_fields(
        _fixture("pi_turn_end_model.ndjson"), REGISTRY["pi"].reported_model
    )
    line = reportedmodel.meta_lines(fields)
    assert line.startswith("reported_model=")
    assert json.loads(line.split("=", 1)[1])["models"] == ["kimi-k3-1-pro"]
