"""`build_export`: a finished run as the data a code-review comment needs.

Every run here is a real `afriend run` against scripted fake friends (see
e2e_helpers), built once per module. Tests that need a variation the fake
friends cannot produce -- a recorded state, an old run.json -- change a COPY
of a real run directory, never the shared one.
"""

from collections import Counter
import json
from pathlib import Path, PureWindowsPath
import shutil
import subprocess
import sys

from e2e_helpers import AF, _env, _git_commit, _git_repo, run_af
import pytest

from afriend.reviewexport import SCHEMA, ExportUnavailable, build_export
from afriend.reviewrender import render_export

pytestmark = [pytest.mark.e2e, pytest.mark.git]


def _artifact(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "spec.md"
    path.write_text("# spec\n\nA design with problems.\n")
    return path


def _only_run(base: Path) -> Path:
    runs = sorted((base / "runs").iterdir())
    assert len(runs) == 1, runs
    return runs[0].resolve()


def _friends(*modes: str) -> list[str]:
    args: list[str] = []
    for mode in modes:
        args += ["--friend", f"fake:{mode}"]
    return args


def _ledger(run_dir: Path) -> list[dict]:
    text = (run_dir / "claims.jsonl").read_text()
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _meta(run_dir: Path) -> dict:
    return json.loads((run_dir / "run.json").read_text())


def _write_meta(run_dir: Path, meta: dict) -> None:
    (run_dir / "run.json").write_text(json.dumps(meta, indent=2, sort_keys=True))


def _export(run_dir: Path) -> dict:
    return build_export(run_dir, root=run_dir.parent)


def _copy(run_dir: Path, tmp_path: Path) -> Path:
    target = tmp_path / "copied-runs" / run_dir.name
    shutil.copytree(run_dir, target, symlinks=True)
    return target.resolve()


def _by_id(export: dict) -> dict[str, dict]:
    return {finding["id"]: finding for finding in export["findings"]}


def _git_head(repo: Path) -> str:
    result = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, env=_env()
    )
    return result.stdout.decode().strip()


def _repo(base: Path) -> Path:
    repo = _git_repo(base / "repo")
    _artifact(repo)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True, env=_env())
    _git_commit(repo, "base")
    return repo


# --- Real runs, built once per module ---------------------------------------


@pytest.fixture(scope="module")
def report_run(tmp_path_factory) -> Path:
    base = tmp_path_factory.mktemp("report")
    result = run_af(base, _artifact(base), *_friends("good", "severity_mix"))
    assert result.returncode == 0, result.stderr
    return _only_run(base)


@pytest.fixture(scope="module")
def deadlock_run(tmp_path_factory) -> Path:
    """Three crossexam friends: one claim settles, two deadlock."""
    base = tmp_path_factory.mktemp("deadlock")
    result = run_af(
        base,
        _artifact(base),
        *_friends("judge_uphold_a", "judge_refute", "judge_uphold_b"),
        mode="crossexam",
    )
    assert result.returncode == 0, result.stderr
    return _only_run(base)


@pytest.fixture(scope="module")
def gate_run(tmp_path_factory) -> tuple[Path, Path, str]:
    """A repository-scope gate run with one claim resolved as accepted risk."""
    base = tmp_path_factory.mktemp("gate")
    repo = _repo(base)
    friends = ["--friend", "fake:judge_uphold_a:repo", "--friend", "fake:judge_uphold_b:repo"]
    result = run_af(base, repo / "spec.md", *friends, mode="gate")
    assert result.returncode == 1, result.stderr
    run_dir = _only_run(base)
    claim_id = _meta(run_dir)["gate_blocking_claims"][0]
    resolved = subprocess.run(
        [
            sys.executable,
            str(AF),
            "resolve",
            str(run_dir),
            "--claim",
            claim_id,
            "--disposition",
            "accepted-risk",
            "--evidence",
            "auth.py",
        ],
        capture_output=True,
        text=True,
        env=_env(),
        cwd=str(repo),
    )
    assert resolved.returncode in (0, 1), resolved.stderr
    return run_dir, repo, claim_id


