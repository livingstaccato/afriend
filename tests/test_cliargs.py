"""Tests for --friend parsing (cliargs._specs_from_flags)."""

from pathlib import Path

import pytest

from afriend import adapters, cliargs
from afriend.commands.runmeta import _RESUMABLE_ARGS
from afriend.errors import UsageError

ADAPTER_DIR = Path(__file__).resolve().parents[1] / "src" / "afriend" / "assets" / "adapters"


@pytest.fixture
def registry():
    return adapters.load_adapters(ADAPTER_DIR)


def test_two_part_friend_leaves_the_model_unset(registry):
    """cli:lens keeps working unchanged -- the model slot is optional."""
    specs = cliargs._specs_from_flags(["codex:ops"], 900, registry, fake_enabled=False)
    assert specs[0].cli == "codex"
    assert specs[0].lens == "ops"
    assert specs[0].model is None


def test_third_slot_sets_the_model(registry):
    specs = cliargs._specs_from_flags(["codex:ops:gpt-5.6-sol"], 900, registry, fake_enabled=False)
    assert specs[0].lens == "ops"
    assert specs[0].model == "gpt-5.6-sol"


def test_model_may_contain_colons(registry):
    """ollama tags are `name:tag`, so the model slot has to survive the
    partition that split cli and lens off the front."""
    specs = cliargs._specs_from_flags(
        ["ollama:security:qwen3:0.6b"], 900, registry, fake_enabled=False
    )
    assert specs[0].cli == "ollama"
    assert specs[0].lens == "security"
    assert specs[0].model == "qwen3:0.6b"


def test_friend_name_excludes_the_model(registry):
    """Friend names become path components under the run directory (ids.py),
    and a model tag can contain characters that have no business in one."""
    specs = cliargs._specs_from_flags(
        ["ollama:security:qwen3:0.6b"], 900, registry, fake_enabled=False
    )
    assert specs[0].name == "ollama-security-0"


def test_invalid_model_is_rejected(registry):
    """The model reaches argv through the adapter's model_flag, so it gets
    the same validation a roster entry does rather than a weaker one."""
    with pytest.raises(UsageError, match="invalid model"):
        cliargs._specs_from_flags(
            ["codex:ops:--dangerously-skip-permissions"], 900, registry, fake_enabled=False
        )


def test_http_adapter_is_always_doc_scope(registry):
    """A bare model behind an endpoint has no filesystem access to
    constrain, so repo scope would claim an enforcement that never
    happened."""
    specs = cliargs._specs_from_flags(
        ["ollama:security:qwen3:0.6b"], 900, registry, fake_enabled=False
    )
    assert specs[0].scope == "doc"


def test_http_adapter_is_no_longer_rejected(registry):
    """It used to raise "HTTP transport ... not implemented in this build"."""
    specs = cliargs._specs_from_flags(
        ["ollama:security:qwen3:0.6b"], 900, registry, fake_enabled=False
    )
    assert specs[0].cli == "ollama"


def test_pass_env_help_names_every_exec_friend_not_only_os_confined_friends():
    parser = cliargs.build_parser()
    subcommands = next(
        action
        for action in parser._actions
        if isinstance(action, cliargs.argparse._SubParsersAction)
    )
    help_text = subcommands.choices["run"].format_help()

    assert "every executable friend process" in help_text
    assert "confined friends" not in help_text


def test_unsandboxed_friend_help_names_lost_confinement_and_read_authority():
    parser = cliargs.build_parser()
    subcommands = next(
        action
        for action in parser._actions
        if isinstance(action, cliargs.argparse._SubParsersAction)
    )
    help_text = " ".join(subcommands.choices["run"].format_help().split())

    assert "OS confinement" in help_text
    assert "same-user filesystem read access" in help_text
    assert "only when no OS confinement mechanism is available" in help_text
    assert "never disables an available bwrap or sandbox-exec" in help_text


def test_fake_scope_suffix_still_wins_over_model_parsing(registry):
    """`fake:<mode>:repo` predates the model slot and is handled in its own
    branch, so the third slot keeps meaning scope there and never leaks into
    the model field."""
    specs = cliargs._specs_from_flags(["fake:cwd_probe:repo"], 900, registry, fake_enabled=True)
    assert specs[0].scope == "repo"
    assert specs[0].model is None


