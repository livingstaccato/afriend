"""Where a token budget comes from (#22), and where it is shown.

The per-friend cap and the run default live in user configuration only --
`$XDG_CONFIG_HOME/afriend/config.json` -- never in the reviewed repository:
a repository under review must not be able to lift a spending limit.
"""

import argparse
import json
import sys

import pytest

from afriend import providerconfig
from afriend.cli import main
from afriend.commands import doctor as doctor_module, home, run as run_command
from afriend.commands.runmeta import _resolve_fresh_profile
from afriend.errors import UsageError
from afriend.tokenbudget import resolve_run_budget

KNOWN = {"pi", "codex"}


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    return tmp_path / "xdg" / "afriend" / "config.json"


def test_caps_round_trip_through_user_configuration(config):
    providerconfig.set_max_tokens("pi", 1_500_000, known=KNOWN)
    providerconfig.set_max_tokens(None, 2_000_000, known=KNOWN)
    policy = providerconfig.load(KNOWN)
    assert policy.setting("pi").max_tokens == 1_500_000
    assert policy.token_caps() == {"pi": 1_500_000}
    assert policy.run_max_tokens == 2_000_000
    saved = json.loads(config.read_text())
    assert saved["providers"]["pi"]["max_tokens"] == 1_500_000
    assert saved["run_max_tokens"] == 2_000_000

    providerconfig.set_max_tokens("pi", None, known=KNOWN)
    providerconfig.set_max_tokens(None, None, known=KNOWN)
    policy = providerconfig.load(KNOWN)
    assert policy.token_caps() == {}
    assert policy.run_max_tokens is None
    assert "run_max_tokens" not in json.loads(config.read_text())


@pytest.mark.parametrize("value", [0, -5, True, 2**53])
def test_a_cap_must_be_a_positive_integer(config, value):
    with pytest.raises(UsageError, match="positive integer"):
        providerconfig.set_max_tokens("pi", value, known=KNOWN)


def test_a_hand_edited_cap_is_validated_on_load(config):
    config.parent.mkdir(parents=True)
    config.write_text(
        json.dumps({"version": 1, "providers": {"pi": {"max_tokens": "lots"}}}), encoding="utf-8"
    )
    with pytest.raises(UsageError, match=r"providers\.pi\.max_tokens"):
        providerconfig.load(KNOWN)