# --- Tests -----------------------------------------------------------------


def test_report_mode_findings_are_reported_and_ordered(report_run):
    export = _export(report_run)
    assert export["schema"] == SCHEMA == "afriend.review-export/1"
    assert export["run"] == report_run.name
    assert export["mode"] == "report"
    assert export["summary_markdown"] == ""
    findings = export["findings"]
    assert len(findings) == 4
    assert {finding["state"] for finding in findings} == {"reported"}
    assert all(finding["judges"] is None for finding in findings)
    assert all(finding["body_markdown"] == "" for finding in findings)
    assert [finding["severity"] for finding in findings] == ["high", "high", "medium", "low"]
    highs = [finding["id"] for finding in findings if finding["severity"] == "high"]
    assert highs == sorted(highs)
    assert export["counts"] == {
        "total": 4,
        "by_state": {"reported": 4},
        "by_severity": {"high": 2, "medium": 1, "low": 1},
    }
    medium = findings[2]
    assert (medium["path"], medium["line"], medium["end_line"]) == ("src/mix.py", 7, 9)
    assert medium["location_raw"] == "src/mix.py:7-9"
    assert medium["title"] == "the retry has no ceiling"
    assert medium["friends"] == ["fake · severity_mix"]
    assert medium["amended_by"] == []
    assert medium["lens"] == "severity_mix"
    assert medium["round"] == 1
    assert medium["advisory"] is False
    assert medium["resolution"] is None
    assert medium["snapshot_index"] is None  # doc scope: no snapshot to point at


def test_export_writes_nothing_in_the_run_directory(report_run):
    def listing() -> dict[str, int]:
        return {
            str(path.relative_to(report_run)): path.stat().st_mtime_ns
            for path in report_run.rglob("*")
        }

    before = listing()
    _export(report_run)
    assert listing() == before


def test_crossexam_alias_folds_authors(tmp_path):
    """An orchestrator merge folds the duplicate's author into the canonical
    claim -- the corroboration a reader of the comment should see."""
    result = run_af(
        tmp_path,
        _artifact(tmp_path),
        *_friends("judge_uphold_a", "judge_uphold_b"),
        "--merge",
        "orchestrator",
        mode="crossexam",
    )
    assert result.returncode == 10, result.stderr
    run_dir = _only_run(tmp_path)
    ids = sorted(record["id"] for record in _ledger(run_dir) if record["type"] == "claim")
    request = run_dir / "round-1" / "REQUEST.json"
    data = json.loads(request.read_text())
    data["merges"] = [{"canonical": ids[0], "duplicate": ids[1], "rationale": "same defect"}]
    (request.parent / "RESPONSE.json").write_text(json.dumps(data))
    resumed = subprocess.run(
        [sys.executable, str(AF), "run", "--resume", run_dir.name, "--out", str(run_dir.parent)],
        capture_output=True,
        text=True,
        env=_env(),
    )
    # Exit 1: with both friends as its authors the merged claim has no judge left.
    assert resumed.returncode in (0, 1), resumed.stderr

    export = _export(run_dir)
    assert [finding["id"] for finding in export["findings"]] == [ids[0]]
    assert export["findings"][0]["friends"] == ["fake · judge_uphold_a", "fake · judge_uphold_b"]
    assert export["counts"]["total"] == 1


