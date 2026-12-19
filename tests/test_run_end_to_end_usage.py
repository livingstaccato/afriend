"""End-to-end: token usage recorded per friend run (#6).

`fake:usage` prints a finding and then two `fake.usage` step events, which
the runner must sum. `fake:good` prints no usage at all, which must read as
unreported -- never as zero. See tests/e2e_helpers.py for the harness.
"""

import json
from pathlib import Path
import subprocess
import sys

from e2e_helpers import AF, _env, run_af
import pytest

from afriend import usage

pytestmark = pytest.mark.git

FAKE_TOTAL = {
    "input_tokens": 1500,
    "cache_read_tokens": 500,
    "output_tokens": 250,
    "total_tokens": 1750,
    "reasoning_tokens": 80,
    "turns": 2,
}


def _artifact(tmp_path: Path) -> Path:
    artifact = tmp_path / "spec.md"
    artifact.write_text("# spec\nA design with a missing guard.\n")
    return artifact


def _only_run(tmp_path: Path) -> Path:
    runs = sorted((tmp_path / "runs").iterdir())
    assert len(runs) == 1
    return runs[0]


def _af(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(AF), *args], capture_output=True, text=True, env=_env()
    )


def test_usage_is_recorded_per_friend_in_meta_run_json_and_report(tmp_path):
    result = run_af(
        tmp_path, _artifact(tmp_path), "--friend", "fake:usage", "--friend", "fake:good"
    )
    assert result.returncode == 0, result.stderr
    run_dir = _only_run(tmp_path)
    meta = json.loads((run_dir / "run.json").read_text())
    rows = {row["name"]: row for row in meta["friends"]}

    assert rows["fake-usage-0"]["usage"] == FAKE_TOTAL
    assert "usage_unavailable" not in rows["fake-usage-0"]
    assert rows["fake-good-1"]["usage"] is None
    assert rows["fake-good-1"]["usage_unavailable"] == usage.missing_event_reason("fake.usage")

    totals = meta["token_usage"]
    assert totals["total_tokens"] == 1750
    assert totals["input_tokens"] == 1500
    assert totals["cache_read_tokens"] == 500
    assert totals["reported"] == 1
    assert totals["unreported"] == 1
    assert totals["complete"] is False
    assert totals["by_friend"]["fake-usage-0"]["total_tokens"] == 1750
    assert totals["by_friend"]["fake-good-1"]["total_tokens"] is None

    friend_meta = (run_dir / "round-1" / "fake-usage-0.meta").read_text()
    assert f"usage={json.dumps(FAKE_TOTAL, sort_keys=True)}\n" in friend_meta
    unreported_meta = (run_dir / "round-1" / "fake-good-1.meta").read_text()
    assert "usage=null\n" in unreported_meta
    assert f"usage_unavailable={usage.missing_event_reason('fake.usage')}\n" in unreported_meta

    report = (run_dir / "report.md").read_text()
    assert "## Token usage" in report
    assert "| reasoning (of output) | turns |" in report
    assert "| fake-usage-0 | 1 | 1,500 | 500 | 250 | 80 | 2 | 1,750 |" in report
    assert "fake-good-1 | 1 | unavailable: no 'fake.usage' event in this output" in report
    assert "at least 1,750 tokens" in report


def test_each_friend_row_and_the_report_state_its_output_guarantees(tmp_path):
    """The fake friend is handed no schema and no effort, so it is the
    prompt-only, CLI-default case; its usage decides the last column."""
    result = run_af(
        tmp_path, _artifact(tmp_path), "--friend", "fake:usage", "--friend", "fake:good"
    )
    assert result.returncode == 0, result.stderr
    run_dir = _only_run(tmp_path)
    rows = {row["name"]: row for row in json.loads((run_dir / "run.json").read_text())["friends"]}
    assert rows["fake-usage-0"]["guarantees"] == {
        "output_schema": "prompt-only",
        "effort": "cli-default",
        "usage": "reported",
    }
    assert rows["fake-good-1"]["guarantees"]["usage"] == "unavailable"
    friend_meta = (run_dir / "round-1" / "fake-usage-0.meta").read_text()
    assert "guarantees=effort=cli-default output_schema=prompt-only usage=reported\n" in (
        friend_meta
    )
    report = (run_dir / "report.md").read_text()
    assert "## Output guarantees" in report
    assert "| fake-usage-0 | 1 | prompt-only | cli-default | reported |" in report
    assert "| fake-good-1 | 1 | prompt-only | cli-default | unavailable |" in report


