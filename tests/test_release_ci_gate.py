"""Release identity must be bound to actual complete successful quality evidence."""

import copy
import importlib.util
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location(
    "release_ci_gate", Path(__file__).resolve().parents[1] / "ci/verify_release_ci.py"
)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)
SHA = "a" * 40


def run_record(**overrides):
    record = dict(
        id=17,
        workflow_id=42,
        head_sha=SHA,
        head_branch="main",
        event="push",
        status="completed",
        conclusion="success",
    )
    return dict(record, **overrides)


def jobs():
    result = []
    names = [
        "quality (3.11)",
        "quality (3.12)",
        "quality (3.13)",
        "macos (arm64)",
        "macos (intel)",
        "windows",
        "Windows startup (claude)",
        "Windows startup (codex)",
        "Windows startup (kimi)",
        "Windows startup (opencode)",
        "Windows startup (pi)",
    ]
    for index, name in enumerate(names):
        if name.startswith("quality"):
            steps = ["pytest", "assert containment tests ran"]
            if name == "quality (3.13)":
                steps.append("mutation-probe")
        elif name.startswith("macos"):
            steps = ["pytest", "assert macOS containment tests ran"]
        elif name == "windows":
            steps = ["pytest"]
        else:
            steps = ["Install real reviewer CLI", "Exercise native startup and expected rejection"]
        result.append(
            dict(
                id=100 + index,
                run_id=17,
                run_attempt=1,
                head_sha=SHA,
                name=name,
                status="completed",
                conclusion="success",
                steps=[dict(name=step, status="completed", conclusion="success") for step in steps],
            )
        )
    return result


def test_accepts_only_successful_exact_commit_push_main_run():
    assert MODULE.select_successful_run([run_record()], SHA, 42)["id"] == 17
    MODULE.require_successful_jobs(jobs(), SHA, 17)


@pytest.mark.parametrize(
    "override",
    [
        {"head_sha": "b" * 40},
        {"workflow_id": 99},
        {"head_branch": "pi-friend"},
        {"event": "pull_request"},
        {"status": "in_progress", "conclusion": None},
        {"conclusion": "skipped"},
        {"conclusion": "timed_out"},
    ],
)
def test_missing_pending_failed_or_unrelated_ci_cannot_release(override):
    with pytest.raises(RuntimeError):
        MODULE.select_successful_run([run_record(**override)], SHA, 42)


def test_older_success_cannot_hide_newer_failed_attempt():
    runs = [run_record(), run_record(id=18, conclusion="failure")]
    assert MODULE.select_successful_run(runs, SHA, 42)["id"] == 18


def unacquired(record):
    record.update(conclusion="cancelled", runner_name="", runner_id=0, steps=[])
    return record


def pool(records, name):
    return next(job for job in records if job["name"] == name)


@pytest.mark.parametrize("missing", ["macos (arm64)", "macos (intel)"])
def test_one_unacquired_macos_pool_releases_when_the_other_passed(missing):
    records = jobs()
    unacquired(pool(records, missing))
    assert MODULE.require_successful_jobs(records, SHA, 17) == [missing]


def test_both_macos_pools_unacquired_cannot_release():
    records = jobs()
    unacquired(pool(records, "macos (arm64)"))
    unacquired(pool(records, "macos (intel)"))
    with pytest.raises(RuntimeError, match="no macOS CI ran"):
        MODULE.require_successful_jobs(records, SHA, 17)


@pytest.mark.parametrize(
    "mutation",
    ["started-and-failed", "had-a-runner", "ran-steps", "not-a-pool", "cancelled-mid-run"],
)
def test_only_a_never_started_redundant_pool_is_tolerated(mutation):
    records = jobs()
    if mutation == "started-and-failed":
        pool(records, "macos (intel)")["conclusion"] = "failure"
    elif mutation == "had-a-runner":
        unacquired(pool(records, "macos (intel)"))["runner_name"] = "GitHub Actions 7"
    elif mutation == "ran-steps":
        unacquired(pool(records, "macos (intel)"))["steps"] = [
            dict(name="pytest", status="completed", conclusion="failure")
        ]
    elif mutation == "not-a-pool":
        unacquired(pool(records, "windows"))
    elif mutation == "cancelled-mid-run":
        pool(records, "macos (intel)").update(
            conclusion="cancelled", runner_name="GitHub Actions 7"
        )
    with pytest.raises(RuntimeError):
        MODULE.require_successful_jobs(records, SHA, 17)