def test_amended_claim_exports_final_version_only(tmp_path):
    result = run_af(
        tmp_path,
        _artifact(tmp_path),
        *_friends("judge_amend_a", "judge_amend_b", "judge_amend_c"),
        "--max-rounds",
        "4",
        mode="crossexam",
    )
    assert result.returncode in (0, 1), result.stderr
    run_dir = _only_run(tmp_path)
    records = _ledger(run_dir)
    successors = [r for r in records if r["type"] == "claim" and r["supersedes"]]
    assert successors
    export = _export(run_dir)
    findings = _by_id(export)
    for successor in successors:
        assert successor["supersedes"] not in findings
        if any(r.get("supersedes") == successor["id"] for r in records):
            continue  # amended again; its own successor is the final version
        finding = findings[successor["id"]]
        assert finding["title"] == "the guard is weak, not missing"
        amenders = {
            r["judge"]
            for r in records
            if r["type"] == "verdict"
            and r["claim_id"] == successor["supersedes"]
            and r["verdict"] == "amended"
        }
        assert amenders
        assert sorted(finding["amended_by"]) == sorted(
            "fake · " + judge.split("/", 1)[1] for judge in amenders
        )
        assert not set(finding["amended_by"]) & set(finding["friends"])
        assert len(finding["friends"]) == 1
        latest: dict[str, dict] = {}
        for r in records:
            if r["type"] == "verdict" and r["claim_id"] == successor["id"]:
                latest[r["judge"]] = r
        cast = Counter(v["verdict"] for v in latest.values())
        assert finding["judges"] == {
            "upheld": cast["upheld"],
            "refuted": cast["refuted"],
            "unproven": cast["unproven"],
        }


def test_states_come_from_claim_states(deadlock_run, tmp_path):
    states = _meta(deadlock_run)["claim_states"]
    assert set(states.values()) == {"deadlocked", "settled-upheld"}
    export = _export(deadlock_run)
    assert {f["id"]: f["state"] for f in export["findings"]} == states
    upheld = next(f for f in export["findings"] if f["state"] == "settled-upheld")
    assert upheld["judges"] == {"upheld": 2, "refuted": 0, "unproven": 0}
    assert [f["state"] for f in export["findings"]] == [
        "settled-upheld",
        "deadlocked",
        "deadlocked",
    ]

    copied = _copy(deadlock_run, tmp_path)
    meta = _meta(copied)
    meta["claim_states"][upheld["id"]] = "settled-refuted"
    _write_meta(copied, meta)
    refuted = _by_id(_export(copied))[upheld["id"]]
    assert refuted["state"] == "settled-refuted"
    assert refuted["placement"] == "summary"


def test_discarded_counted_not_listed(deadlock_run, tmp_path):
    copied = _copy(deadlock_run, tmp_path)
    meta = _meta(copied)
    discarded = sorted(meta["claim_states"])[0]
    meta["claim_states"][discarded] = "discarded"
    _write_meta(copied, meta)
    export = _export(copied)
    assert discarded not in _by_id(export)
    assert len(export["findings"]) == 2
    assert export["counts"]["total"] == 3
    assert export["counts"]["by_state"]["discarded"] == 1
    assert sum(export["counts"]["by_state"].values()) == 3


def test_gate_resolution_is_attached_not_state_changing(gate_run):
    run_dir, _repo_dir, claim_id = gate_run
    resolution = next(r for r in _ledger(run_dir) if r["type"] == "resolution")
    finding = _by_id(_export(run_dir))[claim_id]
    assert finding["resolution"] == {
        "disposition": "accepted-risk",
        "evidence": "auth.py",
        "verified": resolution["verified"],
    }
    assert finding["state"] == _meta(run_dir)["claim_states"][claim_id] == "settled-upheld"
    others = [f for f in _export(run_dir)["findings"] if f["id"] != claim_id]
    assert all(f["resolution"] is None for f in others)