@pytest.mark.parametrize(
    ("argv", "action", "name", "model", "json_output"),
    [
        (["providers", "list"], "list", None, None, False),
        (["providers", "list", "--json"], "list", None, None, True),
        (["providers", "enable", "codex"], "enable", "codex", None, False),
        (["providers", "disable", "ollama"], "disable", "ollama", None, False),
        (
            ["providers", "set-model", "ollama", "qwen3:0.6b"],
            "set-model",
            "ollama",
            "qwen3:0.6b",
            False,
        ),
        (["providers", "clear-model", "codex"], "clear-model", "codex", None, False),
    ],
)
def test_provider_subcommands_parse_exact_forms(argv, action, name, model, json_output):
    args = cliargs.build_parser().parse_args(argv)
    assert args.command == "providers"
    assert args.provider_command == action
    assert getattr(args, "name", None) == name
    assert getattr(args, "model", None) == model
    assert getattr(args, "json", False) is json_output


def test_provider_selection_overrides_are_repeatable():
    args = cliargs.build_parser().parse_args(
        [
            "run",
            "spec.md",
            "--enable-provider",
            "ollama",
            "--enable-provider",
            "codex",
            "--disable-provider",
            "claude",
        ]
    )
    assert args.enable_provider == ["ollama", "codex"]
    assert args.disable_provider == ["claude"]


def test_profile_and_explicit_mode_are_parsed_separately():
    parser = cliargs.build_parser()

    defaulted = parser.parse_args(["run", "spec.md", "--profile", "balanced"])
    explicit = parser.parse_args(["run", "spec.md", "--profile", "balanced", "--mode", "gate"])

    assert defaulted.profile == "balanced"
    assert defaulted.mode == "report"
    assert defaulted._mode_explicit is False
    assert explicit.profile == "balanced"
    assert explicit.mode == "gate"
    assert explicit._mode_explicit is True


def test_run_repo_parses_as_an_explicit_worktree_root():
    parser = cliargs.build_parser()

    assert parser.parse_args(["run", "spec.md"]).repo is None
    assert parser.parse_args(["run", "spec.md", "--repo", "/worktree"]).repo == "/worktree"


def test_context_subcommands_parse_only_their_narrow_stable_forms():
    parser = cliargs.build_parser()

    shown = parser.parse_args(["context", "show", "--json"])
    updated = parser.parse_args(
        ["context", "set", "--sources", "current-task", "--ambiguity", "ask"]
    )
    composed = parser.parse_args(
        [
            "context",
            "compose",
            "--repo",
            "repository",
            "--out",
            "composite.md",
            "--plan",
            "plan.md",
            "--review",
            "review.md",
            "--worktree-diff",
            "--range",
            "base..head",
            "--range",
            "other-base..other-head",
        ]
    )

    assert (shown.command, shown.context_command, shown.json) == ("context", "show", True)
    assert (updated.enabled, updated.sources, updated.automatic_combine, updated.ambiguity) == (
        None,
        "current-task",
        None,
        "ask",
    )
    assert composed.repo == "repository"
    assert composed.out == "composite.md"
    assert composed.plan == ["plan.md"]
    assert composed.review == ["review.md"]
    assert composed.worktree_diff is True
    assert composed.ranges == ["base..head", "other-base..other-head"]


@pytest.mark.parametrize(
    "argv",
    [
        ["context", "show", "--model", "gpt-5.6-sol"],
        ["context", "set", "--enable-provider", "codex"],
        ["context", "compose", "--provider", "codex"],
        ["context", "compose", "--allow-external-tools", "codex"],
        ["context", "compose", "--allow-unsandboxed-friend"],
        ["context", "compose", "--unsafe-extra-args=--bad"],
    ],
)
def test_context_parser_rejects_run_authority_and_arbitrary_flags(argv):
    with pytest.raises(SystemExit) as raised:
        cliargs.build_parser().parse_args(argv)

    assert raised.value.code == 2


def test_host_provider_parses_and_is_resumable():
    args = cliargs.build_parser().parse_args(["run", "spec.md", "--host-provider", "wrapper-agent"])
    assert args.host_provider == "wrapper-agent"
    assert "host_provider" in _RESUMABLE_ARGS