def fake_client(monkeypatch, run, records):
    client = MODULE.GitHub("fixture-token")

    def get(path):
        if path.endswith("workflows/ci.yml"):
            return dict(path=".github/workflows/ci.yml", state="active", id=42)
        if "/workflows/42/runs?" in path:
            return {"workflow_runs": [run]}
        if "/runs/17/jobs?" in path:
            return {"jobs": records}
        pytest.fail(f"unexpected API path: {path}")

    monkeypatch.setattr(client, "get", get)
    return client


@pytest.mark.parametrize("conclusion", ["failure", "cancelled"])
def test_failed_run_releases_only_when_an_unacquired_pool_explains_it(monkeypatch, conclusion):
    run = run_record(conclusion=conclusion)
    with pytest.raises(RuntimeError, match="not completed successfully"):
        MODULE.verify("owner/repo", SHA, fake_client(monkeypatch, run, jobs()))
    records = jobs()
    unacquired(pool(records, "macos (arm64)"))
    assert MODULE.verify("owner/repo", SHA, fake_client(monkeypatch, run, records))["id"] == 17


def test_no_run_cannot_release():
    with pytest.raises(RuntimeError):
        MODULE.select_successful_run([], SHA, 42)


@pytest.mark.parametrize(
    "mutation",
    [
        "missing-job",
        "failed-job",
        "skipped-job",
        "wrong-sha",
        "wrong-run",
        "missing-step",
        "missing-mutation-probe",
        "skipped-step",
        "failed-mutation",
        "duplicate-step",
        "duplicate-job",
    ],
)
def test_incomplete_or_false_green_jobs_cannot_release(mutation):
    records = jobs()
    if mutation == "missing-job":
        records.pop()
    elif mutation == "failed-job":
        records[0]["conclusion"] = "failure"
    elif mutation == "skipped-job":
        records[0]["conclusion"] = "skipped"
    elif mutation == "wrong-sha":
        records[0]["head_sha"] = "b" * 40
    elif mutation == "wrong-run":
        records[0]["run_id"] = 1234
    elif mutation == "missing-step":
        records[0]["steps"].pop()
    elif mutation == "missing-mutation-probe":
        records[2]["steps"] = [s for s in records[2]["steps"] if s["name"] != "mutation-probe"]
    elif mutation == "skipped-step":
        records[0]["steps"][0]["conclusion"] = "skipped"
    elif mutation == "failed-mutation":
        records[2]["steps"][-1]["conclusion"] = "failure"
    elif mutation == "duplicate-step":
        records[0]["steps"].append(copy.deepcopy(records[0]["steps"][0]))
    elif mutation == "duplicate-job":
        records.append(copy.deepcopy(records[0]))
    with pytest.raises(RuntimeError):
        MODULE.require_successful_jobs(records, SHA, 17)


def test_successful_jobs_from_prior_attempt_survive_partial_ci_rerun():
    records = jobs()
    old = copy.deepcopy(records[2])
    old["conclusion"] = "failure"
    records[2]["run_attempt"] = 2
    records[2]["id"] = 200
    MODULE.require_successful_jobs([old, *records], SHA, 17)


def test_newer_failed_job_cannot_hide_behind_old_success():
    records = jobs()
    new = copy.deepcopy(records[2])
    new.update(run_attempt=2, id=200, conclusion="failure")
    with pytest.raises(RuntimeError):
        MODULE.require_successful_jobs([*records, new], SHA, 17)