def test_a_row_without_reasoning_or_turns_shows_a_dash_not_a_zero(tmp_path):
    result = run_af(tmp_path, _artifact(tmp_path), "--friend", "fake:usage_zero")
    assert result.returncode == 0, result.stderr
    report = (_only_run(tmp_path) / "report.md").read_text()
    assert "| fake-usage_zero-0 | 1 | 0 | 0 | 0 | - | 1 | 0 |" in report


def test_a_reported_zero_stays_zero_and_completes_the_total(tmp_path):
    result = run_af(tmp_path, _artifact(tmp_path), "--friend", "fake:usage_zero")
    assert result.returncode == 0, result.stderr
    meta = json.loads((_only_run(tmp_path) / "run.json").read_text())
    assert meta["friends"][0]["usage"]["total_tokens"] == 0
    assert meta["token_usage"]["total_tokens"] == 0
    assert meta["token_usage"]["complete"] is True


def test_runs_written_before_usage_existed_still_load(tmp_path):
    """Strip every usage field from a finished run, as a pre-#6 release
    would have written it, then read it back through status and the run
    inventory."""
    result = run_af(tmp_path, _artifact(tmp_path), "--friend", "fake:usage")
    assert result.returncode == 0, result.stderr
    run_dir = _only_run(tmp_path)
    meta_path = run_dir / "run.json"
    meta = json.loads(meta_path.read_text())
    meta.pop("token_usage")
    for row in meta["friends"]:
        row.pop("usage", None)
        row.pop("usage_unavailable", None)
        row.pop("guarantees", None)
    meta_path.write_text(json.dumps(meta, indent=2, sort_keys=True))

    status = _af("status", str(run_dir), "--out", str(tmp_path / "runs"), "--json")
    assert status.returncode == 0, status.stderr
    listing = _af("runs", "list", "--out", str(tmp_path / "runs"), "--json")
    assert listing.returncode == 0, listing.stderr
    assert run_dir.name in listing.stdout
    pruned = _af("runs", "prune", "--out", str(tmp_path / "runs"), "--older-than", "1")
    assert pruned.returncode == 0, pruned.stderr


def test_runs_written_by_6_without_reasoning_or_turns_still_load(tmp_path):
    """The four-field usage record #6 wrote, and a token_usage summary without
    the new sums, must keep loading everywhere and still render."""
    result = run_af(tmp_path, _artifact(tmp_path), "--friend", "fake:usage")
    assert result.returncode == 0, result.stderr
    run_dir = _only_run(tmp_path)
    meta_path = run_dir / "run.json"
    meta = json.loads(meta_path.read_text())
    for found in [row["usage"] for row in meta["friends"] if row.get("usage")] + [
        meta["token_usage"],
        *meta["token_usage"]["by_friend"].values(),
    ]:
        found.pop("reasoning_tokens", None)
        found.pop("turns", None)
    meta_path.write_text(json.dumps(meta, indent=2, sort_keys=True))

    status = _af("status", str(run_dir), "--out", str(tmp_path / "runs"), "--json")
    assert status.returncode == 0, status.stderr
    listing = _af("runs", "list", "--out", str(tmp_path / "runs"), "--json")
    assert listing.returncode == 0, listing.stderr
    pruned = _af("runs", "prune", "--out", str(tmp_path / "runs"), "--older-than", "1")
    assert pruned.returncode == 0, pruned.stderr
