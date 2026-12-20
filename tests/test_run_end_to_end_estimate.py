"""End-to-end: the startup roster predicts token usage from history (#7).

Runs share one `--out` root, which is the run store the estimate reads.
`fake:usage` reports 1,750 tokens per run; see tests/fake_friend.py.
"""

import json
from pathlib import Path

from e2e_helpers import run_af
import pytest

pytestmark = pytest.mark.git


def _artifact(tmp_path: Path, name: str, body: str) -> Path:
    artifact = tmp_path / name
    # Bytes, not text: Windows text mode would write CRLF, and the frozen
    # artifact's size would then differ from what the test measures.
    artifact.write_bytes(body.encode())
    return artifact


def test_estimate_appears_once_three_runs_have_reported_usage(tmp_path):
    small = _artifact(tmp_path, "spec.md", "# spec\nA design with a missing guard.\n")
    size = len(small.read_bytes())
    for attempt in range(3):
        result = run_af(tmp_path, small, "--friend", "fake:usage", "--friend", "fake:good")
        assert result.returncode == 0, result.stderr
        assert "afriend: token estimate (informational, from past runs):" in result.stderr
        assert "afriend:   fake-usage-0: no estimate yet" in result.stderr, attempt
        assert "afriend:   fake-good-1: no estimate yet" in result.stderr
    for run_dir in (tmp_path / "runs").iterdir():
        assert json.loads((run_dir / "run.json").read_text())["artifact_bytes"] == size

    double = _artifact(tmp_path, "double.md", small.read_text() * 2)
    result = run_af(tmp_path, double, "--friend", "fake:usage", "--friend", "fake:good")
    assert result.returncode == 0, result.stderr
    # Twice the artifact, twice the tokens: 1,750 per run becomes 3,500.
    assert "afriend:   fake-usage-0: ~3,500 tokens (3 past runs)" in result.stderr
    # fake-good never reported usage, so its own identity has no history; the
    # same cli and model do, and the estimate says it is borrowing theirs.
    assert (
        "afriend:   fake-good-1: ~3,500 tokens (fake+cli-default history only: "
        "3 past runs; 0 with this lens/effort/scope)"
    ) in result.stderr
    assert "afriend:   total: ~7,000 tokens for 2 of 2 friends" in result.stderr
    # Informational only: the estimate goes to stderr, stdout stays the path.
    assert result.stdout.strip().startswith(str(tmp_path / "runs"))
