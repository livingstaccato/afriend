"""A friend that likely read only part of its prompt -- an ollama context
window that cut it -- becomes a run downgrade, in report and crossexam alike.

The truncation itself is detected in http_transport (test_http_transport);
these tests pin that the run records what that detection found.
"""

from dataclasses import replace
import json

from e2e_helpers import _env

from afriend import cli, rounds

NOTE = "the model read 2050 prompt tokens of a 14689-character prompt (test)"


def _run(monkeypatch, tmp_path, mode, *friends):
    for name, value in _env().items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    real = rounds._dispatch

    def truncating(*args, **kwargs):
        spec, capability, result, policy = real(*args, **kwargs)
        return spec, capability, replace(result, input_truncated=NOTE), policy

    monkeypatch.setattr(rounds, "_dispatch", truncating)
    artifact = tmp_path / "spec.md"
    artifact.write_text("# spec\n\nSome design text.\n")
    argv = ["run", str(artifact), "--qualification-policy", "distinct-sessions"]
    argv += ["--mode", mode, "--out", str(tmp_path / "runs")]
    for friend in friends:
        argv += ["--friend", friend]
    assert cli.cmd_run(cli.build_parser().parse_args(argv)) == 0
    run_dir = sorted((tmp_path / "runs").iterdir())[0]
    return json.loads((run_dir / "run.json").read_text())["downgrades"]


def test_a_truncated_prompt_is_a_report_downgrade(monkeypatch, tmp_path):
    downgrades = _run(monkeypatch, tmp_path, "report", "fake:good")
    assert any(NOTE in note and "good" in note for note in downgrades), downgrades


def test_a_truncated_judging_prompt_is_a_crossexam_downgrade(monkeypatch, tmp_path):
    downgrades = _run(
        monkeypatch, tmp_path, "crossexam", "fake:judge_uphold_a", "fake:judge_uphold_b"
    )
    assert any(note.startswith("round 2:") and NOTE in note for note in downgrades), downgrades