@pytest.mark.parametrize(
    ("state", "placement"),
    [
        ("settled-upheld", "inline"),
        ("unproven", "inline"),
        ("deadlocked", "inline"),
        ("settled-refuted", "summary"),
        ("incomplete", "summary"),
        ("contested", "summary"),
        (None, "summary"),  # no recorded state: unassessed
    ],
)
def test_placement_rules(deadlock_run, tmp_path, state, placement):
    copied = _copy(deadlock_run, tmp_path)
    meta = _meta(copied)
    claim_id = sorted(meta["claim_states"])[0]
    if state is None:
        del meta["claim_states"][claim_id]
    else:
        meta["claim_states"][claim_id] = state
    _write_meta(copied, meta)
    finding = _by_id(_export(copied))[claim_id]
    assert finding["line"] == 1 and finding["path"] is not None
    assert finding["state"] == (state or "unassessed")
    assert finding["placement"] == placement


def test_placement_of_reported_findings(report_run):
    findings = _export(report_run)["findings"]
    placed = {f["title"]: f["placement"] for f in findings}
    assert placed["the lock is never released"] == "inline"
    vague = next(f for f in findings if f["title"] == "the wording is vague")
    assert vague["placement"] == "summary"
    assert (vague["path"], vague["line"]) == (None, None)
    assert vague["location_raw"] == "see the design notes"


def test_friend_status_is_worst_across_rounds(tmp_path):
    result = run_af(
        tmp_path,
        _artifact(tmp_path),
        *_friends("judge_fail", "judge_uphold_a", "judge_uphold_b"),
        "--max-rounds",
        "2",
        mode="crossexam",
    )
    assert result.returncode in (0, 1), result.stderr
    friends = {friend["label"]: friend for friend in _export(_only_run(tmp_path))["friends"]}
    failed = friends["fake · judge_fail"]
    assert failed["status"] == "failed"
    assert failed["failed_rounds"] == [2]
    assert failed["provider"] == "fake"
    assert failed["lens"] == "judge_fail"
    assert failed["model"] is None
    assert failed["independent"] is True
    assert failed["host_family"] is False
    assert friends["fake · judge_uphold_a"]["status"] == "ok"
    assert friends["fake · judge_uphold_a"]["failed_rounds"] == []


def test_artifact_never_absolute(report_run, gate_run):
    run_dir, _repo_dir, _claim_id = gate_run
    meta = _meta(run_dir)
    assert meta["snapshot"]["source_path"] == "spec.md"
    assert _export(run_dir)["artifact"] == meta["snapshot"]["source_path"]
    assert Path(_meta(report_run)["artifact_path"]).is_absolute()
    doc = _export(report_run)
    assert doc["artifact"] == "spec.md"
    assert doc["scope"] == "doc"
    assert doc["snapshot"] is None
    assert doc["snapshots"] == []
    for export in (doc, _export(run_dir)):
        assert not Path(export["artifact"]).is_absolute()
        assert not PureWindowsPath(export["artifact"]).drive


def test_snapshot_and_history(gate_run, tmp_path):
    run_dir, repo, _claim_id = gate_run
    export = _export(run_dir)
    assert export["scope"] == "repo"
    snapshot = export["snapshot"]
    assert snapshot["commit"] == _meta(run_dir)["snapshot"]["commit"]
    assert len(snapshot["commit"]) == 40
    assert snapshot["base_commit"] == _git_head(repo)
    assert snapshot["base_dirty"] is False
    assert export["snapshots"] == [{**snapshot, "first_round": 1}]
    assert {f["snapshot_index"] for f in export["findings"]} == {0}

    loop_repo = _repo(tmp_path)
    artifact = loop_repo / "spec.md"
    result = run_af(
        tmp_path,
        artifact,
        "--friend",
        "fake:judge_edit_a:repo",
        "--friend",
        "fake:judge_uphold_b:repo",
        "--max-rounds",
        "2",
        "--max-loop-iterations",
        "2",
        mode="loop",
        env_extra={"AF_TEST_EDIT_ARTIFACT": str(artifact)},
    )
    assert result.returncode == 11, result.stderr
    loop_dir = _only_run(tmp_path)
    meta = _meta(loop_dir)
    loop = _export(loop_dir)
    assert meta["iterations_run"] == 2
    assert len(loop["snapshots"]) == 2
    assert [s["commit"] for s in loop["snapshots"]] == [
        entry["commit"] for entry in meta["snapshot_history"]
    ]
    assert loop["snapshots"][1]["base_dirty"] is True
    assert [s["first_round"] for s in loop["snapshots"]] == [1, 3]
    assert loop["snapshot"] == {
        key: value for key, value in loop["snapshots"][-1].items() if key != "first_round"
    }
    assert loop["findings"]
    assert all(type(f["round"]) is int and f["round"] >= 1 for f in loop["findings"])


