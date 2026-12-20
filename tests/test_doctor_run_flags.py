"""`afriend doctor --profile NAME --mode MODE` answers for that run.

Doctor's exit status is the exit a run would get. Without these flags it can
only answer for the default profile and its mode, so a user who runs with a
"trusted" profile, or in a judging mode, got an answer for a different run.
"""

from test_host_neutral import (  # the autouse deny-probe shim applies here too
    UNAVAILABLE_ROSTER,
    _doctor,
    _user_roster,
    _verified_deny_probe,  # noqa: F401
)

from afriend.cli import main

HOST_ENTRY = '\n[[friend]]\nname = "claude-red"\ncli  = "claude"\nlens = "red"\n'
AGY_ROSTER = '[[friend]]\nname = "agy-red"\ncli  = "agy"\nlens = "red"\n'


def _trusted_profile(capsys) -> None:
    assert main(["profiles", "create", "trusted", "--base", "quick",
                 "--allow-external-tools", "agy"]) == 0  # fmt: skip
    capsys.readouterr()


def test_a_profile_grant_changes_doctors_answer_as_it_changes_runs(monkeypatch, capsys, tmp_path):
    _user_roster(monkeypatch, tmp_path, AGY_ROSTER)
    _trusted_profile(capsys)

    plain, _ = _doctor(monkeypatch, capsys, "claude", also_ready=("agy",))
    code, payload = _doctor(monkeypatch, capsys, "claude", also_ready=("agy",), profile="trusted")

    assert plain == 2
    assert code == 0
    assert payload["run_check"]["profile"] == "trusted"
    assert payload["run_check"]["friends"] == ["agy-red"]
    agy = next(row for row in payload["friends"] if row["name"] == "agy")
    assert agy["external_tool_grant"] == "review profile trusted"


def test_a_judging_mode_gets_the_judging_answer(monkeypatch, capsys, tmp_path):
    """Only the host is ready: a report run falls back to a fresh host worker,
    a crossexam run refuses -- and doctor says each."""
    _user_roster(monkeypatch, tmp_path, UNAVAILABLE_ROSTER + HOST_ENTRY)

    report, _ = _doctor(monkeypatch, capsys, "claude")
    code, payload = _doctor(monkeypatch, capsys, "claude", mode="crossexam")

    assert report == 0
    assert code == 3
    assert payload["run_check"]["mode"] == "crossexam"
    assert payload["run_check"]["ok"] is False


def test_an_unknown_profile_is_the_usage_error_run_gives(monkeypatch, capsys, tmp_path):
    _user_roster(monkeypatch, tmp_path, AGY_ROSTER)
    code, payload = _doctor(monkeypatch, capsys, "claude", also_ready=("omp",), profile="nope")
    assert code == 2
    assert "unknown review profile 'nope'" in payload["run_check"]["refusal"]


def test_the_text_output_names_the_run_it_answers_for(monkeypatch, capsys, tmp_path):
    _user_roster(monkeypatch, tmp_path, AGY_ROSTER)
    _trusted_profile(capsys)
    _, out = _doctor(
        monkeypatch,
        capsys,
        "claude",
        also_ready=("agy",),
        json_output=False,
        profile="trusted",
        mode="report",
    )
    assert "run: `afriend run --profile trusted --mode report` here would dispatch agy-red" in out
