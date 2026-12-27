"""Interactive TTY wizard tests for `afriend init --interactive` / `-i`."""

from __future__ import annotations

from collections.abc import Callable
import io

import pytest

from afriend import providerconfig, readiness, reviewprofiles, sessionconfig
from afriend.cliargs import build_parser
from afriend.commands import init as init_module
from afriend.errors import UsageError
from afriend.paths import ADAPTER_DIR


def _known() -> set[str]:
    return set(init_module.load_adapters(ADAPTER_DIR))


def _ready_codex() -> dict[str, readiness.FriendReadiness]:
    return {
        "codex": readiness.FriendReadiness(
            "codex", readiness.ReadinessState.READY, "available", "/bin/codex", None
        )
    }


def _scripted_input(responses: list[str | BaseException]) -> Callable[[str], str]:
    items = iter(responses)

    def _read(_prompt: str = "") -> str:
        try:
            item = next(items)
        except StopIteration as exc:
            raise AssertionError("wizard asked for more input than scripted") from exc
        if isinstance(item, BaseException):
            raise item
        return item

    return _read


def _patch_tty(monkeypatch: pytest.MonkeyPatch, answers: list[str | BaseException]) -> None:
    from afriend.commands import init_wizard

    monkeypatch.setattr(init_wizard, "_is_interactive_tty", lambda: True)
    monkeypatch.setattr(init_wizard, "_read_input", _scripted_input(answers))


def test_init_parser_accepts_interactive_flags():
    parser = build_parser()
    assert parser.parse_args(["init"]).interactive is False
    assert parser.parse_args(["init", "--guided"]).interactive is False
    assert parser.parse_args(["init", "--interactive"]).interactive is True
    assert parser.parse_args(["init", "-i"]).interactive is True
    assert parser.parse_args(["init", "--guided", "--interactive"]).interactive is True
    assert parser.parse_args(["init", "--guided", "-i"]).interactive is True


@pytest.mark.parametrize(
    "argv",
    [
        ["init", "--interactive", "--json"],
        ["init", "--guided", "--interactive", "--json"],
        ["init", "-i", "--json"],
    ],
)
def test_interactive_init_refuses_json_without_writing(tmp_path, monkeypatch, argv):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    args = build_parser().parse_args(argv)
    with pytest.raises(UsageError, match="--json"):
        init_module.cmd_init(args)
    assert not sessionconfig.config_path().exists()
    assert not providerconfig.config_path().exists()