def _expected_index(snapshots: list[dict], round_no: int) -> int:
    return max(i for i, entry in enumerate(snapshots) if entry["first_round"] <= round_no)


def test_snapshot_index_when_an_iteration_leaves_the_artifact_unchanged(tmp_path):
    """The judge edits the artifact once, in iteration 1. Iteration 2 reviews
    that revision and leaves it alone, so iteration 3 reviews it again: three
    iterations, two revisions, and only `first_round` says which is which.
    The second friend raises a new finding in iteration 3 (round 5), which
    reviewed the revision first seen in round 3."""
    loop_repo = _repo(tmp_path)
    artifact = loop_repo / "spec.md"
    result = run_af(
        tmp_path,
        artifact,
        "--friend",
        "fake:judge_edit_a:repo",
        "--friend",
        "fake:judge_theme_new_late_b:repo",
        "--max-rounds",
        "2",
        "--max-loop-iterations",
        "3",
        mode="loop",
        env_extra={"AF_TEST_EDIT_ARTIFACT": str(artifact)},
    )
    assert result.returncode in (0, 1, 11), result.stderr
    run_dir = _only_run(tmp_path)
    meta = _meta(run_dir)
    assert meta["iterations_run"] == 3
    assert [entry["first_round"] for entry in meta["snapshot_history"]] == [1, 3]
    export = _export(run_dir)
    snapshots = export["snapshots"]
    assert len(snapshots) == 2 < meta["iterations_run"]
    assert [s["first_round"] for s in snapshots] == [1, 3]
    assert export["findings"]
    for finding in export["findings"]:
        assert finding["snapshot_index"] == _expected_index(snapshots, finding["round"])
    assert {f["snapshot_index"] for f in export["findings"]} == {0, 1}
    late = [f for f in export["findings"] if f["round"] == 5]
    assert late and all(f["snapshot_index"] == 1 for f in late)


def test_old_run_exports_with_nulls(gate_run, tmp_path):
    """Review Focus 3: a run written before these fields existed."""
    run_dir, _repo_dir, _claim_id = gate_run
    copied = _copy(run_dir, tmp_path)
    meta = _meta(copied)
    for entry in [meta["snapshot"], *meta["snapshot_history"]]:
        del entry["base_commit"], entry["base_dirty"]
        entry.pop("first_round", None)
    del meta["claim_states"]
    for row in [*meta["friends"], *meta["roster"]]:
        row.pop("fresh_host_worker", None)
    _write_meta(copied, meta)
    export = _export(copied)
    assert export["snapshot"]["base_commit"] is None
    assert export["snapshot"]["base_dirty"] is None
    assert export["snapshot"]["commit"] == meta["snapshot"]["commit"]
    assert [s["first_round"] for s in export["snapshots"]] == [None]
    assert export["findings"]
    assert {f["snapshot_index"] for f in export["findings"]} == {0}  # one snapshot covers all
    assert {f["state"] for f in export["findings"]} == {"unassessed"}
    assert {f["placement"] for f in export["findings"]} == {"summary"}
    assert all(friend["host_family"] is False for friend in export["friends"])


