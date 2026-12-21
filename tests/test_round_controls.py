"""Per-round controls: a lower judging effort and a critique tool budget (#20)."""

from dataclasses import replace
from pathlib import Path

import pytest

from afriend import roundcontrols
from afriend.adapters import FriendSpec, load_adapters
from afriend.errors import UsageError
from afriend.paths import ADAPTER_DIR
from afriend.prompt import _build_friend_prompt
from afriend.reviewprofiles import validate_safe_setting


@pytest.fixture
def registry():
    return load_adapters(ADAPTER_DIR)


def spec(**over):
    base = dict(name="f1", cli="pi", lens="ops", model=None, effort=None, scope="repo", timeout=900)
    base.update(over)
    return FriendSpec(**base)


def _adapter_dir(tmp_path: Path, rounds: str) -> Path:
    # The shipped [rounds] table is the last one in pi.toml; replace it.
    source = (ADAPTER_DIR / "pi.toml").read_text(encoding="utf-8").split("\n[rounds]\n")[0]
    directory = tmp_path / "adapters"
    directory.mkdir()
    (directory / "pi.toml").write_text(source + "\n[rounds]\n" + rounds, encoding="utf-8")
    return directory


def test_adapter_rounds_table_parses(tmp_path):
    registry = load_adapters(
        _adapter_dir(tmp_path, 'judging_effort = "low"\ncritique_tool_budget = 12\n')
    )
    controls = registry["pi"].rounds
    assert controls.judging_effort == "low"
    assert controls.critique_tool_budget == 12


@pytest.mark.parametrize(
    "rounds",
    [
        'judging_effort = "bogus"\n',
        "judging_effort = 3\n",
        "critique_tool_budget = 0\n",
        "critique_tool_budget = true\n",
        'critique_tool_budget = "10"\n',
        "unknown_key = 1\n",
    ],
)
def test_adapter_rounds_table_refuses_invalid_values(tmp_path, rounds):
    with pytest.raises(UsageError, match="rounds"):
        load_adapters(_adapter_dir(tmp_path, rounds))


def test_adapter_default_judging_effort_applies_only_to_inheriting_friends(registry):
    adapter = replace(registry["pi"], rounds=roundcontrols.RoundControls(judging_effort="low"))
    assert roundcontrols.judging_effort(adapter, spec()) == "low"
    # A friend whose effort was chosen (roster, --effort, --preset) keeps it.
    assert roundcontrols.judging_effort(adapter, spec(effort="high")) == "high"


def test_run_override_wins_over_an_explicit_friend_effort(registry):
    overridden, notes = roundcontrols.apply_run_overrides(
        registry, judging_effort="low", critique_tool_budget=None
    )
    assert "pi" not in notes and "codex" not in notes
    assert "depend on its model" in notes["opencode"]
    assert roundcontrols.judging_effort(overridden["pi"], spec(effort="high")) == "low"
    assert roundcontrols.judging_effort(overridden["codex"], spec(cli="codex")) == "low"


def test_run_override_skips_adapters_without_that_level(registry):
    overridden, notes = roundcontrols.apply_run_overrides(
        registry, judging_effort="minimal", critique_tool_budget=None
    )
    # codex has no `minimal`; it keeps its own effort and the run says so.
    assert roundcontrols.judging_effort(overridden["codex"], spec(cli="codex")) is None
    assert roundcontrols.judging_effort(overridden["pi"], spec()) == "minimal"
    assert "minimal" in notes["codex"]
    assert "pi" not in notes


def test_run_override_leaves_model_variant_effort_alone(registry):
    """opencode picks effort as a model variant; a run-wide level is a guess."""
    overridden, _notes = roundcontrols.apply_run_overrides(
        registry, judging_effort="low", critique_tool_budget=None
    )
    assert roundcontrols.judging_effort(overridden["opencode"], spec(cli="opencode")) is None


def test_inherit_override_switches_an_adapter_default_off(registry):
    with_default = dict(registry)
    with_default["pi"] = replace(
        registry["pi"],
        rounds=roundcontrols.RoundControls(judging_effort="low", critique_tool_budget=9),
    )
    overridden, _notes = roundcontrols.apply_run_overrides(
        with_default, judging_effort="inherit", critique_tool_budget=0
    )
    assert roundcontrols.judging_effort(overridden["pi"], spec()) is None
    assert overridden["pi"].rounds.critique_tool_budget is None


def test_unknown_judging_effort_is_refused(registry):
    with pytest.raises(UsageError, match="judging effort"):
        roundcontrols.apply_run_overrides(
            registry, judging_effort="bogus", critique_tool_budget=None
        )


def test_critique_budget_override_reaches_every_adapter(registry):
    overridden, _notes = roundcontrols.apply_run_overrides(
        registry, judging_effort=None, critique_tool_budget=15
    )
    assert {a.rounds.critique_tool_budget for a in overridden.values()} == {15}


def test_critique_prompt_carries_the_budget_only_when_set():
    with_budget, _advisory, _note = _build_friend_prompt(spec(), "body", tool_budget=7)
    without, _advisory, _note = _build_friend_prompt(spec(), "body")
    assert "at most 7 tool calls" in with_budget
    assert "tool calls" not in without
    # The budget sits with the scope note, before the untrusted artifact.
    assert with_budget.index("at most 7 tool calls") < with_budget.index("body")


@pytest.mark.parametrize(
    ("field", "value"),
    [("judging_effort", "low"), ("judging_effort", "inherit"), ("critique_tool_budget", 0)],
)
def test_profiles_accept_round_controls(field, value):
    assert validate_safe_setting(field, value) == value


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("judging_effort", ""),
        ("judging_effort", 3),
        ("judging_effort", "Low; rm"),
        ("critique_tool_budget", -1),
        ("critique_tool_budget", True),
    ],
)
def test_profiles_refuse_bad_round_controls(field, value):
    with pytest.raises(UsageError):
        validate_safe_setting(field, value)


def test_judging_contract_name_matches_the_verdict_contract():
    from afriend.claimschema import CLAIM_CONTRACT
    from afriend.verdictschema import VERDICT_CONTRACT

    assert VERDICT_CONTRACT.name == roundcontrols.JUDGING_CONTRACT
    assert CLAIM_CONTRACT.name != roundcontrols.JUDGING_CONTRACT


def test_resume_restores_round_controls_and_checks_their_types():
    from afriend.runmeta_contract import _RESUMABLE_ARGS, _validate_saved_setting

    assert {"judging_effort", "critique_tool_budget"} <= set(_RESUMABLE_ARGS)
    _validate_saved_setting("judging_effort", "low")
    _validate_saved_setting("critique_tool_budget", 8)
    with pytest.raises(UsageError):
        _validate_saved_setting("judging_effort", 3)
    with pytest.raises(UsageError):
        _validate_saved_setting("critique_tool_budget", "8")


def test_shipped_defaults_follow_the_measurements(registry):
    """#20: pi asks critique friends for at most 8 tool calls; judging effort
    ships off everywhere (it missed the 20% token bar on the eval)."""
    assert registry["pi"].rounds == roundcontrols.RoundControls(critique_tool_budget=8)
    for name, adapter in registry.items():
        if name != "pi":
            assert adapter.rounds == roundcontrols.RoundControls(), name