def test_failure_summary_defaults_to_terminal_and_accepts_report_only():
    parser = cliargs.build_parser()

    assert parser.parse_args(["run", "spec.md"]).failure_summary == "terminal"
    assert (
        parser.parse_args(["run", "spec.md", "--failure-summary", "report-only"]).failure_summary
        == "report-only"
    )


def test_failure_summary_rejects_unknown_policy():
    with pytest.raises(SystemExit) as raised:
        cliargs.build_parser().parse_args(["run", "spec.md", "--failure-summary", "quiet"])

    assert raised.value.code == 2


def test_run_help_groups_options_into_clear_sections():
    parser = cliargs.build_parser()
    subcommands = next(
        action
        for action in parser._actions
        if isinstance(action, cliargs.argparse._SubParsersAction)
    )
    help_text = subcommands.choices["run"].format_help()

    headings = ("Common:", "Roster & models:", "Budgets & limits:", "Safety & advanced:")
    positions = [help_text.index(heading) for heading in headings]
    assert positions == sorted(positions)

    sections = {}
    for index, heading in enumerate(headings):
        start = positions[index]
        end = positions[index + 1] if index + 1 < len(headings) else len(help_text)
        sections[heading] = help_text[start:end]

    for flag in ("--mode", "--profile", "--preset", "--resume", "--out", "--repo", "--json"):
        assert flag in sections["Common:"], flag
    for flag in (
        "--friend",
        "--roster",
        "--lens",
        "--model",
        "--effort",
        "--include-self",
        "--exclude-self",
        "--enable-provider",
        "--disable-provider",
    ):
        assert flag in sections["Roster & models:"], flag
    for flag in (
        "--timeout",
        "--max-rounds",
        "--max-calls",
        "--max-wall-clock",
        "--max-loop-iterations",
        "--max-tokens",
        "--critique-tool-budget",
    ):
        assert flag in sections["Budgets & limits:"], flag
    for flag in (
        "--qualification-policy",
        "--merge",
        "--attributed",
        "--pass-env",
        "--allow-port",
        "--allow-external-tools",
        "--allow-unsandboxed-friend",
        "--unsafe-extra-args",
        "--i-accept-unsandboxed",
    ):
        assert flag in sections["Safety & advanced:"], flag


def test_run_profile_help_mentions_built_in_or_custom_profiles():
    parser = cliargs.build_parser()
    subcommands = next(
        action
        for action in parser._actions
        if isinstance(action, cliargs.argparse._SubParsersAction)
    )
    help_text = " ".join(subcommands.choices["run"].format_help().split())
    assert "use a built-in or custom review profile for this run" in help_text


def test_run_self_selection_remains_mutually_exclusive_when_grouped():
    parser = cliargs.build_parser()
    assert parser.parse_args(["run", "spec.md"]).include_self is None
    assert parser.parse_args(["run", "spec.md", "--include-self"]).include_self is True
    assert parser.parse_args(["run", "spec.md", "--exclude-self"]).include_self is False
    with pytest.raises(SystemExit) as raised:
        parser.parse_args(["run", "spec.md", "--include-self", "--exclude-self"])
    assert raised.value.code == 2


@pytest.mark.parametrize(
    ("argv", "expected_hint"),
    [
        (["resume"], "Did you mean: afriend run --resume <run-id>"),
        (["resume", "run-123"], "Did you mean: afriend run --resume <run-id>"),
        (["review"], "Did you mean: afriend run <file>"),
        (["review", "spec.md"], "Did you mean: afriend run <file>"),
    ],
)
def test_conversational_aliases_exit_2_with_friendly_hint(capsys, argv, expected_hint):
    with pytest.raises(SystemExit) as raised:
        cliargs.build_parser().parse_args(argv)
    assert raised.value.code == 2
    err = capsys.readouterr().err
    assert "invalid choice" in err
    assert expected_hint in err


def test_unrelated_unknown_subcommand_and_nested_errors_emit_no_alias_hint(capsys):
    parser = cliargs.build_parser()
    for argv in (["nonsense"], ["run", "spec.md", "--mode", "review"]):
        with pytest.raises(SystemExit) as raised:
            parser.parse_args(argv)
        assert raised.value.code == 2
        err = capsys.readouterr().err
        assert "invalid choice" in err
        assert "Did you mean:" not in err
    assert parser.parse_args(["run", "review"]).artifact == "review"
