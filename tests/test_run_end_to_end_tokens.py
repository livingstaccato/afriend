"""End-to-end: the token budget (#22) stops a run before the round that
would cross it, the way the call and wall-clock ceilings do.

`fake:judge_usage_*` friends report 1,750 tokens on every call, critique and
judging alike, so the arithmetic is exact: a two-friend critique round
spends 3,500, and the judging round after it is estimated at 3,500 more from
this run's own tokens per call.
"""

import json
from pathlib import Path
import subprocess
import sys

from e2e_helpers import AF, _env, run_af
import pytest

pytestmark = pytest.mark.git

PER_CALL = 1_750
FRIENDS = ("--friend", "fake:judge_usage_a", "--friend", "fake:judge_usage_b")


def _artifact(tmp_path: Path) -> Path:
    artifact = tmp_path / "spec.md"
    artifact.write_text("# spec\nA design with a missing guard.\n")
    return artifact


def _run_dir(tmp_path: Path) -> Path:
    runs = sorted((tmp_path / "runs").iterdir())
    assert len(runs) == 1
    return runs[0]


def _meta(tmp_path: Path) -> dict:
    return json.loads((_run_dir(tmp_path) / "run.json").read_text())


def _af(config: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(AF), *args],
        capture_output=True,
        text=True,
        env=_env({"XDG_CONFIG_HOME": str(config)}),
    )


def test_a_round_whose_estimate_would_cross_max_tokens_is_not_dispatched(tmp_path):
    result = run_af(
        tmp_path, _artifact(tmp_path), *FRIENDS, "--max-tokens", "5000", mode="crossexam"
    )
    assert result.returncode == 11, (result.returncode, result.stderr)
    assert "max-tokens" in result.stderr, result.stderr
    meta = _meta(tmp_path)
    assert meta["stop_reason"] == "max-tokens"
    assert meta["ceiling_hit"] == "max-tokens"
    assert meta["rounds_run"] == 1
    # Not dispatched: no judging row was written for round 2.
    assert {row["round"] for row in meta["friends"]} == {1}
    budget = meta["token_budget"]
    assert budget["max_tokens"] == 5000
    assert budget["source"] == "--max-tokens"
    assert budget["spent_tokens"] == 2 * PER_CALL
    assert budget["complete"] is True
    first, second = budget["checks"]
    # The first round had nothing to go on -- no history, nothing spent --
    # so it ran, and the record says it ran unchecked.
    assert first["estimate"] is None and first["result"] == "no estimate"
    assert second["estimate"] == 2 * PER_CALL and second["result"] == "stopped"
    assert any("--max-tokens=5000 reached before round 2" in d for d in meta["downgrades"])
    report = (_run_dir(tmp_path) / "report.md").read_text()
    assert "Stop reason: `max-tokens`" in report or "max-tokens" in report
    assert "## Token budget" in report
    assert "5,000" in report and "3,500" in report
    assert "no estimate" in report


def test_a_token_stop_points_at_a_new_run_because_resume_refuses_it(tmp_path):
    """A run stopped by --max-tokens is terminal, and `afriend run --resume`
    refuses every terminal run, with or without a higher --max-tokens. So
    the stop, the event, `afriend status` and the report must all say to
    start a new run with a higher --max-tokens (or none) -- never resume."""
    stopped = run_af(
        tmp_path, _artifact(tmp_path), *FRIENDS, "--max-tokens", "5000", mode="crossexam"
    )
    assert stopped.returncode == 11, stopped.stderr
    assert "next action: resume" not in stopped.stderr
    assert "next action: retry" in stopped.stderr
    assert "start a new run with a higher `--max-tokens` than 5,000" in stopped.stderr
    run_dir = _run_dir(tmp_path)
    finished = json.loads((run_dir / "events.jsonl").read_text().splitlines()[-1])
    assert finished["type"] == "run_finished"
    assert finished["payload"]["next_action"] == "retry"
    # What the advice rests on: a resume really is refused.
    resumed = _af(
        tmp_path / "config",
        "run",
        "--resume",
        run_dir.name,
        "--out",
        str(tmp_path / "runs"),
        "--max-tokens",
        "100000",
    )
    assert resumed.returncode == 2 and "cannot resume" in resumed.stderr, resumed.stderr
    status = _af(tmp_path / "config", "status", run_dir.name, "--out", str(tmp_path / "runs"))
    assert status.returncode == 0, status.stderr
    assert "next: retry" in status.stdout
    assert "start a new run with a higher `--max-tokens` than 5,000" in status.stdout
    as_json = _af(
        tmp_path / "config", "status", run_dir.name, "--out", str(tmp_path / "runs"), "--json"
    )
    assert json.loads(as_json.stdout)["next_action"] == "retry"
    report = (run_dir / "report.md").read_text()
    assert "cannot be resumed" in report
    assert "start a new run with a higher `--max-tokens`" in report