def test_orchestrator_origin_labelled(report_run, tmp_path):
    copied = _copy(report_run, tmp_path)
    records = _ledger(copied)
    first = next(r for r in records if r["type"] == "claim")
    first["origin"] = ["orchestrator"]
    (copied / "claims.jsonl").write_text(
        "".join(json.dumps(r, sort_keys=True) + "\n" for r in records)
    )
    assert _by_id(_export(copied))[first["id"]]["friends"] == ["afriend merge"]


def test_missing_run_json_is_named(report_run, tmp_path):
    copied = _copy(report_run, tmp_path)
    (copied / "run.json").unlink()
    with pytest.raises(ExportUnavailable, match=r"run\.json"):
        _export(copied)


def test_missing_ledger_is_an_empty_ledger(report_run, tmp_path):
    """claims.jsonl exists only once a claim is written."""
    copied = _copy(report_run, tmp_path)
    (copied / "claims.jsonl").unlink()
    export = _export(copied)
    assert export["findings"] == []
    assert export["counts"]["total"] == 0


@pytest.fixture(scope="module")
def clean_run(tmp_path_factory) -> Path:
    """Every friend found nothing, so no claims.jsonl was ever written."""
    base = tmp_path_factory.mktemp("clean")
    result = run_af(base, _artifact(base), *_friends("no_findings", "no_findings"))
    assert result.returncode == 0, result.stderr
    return _only_run(base)


def test_a_finished_run_with_no_findings_exports(clean_run):
    assert not (clean_run / "claims.jsonl").exists()
    export = _export(clean_run)
    assert export["findings"] == []
    assert export["counts"]["total"] == 0
    assert len(export["friends"]) == 2
    rendered = render_export(clean_run, root=clean_run.parent)
    assert "No findings from 2 friends." in rendered["summary_markdown"]
    assert "not a clean review" not in rendered["summary_markdown"]


def test_a_run_with_failed_friends_and_no_findings_exports(tmp_path):
    result = run_af(tmp_path, _artifact(tmp_path), *_friends("no_findings", "crash"))
    run_dir = _only_run(tmp_path)
    assert result.returncode in (0, 1, 11), result.stderr
    export = _export(run_dir)
    assert export["findings"] == []
    assert {friend["status"] for friend in export["friends"]} >= {"failed"}
    summary = render_export(run_dir, root=run_dir.parent)["summary_markdown"]
    assert "No findings from 2 friends." in summary
    assert "not a clean review" in summary


def test_a_run_that_has_not_finished_is_refused(report_run, tmp_path):
    copied = _copy(report_run, tmp_path)
    meta = _meta(copied)
    meta["lifecycle_state"] = "running"
    _write_meta(copied, meta)
    with pytest.raises(ExportUnavailable, match="not finished"):
        _export(copied)


def test_single_snapshot_index_is_zero_without_recorded_rounds(gate_run, tmp_path):
    """A non-loop run has exactly one snapshot; every finding was reviewed by it."""
    run_dir, _repo_dir, _claim_id = gate_run
    copied = _copy(run_dir, tmp_path)
    meta = _meta(copied)
    for entry in [meta["snapshot"], *meta["snapshot_history"]]:
        entry.pop("first_round", None)
    _write_meta(copied, meta)
    export = _export(copied)
    assert len(export["snapshots"]) == 1
    assert export["findings"]
    assert {f["snapshot_index"] for f in export["findings"]} == {0}


def test_snapshot_index_stays_null_when_several_snapshots_lack_rounds(gate_run, tmp_path):
    run_dir, _repo_dir, _claim_id = gate_run
    copied = _copy(run_dir, tmp_path)
    meta = _meta(copied)
    extra = dict(meta["snapshot_history"][0])
    meta["snapshot_history"] = [
        {k: v for k, v in entry.items() if k != "first_round"}
        for entry in (meta["snapshot_history"][0], extra)
    ]
    _write_meta(copied, meta)
    export = _export(copied)
    assert len(export["snapshots"]) == 2
    assert {f["snapshot_index"] for f in export["findings"]} == {None}
