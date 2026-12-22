"""The Claude skill-selection runner, checked without a model call.

`claude plugin eval` reads cases from a directory below the plugin it loads,
and the cases no longer live below plugins/afriend: a marketplace install
copies that directory whole. `scripts/run_claude_skill_eval.py` stages a copy
of the plugin with the cases as its `evals/` and runs the harness on the copy.
"""

import importlib.util
from pathlib import Path
import sys

REPO = Path(__file__).resolve().parents[1]


def _module():
    path = REPO / "scripts" / "run_claude_skill_eval.py"
    spec = importlib.util.spec_from_file_location("run_claude_skill_eval", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


M = _module()


def test_nothing_eval_related_ships_in_the_plugin():
    plugin = REPO / "plugins" / "afriend"

    assert not (plugin / "evals").exists()
    assert not [path for path in plugin.rglob("*") if "eval" in path.name.lower()]


def test_the_stage_is_the_plugin_with_the_cases_as_its_evals(tmp_path):
    cases = tmp_path / "cases"
    (cases / "pos-a").mkdir(parents=True)
    (cases / "pos-a" / "prompt.md").write_text("/afriend:review\n")
    (cases / "results" / "old").mkdir(parents=True)
    target = tmp_path / "stage" / "afriend"
    target.mkdir(parents=True)
    (target / "leftover").write_text("from the last run\n")

    staged = M.stage(cases=cases, target=target)

    assert staged == target
    assert (target / ".claude-plugin" / "plugin.json").read_bytes() == (
        REPO / "plugins" / "afriend" / ".claude-plugin" / "plugin.json"
    ).read_bytes()
    assert (target / "skills" / "review" / "SKILL.md").is_file()
    assert (target / "evals" / "pos-a" / "prompt.md").is_file()
    assert not (target / "evals" / "results").exists()
    assert not (target / "leftover").exists()


def test_a_leftover_evals_directory_in_the_plugin_is_not_staged(tmp_path):
    plugin = tmp_path / "plugin"
    (plugin / "skills").mkdir(parents=True)
    (plugin / "evals" / "results" / "2026").mkdir(parents=True)
    cases = tmp_path / "cases"
    (cases / "pos-a").mkdir(parents=True)

    target = M.stage(plugin=plugin, cases=cases, target=tmp_path / "afriend")

    assert sorted(path.name for path in (target / "evals").iterdir()) == ["pos-a"]


def test_the_real_suite_stages_every_case(tmp_path):
    target = M.stage(target=tmp_path / "afriend")

    staged = sorted(path.parent.name for path in (target / "evals").glob("*/prompt.md"))
    assert staged == sorted(path.parent.name for path in M.CASES.glob("*/prompt.md"))
    assert staged


def test_the_command_targets_the_stage_and_forwards_other_arguments(tmp_path):
    argv = M.eval_argv(3, ["--tag", "narrow"], tmp_path / "afriend", tmp_path / "out")

    assert argv[:4] == ["claude", "plugin", "eval", str(tmp_path / "afriend")]
    assert argv[argv.index("--runs") + 1] == "3"
    assert argv[argv.index("--output-dir") + 1] == str(tmp_path / "out")
    assert argv[-2:] == ["--tag", "narrow"]


def test_a_dry_run_stages_and_prints_without_running(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(M, "STAGE", tmp_path / "stage" / "afriend")
    monkeypatch.setattr(M, "OUTPUT", tmp_path / "results")

    def refuse(*_args, **_kwargs):
        raise AssertionError("a dry run ran something")

    monkeypatch.setattr(M.subprocess, "run", refuse)
    stage_defaults = M.stage.__defaults__
    monkeypatch.setattr(M.stage, "__defaults__", (*stage_defaults[:2], M.STAGE))

    assert M.main(["--dry-run", "--runs", "1", "--tag", "selector"]) == 0
    printed = capsys.readouterr().err
    assert "claude plugin eval" in printed
    assert "--tag selector" in printed
    assert (tmp_path / "stage" / "afriend" / "evals").is_dir()


def test_the_script_owns_the_eval_and_output_directories(capsys):
    for word in ("--output-dir", "--eval-dir=x"):
        try:
            M.main([word, "elsewhere"] if "=" not in word else [word])
        except SystemExit as exc:
            assert exc.code == 2
        else:
            raise AssertionError(f"{word} was accepted")
    assert "set by this script" in capsys.readouterr().err


def test_the_cases_select_a_skill_the_way_claude_code_does():
    prompts = {path.parent.name: path.read_text() for path in M.CASES.glob("*/prompt.md")}
    selectors = [text for text in prompts.values() if "afriend:" in text]

    assert selectors
    assert all("/afriend:" in text and "$afriend:" not in text for text in selectors)


def test_slash_selector_cases_are_not_graded_on_a_skill_tool_call():
    """Claude Code expands a typed `/afriend:status` itself, so the run never
    calls the Skill tool. The first live run of these cases (#21) scored all
    seven 0.00 on `tool_used: Skill` while each had loaded and followed the
    right skill, and that non-zero exit stopped `make eval-claude` before the
    checker that can see the selection ever ran."""
    for prompt in M.CASES.glob("*/prompt.md"):
        if "/afriend:" not in prompt.read_text():
            continue
        graders = list((prompt.parent / "graders").glob("*.md"))
        assert graders, prompt.parent.name
        for grader in graders:
            assert "type: tool_used" not in grader.read_text(), grader
