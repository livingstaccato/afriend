"""End-to-end: a run a ceiling stopped is final, and every place that reports
the stop says what works instead of `afriend run --resume`.

A ceiling stop writes terminal metadata, and `afriend run --resume` accepts
only a run halted for the orchestrator (or a response being applied), so the
stop message, the `run_finished` event, `afriend status` and report.md must
all point at a new run with a higher value of the flag that stopped it.
`--max-tokens` has its own test in test_run_end_to_end_tokens.py.
"""

import json
from pathlib import Path
import subprocess
import sys

from e2e_helpers import AF, _env, run_af
import pytest

pytestmark = pytest.mark.git

FRIENDS = ("--friend", "fake:judge_uphold_a", "--friend", "fake:judge_uphold_b")

CASES = {
    "max-calls": (
        "crossexam",
        ("--max-calls", "2"),
        None,
        "start a new run with a higher `--max-calls` than 2",
    ),
    "max-wall-clock": (
        "crossexam",
        ("--max-wall-clock", "60"),
        {"AF_CLOCK_OFFSET_S": "600"},
        "start a new run with a higher `--max-wall-clock` than 60 seconds",
    ),
    "max-loop-iterations": (
        "loop",
        ("--max-loop-iterations", "1"),
        None,
        "start a new run with a higher `--max-loop-iterations` than 1",
    ),
}


def _af(config: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(AF), *args],
        capture_output=True,
        text=True,
        env=_env({"XDG_CONFIG_HOME": str(config)}),
    )


@pytest.mark.parametrize("ceiling", sorted(CASES))
def test_a_ceiling_stop_points_at_a_new_run_because_resume_refuses_it(tmp_path, ceiling):
    mode, flags, env, advice = CASES[ceiling]
    artifact = tmp_path / "spec.md"
    artifact.write_text("# spec\nA design with a missing guard.\n")
    stopped = run_af(tmp_path, artifact, *FRIENDS, *flags, mode=mode, env_extra=env)
    assert stopped.returncode == 11, stopped.stderr
    run_dir = next((tmp_path / "runs").iterdir())
    meta = json.loads((run_dir / "run.json").read_text())
    assert meta["stop_reason"] == ceiling

    assert "next action: resume" not in stopped.stderr
    assert "next action: retry" in stopped.stderr
    assert "cannot be resumed" in stopped.stderr
    assert advice in stopped.stderr, stopped.stderr
    finished = json.loads((run_dir / "events.jsonl").read_text().splitlines()[-1])
    assert finished["type"] == "run_finished"
    assert finished["payload"]["next_action"] == "retry"

    # What the advice rests on: a resume really is refused.
    resumed = _af(
        tmp_path / "config", "run", "--resume", run_dir.name, "--out", str(run_dir.parent)
    )
    assert resumed.returncode == 2 and "cannot resume" in resumed.stderr, resumed.stderr

    status = _af(tmp_path / "config", "status", run_dir.name, "--out", str(run_dir.parent))
    assert status.returncode == 0, status.stderr
    assert "next: retry" in status.stdout
    assert advice in status.stdout
    as_json = json.loads(
        _af(
            tmp_path / "config", "status", run_dir.name, "--out", str(run_dir.parent), "--json"
        ).stdout
    )
    assert as_json["next_action"] == "retry"
    assert advice in as_json["next_step"]

    report = (run_dir / "report.md").read_text()
    assert "cannot be resumed" in report
    assert advice in report