def test_interactive_init_refuses_non_tty_without_writing(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    args = build_parser().parse_args(["init", "-i"])
    with pytest.raises(UsageError, match=r"TTY|terminal"):
        init_module.cmd_init(args)
    assert not sessionconfig.config_path().exists()
    assert not providerconfig.config_path().exists()


def test_interactive_init_defaults_to_no_write_on_enter(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    roster = tmp_path / "roster.toml"
    monkeypatch.setattr(init_module, "assess_all", lambda *_a, **_k: pytest.fail("probed"))
    _patch_tty(
        monkeypatch,
        [
            "",  # enable providers
            "",  # disable providers
            "balanced",  # default profile
            "",  # configure review-context? [y/N]
            "",  # apply? [y/N] -> default No
        ],
    )

    rc = init_module.cmd_init(build_parser().parse_args(["init", "-i", "--out", str(roster)]))

    assert rc == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "default profile: balanced" in captured.err
    assert "external tools remain denied" in captured.err
    assert "no files were written" in captured.err
    assert not roster.exists()
    assert not sessionconfig.config_path().exists()
    assert not providerconfig.config_path().exists()


@pytest.mark.parametrize("exc", [EOFError(), KeyboardInterrupt()])
def test_interactive_init_cancels_cleanly_on_eof_or_interrupt(tmp_path, monkeypatch, capsys, exc):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    roster = tmp_path / "roster.toml"
    _patch_tty(monkeypatch, ["", exc])

    rc = init_module.cmd_init(
        build_parser().parse_args(["init", "--guided", "--interactive", "--out", str(roster)])
    )

    assert rc != 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "no files were written" in captured.err
    assert not roster.exists()
    assert not sessionconfig.config_path().exists()
    assert not providerconfig.config_path().exists()


def test_interactive_init_happy_path_persists_all_selected_settings(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(init_module, "assess_all", lambda *_a, **_k: _ready_codex())
    roster = tmp_path / "roster.toml"
    _patch_tty(
        monkeypatch,
        [
            "ollama",  # enable
            "opencode",  # disable
            "qwen3:8b",  # ollama model
            "thorough",  # default profile
            "y",  # configure review-context?
            "y",  # enabled
            "recent-session",  # sources
            "n",  # automatic combine
            "refuse",  # ambiguity
            "y",  # apply?
        ],
    )

    rc = init_module.cmd_init(
        build_parser().parse_args(["init", "--guided", "--interactive", "--out", str(roster)])
    )

    assert rc == 0
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "guided setup preview:" in captured.err
    assert "guided setup applied:" in captured.err
    assert "external tools remain denied" in captured.err
    assert roster.exists()
    assert 'cli = "codex"' in roster.read_text(encoding="utf-8")

    session = sessionconfig.load()
    assert session.default_profile == "thorough"
    assert session.review_context == sessionconfig.ReviewContextConfig(
        enabled=True,
        sources="recent-session",
        automatic_combine=False,
        ambiguity="refuse",
    )
    policy = providerconfig.load(_known())
    assert policy.setting("ollama") == providerconfig.ProviderSetting(True, "qwen3:8b")
    assert policy.setting("opencode") == providerconfig.ProviderSetting(False, None)


def test_interactive_init_reprompts_on_invalid_inputs(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(init_module, "assess_all", lambda *_a, **_k: _ready_codex())
    roster = tmp_path / "roster.toml"
    _patch_tty(
        monkeypatch,
        [
            "bogus-provider",  # invalid enable -> re-prompt
            "ollama",  # valid enable
            "ollama",  # conflict with enable -> re-prompt
            "not-real",  # unknown disable -> re-prompt
            "",  # valid disable (none)
            "",  # empty ollama model -> re-prompt
            "--bad-model",  # invalid ollama model -> re-prompt
            "qwen3:8b",  # valid ollama model
            "nonexistent-profile",  # invalid profile -> re-prompt
            "balanced",  # valid profile
            "maybe",  # invalid y/N -> re-prompt
            "y",  # configure review context
            "huh",  # invalid bool -> re-prompt
            "",  # keep enabled
            "all-history",  # invalid source -> re-prompt
            "recent-session",  # valid source
            "",  # keep automatic combine
            "guess",  # invalid ambiguity -> re-prompt
            "newest",  # valid ambiguity
            "sure",  # invalid apply y/N -> re-prompt
            "yes",  # apply
        ],
    )

    rc = init_module.cmd_init(build_parser().parse_args(["init", "-i", "--out", str(roster)]))

    assert rc == 0
    captured = capsys.readouterr()
    assert "bogus-provider" in captured.err
    assert "nonexistent-profile" in captured.err
    assert sessionconfig.load().default_profile == "balanced"
    assert sessionconfig.load().review_context.sources == "recent-session"
    assert sessionconfig.load().review_context.ambiguity == "newest"
    assert providerconfig.load(_known()).setting("ollama").model == "qwen3:8b"


def test_interactive_init_respects_existing_roster_and_force(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(init_module, "assess_all", lambda *_a, **_k: _ready_codex())
    roster = tmp_path / "roster.toml"
    roster.write_text("# existing\n", encoding="utf-8")

    # Cancelling does not fail on existing roster and leaves it untouched.
    _patch_tty(monkeypatch, ["", "", "", "", "n"])
    assert (
        init_module.cmd_init(build_parser().parse_args(["init", "-i", "--out", str(roster)])) == 0
    )
    assert roster.read_text(encoding="utf-8") == "# existing\n"

    # Applying without --force refuses and leaves config unwritten.
    _patch_tty(monkeypatch, ["", "", "balanced", "", "y"])
    with pytest.raises(UsageError, match="--force"):
        init_module.cmd_init(build_parser().parse_args(["init", "-i", "--out", str(roster)]))
    assert roster.read_text(encoding="utf-8") == "# existing\n"
    assert not sessionconfig.config_path().exists()

    # Applying with --force replaces the roster.
    _patch_tty(monkeypatch, ["", "", "balanced", "", "y"])
    assert (
        init_module.cmd_init(
            build_parser().parse_args(["init", "-i", "--force", "--out", str(roster)])
        )
        == 0
    )
    assert roster.read_text(encoding="utf-8") != "# existing\n"
    assert sessionconfig.load().default_profile == "balanced"


def test_interactive_init_lists_custom_profiles_and_keeps_existing_ollama_model(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(init_module, "assess_all", lambda *_a, **_k: _ready_codex())
    known = _known()
    providerconfig.set_enabled("ollama", False, known=known)
    providerconfig.set_model("ollama", "llama3:8b", known=known)
    sessionconfig.create_profile("team-fast", "quick", {"max_friends": 2})
    roster = tmp_path / "roster.toml"

    _patch_tty(
        monkeypatch,
        [
            "ollama",  # enable ollama (already has model llama3:8b)
            "",  # disable none
            "",  # keep existing ollama model
            "team-fast",  # pick custom profile
            "n",  # skip review-context
            "y",  # apply
        ],
    )

    rc = init_module.cmd_init(build_parser().parse_args(["init", "-i", "--out", str(roster)]))

    assert rc == 0
    err = capsys.readouterr().err
    assert "team-fast" in err
    assert sessionconfig.load().default_profile == "team-fast"
    assert providerconfig.load(known).setting("ollama") == providerconfig.ProviderSetting(
        True, "llama3:8b"
    )
    assert reviewprofiles.resolve("team-fast", sessionconfig.load().profiles) is not None
