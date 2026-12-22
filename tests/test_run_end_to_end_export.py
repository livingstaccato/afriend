"""`afriend export`: the CLI over `render_export`.

One real `afriend run` (scripted fake friends) is built per module; tests
that need a variation work on a COPY of its run directory.
"""

import json
from pathlib import Path
import shutil
import subprocess
import sys
import time

from e2e_helpers import AF, _env, run_af
import pytest

from afriend import cli, filelock

pytestmark = pytest.mark.e2e


@pytest.fixture(scope="module")
def run_dir(tmp_path_factory) -> Path:
    base = tmp_path_factory.mktemp("export")
    artifact = base / "spec.md"
    artifact.write_text("# spec\n\nA design with problems.\n")
    result = run_af(base, artifact, "--friend", "fake:good", "--friend", "fake:severity_mix")
    assert result.returncode == 0, result.stderr
    (only,) = (base / "runs").iterdir()
    return only.resolve()


def _export(run: Path, *args: str | Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(AF), "export", str(run), "--out", str(run.parent), *map(str, args)],
        capture_output=True,
        text=True,
        env=_env(),
    )


def _copy(run_dir: Path, tmp_path: Path) -> Path:
    target = tmp_path / "copied-runs" / run_dir.name
    shutil.copytree(run_dir, target, symlinks=True)
    return target.resolve()


def _snapshot(directory: Path) -> dict[Path, tuple[int, int]]:
    return {p: (p.stat().st_mtime_ns, p.stat().st_size) for p in directory.rglob("*")}


def test_export_prints_json_only_on_stdout(run_dir: Path) -> None:
    result = _export(run_dir)
    assert result.returncode == 0, result.stderr
    document = json.loads(result.stdout)
    assert document["schema"] == "afriend.review-export/1"
    assert document["findings"] and document["findings"][0]["body_markdown"]
    assert document["summary_markdown"]
    assert "{" not in result.stderr


def test_export_resolves_a_run_id_under_out(run_dir: Path) -> None:
    result = subprocess.run(
        [sys.executable, str(AF), "export", run_dir.name, "--out", str(run_dir.parent)],
        capture_output=True,
        text=True,
        env=_env(),
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["run"] == run_dir.name


def test_export_output_file_refuses_overwrite(run_dir: Path, tmp_path: Path) -> None:
    target = tmp_path / "out" / "f.json"
    target.parent.mkdir()
    first = _export(run_dir, "--output", target)
    assert first.returncode == 0, first.stderr
    assert first.stdout == ""
    assert json.loads(target.read_text())["schema"] == "afriend.review-export/1"
    before = target.read_bytes()
    second = _export(run_dir, "--output", target)
    assert second.returncode == 2
    assert "already exists" in second.stderr
    assert second.stdout == ""
    assert target.read_bytes() == before


def test_export_output_refuses_a_path_inside_the_run_dir(run_dir: Path) -> None:
    before = _snapshot(run_dir)
    for inside in (run_dir / "export.json", run_dir / "round-1" / "x.json"):
        result = _export(run_dir, "--output", inside)
        assert result.returncode == 2
        assert "inside the run directory" in result.stderr
        assert result.stdout == ""
        assert not inside.exists()
    assert _snapshot(run_dir) == before


def test_export_output_needs_an_existing_directory(run_dir: Path, tmp_path: Path) -> None:
    result = _export(run_dir, "--output", tmp_path / "missing" / "f.json")
    assert result.returncode == 2
    assert "not a directory" in result.stderr


def test_export_never_writes_into_run_dir(run_dir: Path, tmp_path: Path) -> None:
    before = _snapshot(run_dir)
    assert _export(run_dir).returncode == 0
    assert _export(run_dir, "--output", tmp_path / "f.json").returncode == 0
    assert _snapshot(run_dir) == before


def test_export_refuses_a_run_without_run_json(run_dir: Path, tmp_path: Path) -> None:
    broken = _copy(run_dir, tmp_path)
    (broken / "run.json").unlink()
    result = _export(broken)
    assert result.returncode == 2
    assert "run.json" in result.stderr
    assert result.stdout == ""


def test_export_of_a_finished_run_without_a_ledger(run_dir: Path, tmp_path: Path) -> None:
    clean = _copy(run_dir, tmp_path)
    (clean / "claims.jsonl").unlink()
    result = _export(clean)
    assert result.returncode == 0, result.stderr
    document = json.loads(result.stdout)
    assert document["findings"] == []
    assert "No findings from" in document["summary_markdown"]


def test_export_refuses_an_empty_output(run_dir: Path) -> None:
    before = _snapshot(run_dir)
    result = _export(run_dir, "--output", "")
    assert result.returncode == 2
    assert "--output" in result.stderr
    assert result.stdout == ""
    assert _snapshot(run_dir) == before


@pytest.mark.posix_only(reason="holds a flock on the run lock")
def test_export_refuses_a_live_run(run_dir: Path, tmp_path: Path) -> None:
    live = _copy(run_dir, tmp_path)
    meta = json.loads((live / "run.json").read_text())
    meta["lifecycle_state"] = "running"
    (live / "run.json").write_text(json.dumps(meta))
    events = [
        line
        for line in (live / "events.jsonl").read_text().splitlines()
        if '"run_finished"' not in line
    ]
    (live / "events.jsonl").write_text("\n".join(events) + "\n")
    descriptor = (live / ".lock").open("a")
    try:
        filelock.lock_exclusive(descriptor.fileno(), blocking=False)
        result = _export(live)
    finally:
        descriptor.close()
    assert result.returncode == 2
    assert "not finished" in result.stderr
    assert result.stdout == ""


def test_export_runs_no_subprocess(
    run_dir: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("export must not start a subprocess")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    assert cli.main(["export", str(run_dir), "--out", str(run_dir.parent)]) == 0
    assert json.loads(capsys.readouterr().out)["schema"] == "afriend.review-export/1"


def test_export_is_fast(run_dir: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    big = _copy(run_dir, tmp_path)
    template = json.loads((big / "claims.jsonl").read_text().splitlines()[0])
    lines = []
    for n in range(1, 301):
        lines.append(json.dumps({**template, "id": f"c-{n:04d}@1", "claim": f"claim {n}"}))
    (big / "claims.jsonl").write_text("\n".join(lines) + "\n")
    capsys.readouterr()
    # In-process, so the budget measures export itself. Timing a fresh
    # interpreter as well failed on slow CI runners (1.56s on macOS Intel)
    # while export took a fraction of that.
    started = time.perf_counter()
    code = cli.main(["export", str(big), "--out", str(big.parent)])
    elapsed = time.perf_counter() - started
    assert code == 0
    assert len(json.loads(capsys.readouterr().out)["findings"]) == 300
    assert elapsed < 1.0, elapsed