def test_providers_commands_set_clear_and_list_the_caps(config, capsys):
    assert main(["providers", "set-max-tokens", "pi", "1500000"]) == 0
    assert main(["providers", "set-run-max-tokens", "3000000"]) == 0
    capsys.readouterr()
    assert main(["providers", "list", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed["providers"]["pi"]["max_tokens"] == 1_500_000
    assert listed["run_max_tokens"] == 3_000_000
    assert main(["providers", "list"]) == 0
    text = capsys.readouterr().out
    assert "max tokens: 1,500,000 per run, shared by its friends" in text
    assert "run token budget: 3,000,000" in text

    assert main(["providers", "clear-max-tokens", "pi"]) == 0
    assert main(["providers", "clear-run-max-tokens"]) == 0
    capsys.readouterr()
    assert main(["providers", "list", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert "max_tokens" not in listed["providers"]["pi"]
    assert listed["run_max_tokens"] is None


def test_an_unknown_provider_cannot_be_capped(config, capsys):
    assert main(["providers", "set-max-tokens", "nope", "10"]) != 0


def _run_args(*argv: str) -> argparse.Namespace:
    from afriend.cliargs import build_parser

    return build_parser().parse_args(["run", "spec.md", *argv])


def test_precedence_is_flag_then_profile_then_user_default(config, capsys):
    assert main(["profiles", "create", "capped", "--base", "quick", "--max-tokens", "6000"]) == 0
    capsys.readouterr()
    policy = providerconfig.ProviderPolicy({}, run_max_tokens=7000)

    def resolved(*argv: str) -> tuple[int | None, str | None]:
        args = _run_args(*argv)
        _resolve_fresh_profile(args)
        resolve_run_budget(args, policy)
        return args.max_tokens, args.max_tokens_source

    assert resolved() == (7000, "user config")
    assert resolved("--profile", "capped") == (6000, "profile capped")
    assert resolved("--profile", "capped", "--max-tokens", "5000") == (5000, "--max-tokens")
    args = _run_args()
    _resolve_fresh_profile(args)
    resolve_run_budget(args, providerconfig.ProviderPolicy({}))
    assert (args.max_tokens, args.max_tokens_source) == (None, None)


def test_a_profile_refuses_a_nonpositive_budget(config, capsys):
    assert main(["profiles", "create", "bad", "--base", "quick", "--max-tokens", "0"]) != 0


def test_doctor_s_run_check_carries_the_effective_budget(config, monkeypatch):
    registry = doctor_module.load_adapters(doctor_module.ADAPTER_DIR)
    # The roster is stubbed so the check does not depend on which provider
    # CLIs this machine has installed: with none ready, run would refuse and
    # a refused run carries no budget.
    monkeypatch.setattr(
        doctor_module,
        "roster_for_run",
        lambda *_args, **_kwargs: (argparse.Namespace(source=None), []),
    )
    providerconfig.set_max_tokens(None, 7000, known=registry)
    providerconfig.set_max_tokens("pi", 1500, known=registry)
    check = doctor_module._run_check(registry, policy=providerconfig.load(registry))
    budget = check["token_budget"]
    assert budget["max_tokens"] == 7000
    assert budget["source"] == "user config"
    assert budget["provider_caps"] == {"pi": 1500}
    assert budget["summary"] == (
        "7,000 tokens per run (user config); "
        "provider caps, each shared by that provider's friends: pi 1,500"
    )


def _survey_with_budget(summary: str) -> dict:
    return {
        "host": None,
        "friends": [],
        "usable": 0,
        "host_only_fallback": None,
        "host_only_fallback_blocked": None,
        "network": {
            "egress": "none",
            "non_tcp": None,
            "base_ports": [443],
            "default_ports": [],
            "provider_ports": {},
        },
        "run_check": {
            "ok": True,
            "exit_code": 0,
            "mode": "report",
            "profile": "quick",
            "roster_source": None,
            "friends": ["codex-ops"],
            "refusal": None,
            "downgrades": [],
            "token_budget": {
                "max_tokens": 7000,
                "source": "user config",
                "provider_caps": {},
                "summary": summary,
            },
        },
    }


def test_doctor_and_the_home_screen_show_the_budget(monkeypatch, capsys):
    survey = _survey_with_budget("7,000 tokens per run (user config); no provider token caps")
    monkeypatch.setattr(doctor_module, "survey", lambda _args: survey)
    assert main(["doctor"]) == 0
    assert "budget: 7,000 tokens per run (user config)" in capsys.readouterr().out
    assert main([]) == 0
    out = capsys.readouterr().out
    assert "token budget: 7,000 tokens per run (user config)" in out
    assert home.overview(survey)["planned_run"]["token_budget"]["max_tokens"] == 7000


def test_a_friend_over_its_provider_cap_is_not_dispatched_again(tmp_path, monkeypatch):
    """The cap is one total per provider, shared by its friends: three fake
    friends spend 1,750 each, under 5,000 alone but 5,250 together, so the
    next round skips all three and records the provider's total. The fake
    cli has no adapter and so no configuration entry, so the frozen caps are
    injected where a fresh run reads them."""
    from e2e_helpers import FAKE

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("AF_FAKE_FRIEND", f"{sys.executable} {FAKE}")
    monkeypatch.setenv("AF_NO_HTTP_DISCOVERY", "1")
    monkeypatch.setattr(providerconfig.ProviderPolicy, "token_caps", lambda _self: {"fake": 5_000})
    artifact = tmp_path / "spec.md"
    artifact.write_text("# spec\nA design with a missing guard.\n", encoding="utf-8")
    from afriend.cliargs import build_parser

    args = build_parser().parse_args(
        [
            "run",
            str(artifact),
            "--mode",
            "crossexam",
            "--qualification-policy",
            "distinct-sessions",
            "--friend",
            "fake:judge_usage_a",
            "--friend",
            "fake:judge_usage_b",
            "--friend",
            "fake:judge_usage_c",
            "--out",
            str(tmp_path / "runs"),
            "--no-progress",
        ]
    )
    run_command.cmd_run(args)
    run_dir = next((tmp_path / "runs").iterdir())
    meta = json.loads((run_dir / "run.json").read_text())
    round_two = [row for row in meta["friends"] if row["round"] == 2]
    assert round_two, meta["friends"]
    assert len(round_two) == 3
    assert all(row["status"].startswith("skipped: token budget:") for row in round_two)
    assert meta["invocation"]["provider_max_tokens"] == {"fake": 5_000}
    capped = [note for note in meta["downgrades"] if "token budget:" in note]
    assert len(capped) == 3, meta["downgrades"]
    assert all("provider fake" in note and "5,250" in note for note in capped), capped
    assert all("5,000-token cap" in note and "shared" in note for note in capped), capped
    budget = meta["token_budget"]
    assert budget["providers"] == {
        "fake": {"spent": 5_250, "cap": 5_000, "capped": True, "overshoot": 250}
    }
    friends = budget["friends"]
    assert friends["fake-judge_usage_a-0"] == {"spent": 1_750, "provider": "fake", "capped": True}
    report = (run_dir / "report.md").read_text()
    assert "shared by its friends" in report
    assert "fake 5,250 of 5,000 (reached), 250 over" in report
    assert "calls already running finish" in report
    assert meta["repeat_tracker"]["disabled"]["fake-judge_usage_a-0"].startswith("token budget:")