def test_a_budget_that_fits_completes_and_the_report_shows_it(tmp_path):
    result = run_af(
        tmp_path, _artifact(tmp_path), *FRIENDS, "--max-tokens", "1000000", mode="crossexam"
    )
    assert result.returncode == 0, result.stderr
    meta = _meta(tmp_path)
    assert meta["ceiling_hit"] is None
    assert meta["token_budget"]["spent_tokens"] == meta["token_usage"]["total_tokens"]
    assert "1,000,000" in (_run_dir(tmp_path) / "report.md").read_text()


def test_without_a_budget_the_report_says_none_is_set(tmp_path):
    result = run_af(tmp_path, _artifact(tmp_path), *FRIENDS)
    assert result.returncode == 0, result.stderr
    meta = _meta(tmp_path)
    assert meta["token_budget"]["max_tokens"] is None
    assert meta["token_budget"]["checks"] == []
    assert "No token budget" in (_run_dir(tmp_path) / "report.md").read_text()


def test_flag_beats_profile_beats_user_default(tmp_path):
    config = tmp_path / "config"
    assert _af(config, "providers", "set-run-max-tokens", "7000").returncode == 0
    created = _af(config, "profiles", "create", "capped", "--base", "quick", "--max-tokens", "6000")
    assert created.returncode == 0, created.stderr
    artifact = _artifact(tmp_path)
    env = {"XDG_CONFIG_HOME": str(config)}

    def run(tag: str, *extra: str) -> dict:
        out = tmp_path / tag
        result = run_af(out, artifact, *FRIENDS, *extra, env_extra=env)
        assert result.returncode == 0, result.stderr
        return json.loads((next((out / "runs").iterdir()) / "run.json").read_text())

    user = run("user")["token_budget"]
    assert (user["max_tokens"], user["source"]) == (7000, "user config")
    profile = run("profile", "--profile", "capped")["token_budget"]
    assert (profile["max_tokens"], profile["source"]) == (6000, "profile capped")
    flag = run("flag", "--profile", "capped", "--max-tokens", "5000")["token_budget"]
    assert (flag["max_tokens"], flag["source"]) == (5000, "--max-tokens")


def test_the_budget_and_the_tokens_spent_survive_a_resume(tmp_path):
    halted = run_af(
        tmp_path,
        _artifact(tmp_path),
        *FRIENDS,
        "--merge",
        "orchestrator",
        "--max-tokens",
        "5000",
        mode="crossexam",
    )
    assert halted.returncode == 10, halted.stderr
    meta = _meta(tmp_path)
    assert meta["invocation"]["max_tokens"] == 5000
    assert meta["token_budget"]["spent_tokens"] == 2 * PER_CALL
    request = _run_dir(tmp_path) / "round-1" / "REQUEST.json"
    response = json.loads(request.read_text())
    response["merges"] = []
    (request.parent / "RESPONSE.json").write_text(json.dumps(response))

    resumed = subprocess.run(
        [
            sys.executable,
            str(AF),
            "run",
            "--resume",
            _run_dir(tmp_path).name,
            "--out",
            str(tmp_path / "runs"),
        ],
        capture_output=True,
        text=True,
        env=_env(),
    )
    # Round 2 would need ~3,500 more on top of the 3,500 the halted process
    # spent: the resumed process must know about both to refuse it.
    assert resumed.returncode == 11, (resumed.returncode, resumed.stderr)
    meta = _meta(tmp_path)
    assert meta["stop_reason"] == "max-tokens"
    assert meta["token_budget"]["max_tokens"] == 5000
    assert meta["token_budget"]["spent_tokens"] == 2 * PER_CALL
    assert {row["round"] for row in meta["friends"]} == {1}


@pytest.mark.parametrize("mode", ["report", "crossexam", "gate", "loop"])
def test_a_run_that_ends_over_max_tokens_stops_at_the_ceiling(tmp_path, mode):
    """The pre-round check cannot refuse a first round with no estimate, and
    nothing checked the spend after the last call: a report run then ended
    exit 0 at 3,500 tokens against a 1,000-token budget. Every mode has to
    reconcile what it actually spent before it reports success."""
    result = run_af(tmp_path, _artifact(tmp_path), *FRIENDS, "--max-tokens", "1000", mode=mode)
    assert result.returncode == 11, (result.returncode, result.stderr)
    meta = _meta(tmp_path)
    assert meta["stop_reason"] == "max-tokens"
    assert meta["ceiling_hit"] == "max-tokens"
    budget = meta["token_budget"]
    assert budget["spent_tokens"] >= 2 * PER_CALL > budget["max_tokens"]
    assert budget["overshoot"] == budget["spent_tokens"] - 1000
    assert "start a new run with a higher `--max-tokens` than 1,000" in result.stderr
    report = (_run_dir(tmp_path) / "report.md").read_text()
    assert "## Token budget" in report and "3,500" in report
    assert "over it" in report


def test_spending_exactly_the_budget_is_not_a_ceiling_stop(tmp_path):
    result = run_af(tmp_path, _artifact(tmp_path), *FRIENDS, "--max-tokens", str(2 * PER_CALL))
    assert result.returncode == 0, (result.returncode, result.stderr)
    assert _meta(tmp_path)["ceiling_hit"] is None
