"""The re-run workflow retries only jobs GitHub never started, and stops."""

import importlib.util
from pathlib import Path
import re
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ci"))
SPEC = importlib.util.spec_from_file_location("rerun_unacquired", ROOT / "ci/rerun_unacquired.py")
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def job(name, conclusion="success", runner="GitHub Actions 1", steps=1):
    return dict(
        name=name,
        status="completed",
        conclusion=conclusion,
        runner_name=runner,
        runner_id=1 if runner else 0,
        steps=[dict(name="pytest")] * steps,
    )


def unacquired(name):
    return job(name, conclusion="cancelled", runner="", steps=0)


def test_reruns_when_every_failure_never_started():
    assert MODULE.should_rerun([job("quality"), unacquired("macos (arm64)")], 1)


@pytest.mark.parametrize(
    "jobs",
    [
        [job("quality"), job("macos (arm64)")],
        [job("quality", "failure"), unacquired("macos (arm64)")],
        [job("macos (arm64)", "cancelled")],
        [job("macos (arm64)", "failure")],
    ],
)
def test_never_reruns_a_real_failure_or_a_green_run(jobs):
    assert not MODULE.should_rerun(jobs, 1)


def test_stops_after_the_attempt_cap():
    assert not MODULE.should_rerun([unacquired("macos (arm64)")], MODULE.MAX_ATTEMPTS)


def test_main_posts_one_rerun_for_an_unacquired_job(monkeypatch):
    calls = []
    monkeypatch.setenv("GH_TOKEN", "fixture-token")
    monkeypatch.setattr(
        MODULE.GitHub,
        "get",
        lambda self, path: calls.append(("GET", path)) or {"jobs": [unacquired("macos (arm64)")]},
    )
    monkeypatch.setattr(MODULE.GitHub, "post", lambda self, path: calls.append(("POST", path)))
    assert MODULE.main(["--repository", "o/r", "--run-id", "9", "--attempt", "1"]) == 0
    assert calls[-1] == ("POST", "repos/o/r/actions/runs/9/rerun-failed-jobs")
    assert "filter=latest" in calls[0][1]


def test_workflow_runs_after_ci_with_write_only_to_actions():
    text = (ROOT / ".github/workflows/rerun-unacquired.yml").read_text(encoding="utf-8")
    assert "workflow_run:\n    workflows: [CI]\n    types: [completed]" in text
    assert "permissions:\n  actions: write\n" in text
    assert "actions/runner-images#15291" in text
    assert all(
        re.fullmatch(r"[0-9a-f]{40}", ref) for ref in re.findall(r"uses:\s+[^@\s]+@(\S+)", text)
    )
