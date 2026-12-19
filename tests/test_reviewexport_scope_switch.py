"""`build_export` over a loop that leaves repository scope for document scope.

When the reviewed file's symlink is retargeted outside the repository between
iterations, the successor snapshot has no commit. A finding raised in that
iteration must not look anchored to the earlier repository snapshot.
"""

import json
from pathlib import Path
import subprocess
import sys

from e2e_helpers import FAKE, _env, _git_commit, _git_repo
import pytest

from afriend import cli
from afriend.commands import run as run_module
from afriend.reviewexport import build_export

pytestmark = [pytest.mark.e2e, pytest.mark.git]


@pytest.fixture
def switched_run(monkeypatch, tmp_path) -> Path:
    repo = _git_repo(tmp_path / "repo")
    inside = repo / "inside.md"
    inside.write_text("# inside repository bytes\n")
    link = repo / "spec.md"
    link.symlink_to(inside)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True, env=_env())
    _git_commit(repo, "initial")
    outside = tmp_path / "outside.md"
    outside.write_text("# successor outside bytes\n")
    monkeypatch.setenv("AF_FAKE_FRIEND", f"{sys.executable} {FAKE}")
    monkeypatch.setenv("AF_NO_HTTP_DISCOVERY", "1")
    real_freeze = run_module.freeze_revision
    retargeted = False

    def retarget_then_freeze(*args, **kwargs):
        nonlocal retargeted
        if not retargeted:
            link.unlink()
            link.symlink_to(outside)
            retargeted = True
        return real_freeze(*args, **kwargs)

    monkeypatch.setattr(run_module, "freeze_revision", retarget_then_freeze)
    parsed = cli.build_parser().parse_args(
        [
            "run",
            str(link),
            "--qualification-policy",
            "distinct-sessions",
            "--mode",
            "loop",
            "--out",
            str(tmp_path / "runs"),
            "--friend",
            "fake:judge_uphold_a:repo",
            "--friend",
            "fake:judge_uphold_b",
            "--max-loop-iterations",
            "1",
        ]
    )
    assert cli.cmd_run(parsed) == 11
    return next((tmp_path / "runs").iterdir()).resolve()


def test_document_scope_rounds_do_not_map_to_the_repository_snapshot(switched_run):
    meta = json.loads((switched_run / "run.json").read_text())
    first, successor = meta["snapshot_history"]
    assert first["commit"] is not None and successor["commit"] is None
    export = build_export(switched_run, root=switched_run.parent)
    snapshots = export["snapshots"]
    assert [entry["commit"] for entry in snapshots] == [first["commit"], None]
    assert snapshots[1]["base_commit"] is None and snapshots[1]["base_dirty"] is None
    assert [entry["first_round"] for entry in snapshots] == [
        first["first_round"],
        successor.get("first_round"),
    ]
    assert export["snapshot"] is None
    assert export["findings"]
    for finding in export["findings"]:
        index = finding["snapshot_index"]
        later = successor.get("first_round") is not None and (
            finding["round"] >= successor["first_round"]
        )
        if later:
            assert index == 1
            assert snapshots[index]["commit"] is None
            assert finding["placement"] == "summary"
        elif index is not None:
            assert snapshots[index]["commit"] == first["commit"]


def test_a_document_round_never_reads_as_the_repository_snapshot(switched_run):
    """Make every round a document-scope one, whatever rounds the fakes ran."""
    meta = json.loads((switched_run / "run.json").read_text())
    meta["snapshot_history"][1]["first_round"] = 1
    (switched_run / "run.json").write_text(json.dumps(meta))
    export = build_export(switched_run, root=switched_run.parent)
    assert export["findings"]
    assert {f["snapshot_index"] for f in export["findings"]} == {1}
    assert {f["placement"] for f in export["findings"]} == {"summary"}


def test_unknown_rounds_with_a_document_entry_are_never_placed(switched_run):
    meta = json.loads((switched_run / "run.json").read_text())
    for entry in meta["snapshot_history"]:
        entry.pop("first_round", None)
    (switched_run / "run.json").write_text(json.dumps(meta))
    export = build_export(switched_run, root=switched_run.parent)
    assert export["findings"]
    assert {f["snapshot_index"] for f in export["findings"]} == {None}
    assert {f["placement"] for f in export["findings"]} == {"summary"}