def test_verify_binds_api_requests_to_workflow_commit_and_all_attempts(monkeypatch):
    client = MODULE.GitHub("fixture-token")
    calls = []

    def get(path):
        calls.append(path)
        if path.endswith("workflows/ci.yml"):
            return dict(path=".github/workflows/ci.yml", state="active", id=42)
        if "/workflows/42/runs?" in path:
            return {"workflow_runs": [run_record()]}
        if "/runs/17/jobs?" in path:
            return {"jobs": jobs()}
        pytest.fail(f"unexpected API path: {path}")

    monkeypatch.setattr(client, "get", get)
    assert MODULE.verify("owner/repo", SHA, client)["id"] == 17
    assert f"head_sha={SHA}&event=push&branch=main" in calls[1]
    assert "filter=all" in calls[2]


def test_collection_follows_pages_and_rejects_malformed_response(monkeypatch):
    client = MODULE.GitHub("fixture-token")
    calls = []

    def get(path):
        calls.append(path)
        return {"jobs": [{}] * (100 if path.endswith("&page=1") else 1)}

    monkeypatch.setattr(client, "get", get)
    assert len(client.collection("jobs", "jobs")) == 101
    assert len(calls) == 2
    monkeypatch.setattr(client, "get", lambda path: {"jobs": None})
    with pytest.raises(RuntimeError, match="lacks jobs"):
        client.collection("jobs", "jobs")


@pytest.mark.parametrize("payload", [b"not-json", b"[]", b"null"])
def test_api_transport_rejects_invalid_json_or_non_objects(monkeypatch, payload):
    import io

    monkeypatch.setattr(MODULE, "urlopen", lambda request, timeout: io.BytesIO(payload))
    with pytest.raises(RuntimeError):
        MODULE.GitHub("fixture-token").get("repos/owner/repo/actions")


def test_api_transport_fails_closed_on_network_error(monkeypatch):
    def unavailable(request, timeout):
        raise MODULE.URLError("fixture unavailable")

    monkeypatch.setattr(MODULE, "urlopen", unavailable)
    with pytest.raises(RuntimeError, match="cannot verify"):
        MODULE.GitHub("fixture-token").get("repos/owner/repo/actions")


def test_cli_missing_token_never_attempts_network(monkeypatch, capsys):
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.setattr(MODULE, "verify", lambda *args: pytest.fail("unexpected network"))
    assert MODULE.main(["--repository", "owner/repo", "--sha", SHA]) == 1
    assert "actions:read" in capsys.readouterr().err


def test_required_ci_evidence_names_match_actual_workflow_configuration():
    """A display-name refactor must fail locally rather than first at tag time."""
    import ast
    import re

    text = (Path(__file__).resolve().parents[1] / ".github/workflows/ci.yml").read_text()
    blocks = dict(re.findall(r"^  ([\w-]+):\n(.*?)(?=^  [\w-]+:|\Z)", text, re.M | re.S))
    expanded = {}
    for key in ("quality", "macos", "windows", "windows-cli-startup"):
        block = blocks[key]
        display = re.search(r"^    name: (.+)$", block, re.M)
        assert display, f"{key} needs an explicit display name for release evidence"
        template = display.group(1)
        steps = re.findall(r"^      - name: (.+)$", block, re.M)
        if key == "quality":
            versions = ast.literal_eval(re.search(r"python-version: (\[.*\])", block)[1])
            names = [template.replace("${{ matrix.python-version }}", v) for v in versions]
        elif key == "macos":
            pools = re.findall(r"^          - pool: (\w+)$", block, re.M)
            assert pools
            names = [template.replace("${{ matrix.pool }}", p) for p in pools]
        elif key == "windows-cli-startup":
            providers = re.findall(r"^          - provider: (\w+)$", block, re.M)
            assert providers
            names = [template.replace("${{ matrix.provider }}", p) for p in providers]
        else:
            names = [template]
        for name in names:
            assert name not in expanded
            expanded[name] = steps
    assert set(MODULE.REQUIRED_STEPS) == set(expanded)
    for name, required in MODULE.REQUIRED_STEPS.items():
        for step in required:
            assert expanded[name].count(step) == 1, (name, step)
