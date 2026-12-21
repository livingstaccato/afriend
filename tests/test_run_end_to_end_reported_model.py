"""End-to-end: the model each friend's CLI reported reaches every surface.

`fake:usage` names `fake-model-1` on its usage events (the shape
reportedmodel.FAKE_SPEC declares); `fake:good` names none.
"""

import json
from pathlib import Path
import subprocess
import sys

from e2e_helpers import AF, _env, run_af
import pytest

pytestmark = pytest.mark.git


def _run(tmp_path: Path) -> Path:
    artifact = tmp_path / "spec.md"
    artifact.write_text("# spec\nA design with a missing guard.\n")
    result = run_af(tmp_path, artifact, "--friend", "fake:usage", "--friend", "fake:good")
    assert result.returncode == 0, result.stderr
    (run_dir,) = (tmp_path / "runs").iterdir()
    return run_dir


def _af(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(AF), *args], capture_output=True, text=True, env=_env()
    )


def test_reported_model_is_recorded_and_shown_everywhere(tmp_path):
    run_dir = _run(tmp_path)
    rows = {row["name"]: row for row in json.loads((run_dir / "run.json").read_text())["friends"]}
    assert rows["fake-usage-0"]["reported_model"] == {
        "models": ["fake-model-1"],
        "source": "stdout: model of `fake.usage` events",
        "mixed": False,
    }
    assert rows["fake-good-1"]["reported_model"] is None
    assert "fake.usage" in rows["fake-good-1"]["reported_model_unavailable"]
    assert (
        'reported_model={"mixed": false' in (run_dir / "round-1" / "fake-usage-0.meta").read_text()
    )

    report = (run_dir / "report.md").read_text()
    assert "→ reported fake-model-1 |" in report
    assert "→ not reported |" in report
    assert "(fake-model-1)" in report.split("## Findings", 1)[1]

    out = str(tmp_path / "runs")
    status = _af("status", str(run_dir), "--out", out)
    assert status.returncode == 0, status.stderr
    assert "reported_model=fake-model-1" in status.stdout
    status_json = json.loads(_af("status", str(run_dir), "--out", out, "--json").stdout)
    by_name = {row["name"]: row for row in status_json["friends"]["rows"]}
    assert by_name["fake-usage-0"]["reported_models"] == ["fake-model-1"]
    assert "reported_models" not in by_name["fake-good-1"]

    exported = _af("export", str(run_dir), "--out", out)
    assert exported.returncode == 0, exported.stderr
    document = json.loads(exported.stdout)
    friends = {friend["label"]: friend for friend in document["friends"]}
    assert friends["fake · usage"]["reported_models"] == ["fake-model-1"]
    assert friends["fake · good"]["reported_models"] == []
    assert "reported `fake-model-1`" in document["summary_markdown"]
    usage_findings = [f for f in document["findings"] if "fake · usage" in f["friends"]]
    assert usage_findings
    assert usage_findings[0]["friend_models"] == {"fake · usage": ["fake-model-1"]}
    assert "fake · usage (fake-model-1)" in usage_findings[0]["body_markdown"]


def test_a_run_recorded_before_the_field_still_renders_and_exports(tmp_path):
    run_dir = _run(tmp_path)
    meta_path = run_dir / "run.json"
    meta = json.loads(meta_path.read_text())
    for row in meta["friends"]:
        row.pop("reported_model", None)
        row.pop("reported_model_unavailable", None)
    meta_path.write_text(json.dumps(meta, indent=2, sort_keys=True))
    out = str(tmp_path / "runs")
    status = _af("status", str(run_dir), "--out", out)
    assert status.returncode == 0, status.stderr
    assert "reported_model=" not in status.stdout
    exported = _af("export", str(run_dir), "--out", out)
    assert exported.returncode == 0, exported.stderr
    document = json.loads(exported.stdout)
    assert all(friend["reported_models"] is None for friend in document["friends"])
    assert "model not recorded" in document["summary_markdown"]
