"""Contracts for immutable repository/artifact identity across resume."""

import dataclasses
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from afriend import isolation
from afriend.commands.environment import freeze_revision
from afriend.errors import UsageError
from afriend.runstore import RunStore
from afriend.snapshots import (
    SnapshotIdentity,
    history_from_meta,
    record_snapshot,
    resume_frozen_artifact,
    select_snapshot,
)

pytestmark = pytest.mark.git


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True)
    return result.stdout.strip()


@pytest.fixture
def halted_run(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    artifact = repo / "spec.md"
    artifact.write_text("# frozen contract\n", encoding="utf-8")
    store = RunStore(tmp_path / "runs", "run-halted")
    frozen, digest = store.artifact_copy(artifact)
    commit = isolation.snapshot_commit(repo)
    snapshot = {
        "repo_root": str(repo),
        "commit": commit,
        "tree": None,
        "artifact_path": str(artifact),
        "artifact_hash": digest,
        "predecessor": None,
        "source_path": "spec.md",
        "artifact_bound_to_snapshot": True,
    }
    meta = {
        "snapshot": snapshot,
        "artifact_path": str(artifact),
        "artifact_hash": digest,
    }
    run_json = store.run_dir / "run.json"
    store.write_run_json(meta)
    return SimpleNamespace(
        repo=repo,
        artifact=artifact,
        frozen=frozen,
        commit=commit,
        snapshot=snapshot,
        meta=meta,
        run_json=run_json,
        store=store,
    )


def _forbid_new_snapshot(monkeypatch):
    # SnapshotIdentity.create calls snapshot_commit_with_base; snapshot_commit
    # wraps it. Patch both so a snapshot created by either route fails the test.
    for name in ("snapshot_commit", "snapshot_commit_with_base"):
        monkeypatch.setattr(isolation, name, Mock(side_effect=AssertionError("new snapshot")))


def test_resume_uses_recorded_snapshot_without_creating_another(monkeypatch, halted_run):
    _forbid_new_snapshot(monkeypatch)
    identity = SnapshotIdentity.from_meta(halted_run.meta)
    assert identity.verify(halted_run.frozen).commit == halted_run.commit


def test_resume_selection_never_creates_a_replacement_snapshot(monkeypatch, halted_run):
    _forbid_new_snapshot(monkeypatch)
    selected = select_snapshot(
        halted_run.repo,
        halted_run.frozen,
        halted_run.meta["artifact_hash"],
        halted_run.meta,
    )
    assert selected.commit == halted_run.commit


def test_missing_saved_commit_refuses_resume_without_rewriting_run_json(halted_run):
    before = halted_run.run_json.read_bytes()
    with pytest.raises(UsageError, match=r"saved snapshot.*missing"):
        SnapshotIdentity.from_meta(
            {**halted_run.meta, "snapshot": {**halted_run.snapshot, "commit": "0" * 40}}
        ).verify(halted_run.frozen)
    assert halted_run.run_json.read_bytes() == before


@pytest.mark.parametrize(
    "layout, message",
    [
        ("missing", r"frozen artifact.*directory.*unavailable"),
        ("empty", r"frozen artifact.*exactly one"),
        ("multiple", r"frozen artifact.*exactly one"),
        ("directory", r"frozen artifact.*regular file"),
        ("symlink", r"frozen artifact.*regular file"),
    ],
)
def test_resume_frozen_artifact_layout_is_strict_and_actionable(tmp_path, layout, message):
    run_dir = tmp_path / "run"
    artifact_dir = run_dir / "artifact"
    if layout != "missing":
        artifact_dir.mkdir(parents=True)
    if layout == "multiple":
        (artifact_dir / "one.md").write_text("one")
        (artifact_dir / "two.md").write_text("two")
    elif layout == "directory":
        (artifact_dir / "spec.md").mkdir()
    elif layout == "symlink":
        target = tmp_path / "target.md"
        target.write_text("target")
        (artifact_dir / "spec.md").symlink_to(target)

    with pytest.raises(UsageError, match=message):
        resume_frozen_artifact(run_dir)


def test_resume_frozen_artifact_selects_the_only_regular_file(tmp_path):
    artifact_dir = tmp_path / "run" / "artifact"
    artifact_dir.mkdir(parents=True)
    expected = artifact_dir / "spec.md"
    expected.write_text("# frozen\n")
    assert resume_frozen_artifact(tmp_path / "run") == expected


@pytest.mark.parametrize("meta", [None, [], "metadata", 7, True, {1: "not a string key"}])
def test_outer_snapshot_metadata_must_be_a_mapping(meta):
    with pytest.raises(UsageError, match=r"snapshot metadata.*object"):
        SnapshotIdentity.from_meta(meta)


@pytest.mark.parametrize(
    "field, invalid",
    [
        ("repo_root", []),
        ("commit", {}),
        ("tree", []),
        ("artifact_path", None),
        ("artifact_hash", 7),
        ("predecessor", ["not", "a", "reference"]),
    ],
)
def test_an_invalid_nested_field_is_named_in_the_refusal(field, invalid):
    """The snapshot is otherwise complete, so the message names the one bad
    field rather than the first one a partial shape happens to be missing."""
    snapshot = {
        "repo_root": None,
        "commit": None,
        "tree": None,
        "artifact_path": "artifact/spec.md",
        "artifact_hash": "sha256:" + "0" * 64,
        "predecessor": None,
        "source_path": None,
        "artifact_bound_to_snapshot": False,
    }
    with pytest.raises(UsageError, match=field):
        SnapshotIdentity.from_meta({"snapshot": {**snapshot, field: invalid}})


def test_unusable_nested_snapshot_is_contextual():
    with pytest.raises(UsageError, match=r"saved snapshot.*object"):
        SnapshotIdentity.from_meta({"snapshot": None})


@pytest.mark.parametrize(
    "commit",
    [
        "abc123",
        "HEAD",
        "f" * 39,
        "f" * 41,
        "--help",
        "0" * 39 + ";",
        "0" * 39 + "\n",
    ],
)
def test_invalid_commit_is_rejected_before_any_git_subprocess(monkeypatch, halted_run, commit):
    git = Mock(side_effect=AssertionError("git invoked"))
    monkeypatch.setattr("afriend.gitproc.subprocess.Popen", git)
    with pytest.raises(UsageError, match="40 hexadecimal"):
        SnapshotIdentity.from_meta(
            {**halted_run.meta, "snapshot": {**halted_run.snapshot, "commit": commit}}
        ).verify(halted_run.frozen)
    git.assert_not_called()


def test_artifact_hash_mismatch_fails_before_git(monkeypatch, halted_run):
    git = Mock(side_effect=AssertionError("git invoked"))
    monkeypatch.setattr("afriend.gitproc.subprocess.Popen", git)
    identity = SnapshotIdentity.from_meta(
        {
            **halted_run.meta,
            "snapshot": {**halted_run.snapshot, "artifact_hash": "sha256:" + "1" * 64},
        }
    )
    with pytest.raises(UsageError, match=r"artifact hash.*saved snapshot"):
        identity.verify(halted_run.frozen)
    git.assert_not_called()


def test_unavailable_saved_repository_is_actionable(halted_run, tmp_path):
    identity = dataclasses.replace(
        SnapshotIdentity.from_meta(halted_run.meta),
        repo_root=tmp_path / "missing-repository",
    )
    with pytest.raises(UsageError, match=r"saved snapshot.*repository.*unavailable"):
        identity.verify(halted_run.frozen)


def test_repository_filesystem_error_is_translated(monkeypatch, halted_run):
    identity = SnapshotIdentity.from_meta(halted_run.meta)
    real_is_dir = Path.is_dir

    def hostile_is_dir(path):
        if path == identity.repo_root:
            raise OSError("hostile repository path")
        return real_is_dir(path)

    monkeypatch.setattr(Path, "is_dir", hostile_is_dir)
    with pytest.raises(UsageError, match=r"repository.*unavailable.*hostile"):
        identity.verify(halted_run.frozen)


def test_git_launch_filesystem_error_is_translated(monkeypatch, halted_run):
    identity = SnapshotIdentity.from_meta(halted_run.meta)
    monkeypatch.setattr(
        "afriend.gitproc.subprocess.Popen",
        Mock(side_effect=OSError("argument list too long")),
    )
    with pytest.raises(UsageError, match=r"saved snapshot.*unavailable.*argument list"):
        identity.verify(halted_run.frozen)


def test_saved_repository_must_still_be_its_recorded_root(halted_run):
    nested = halted_run.repo / "nested"
    nested.mkdir()
    identity = dataclasses.replace(SnapshotIdentity.from_meta(halted_run.meta), repo_root=nested)
    with pytest.raises(UsageError, match=r"saved snapshot.*repository root.*does not match"):
        identity.verify(halted_run.frozen)


def test_tree_mismatch_refuses_the_saved_identity(halted_run):
    identity = dataclasses.replace(SnapshotIdentity.from_meta(halted_run.meta), tree="f" * 40)
    with pytest.raises(UsageError, match="saved snapshot tree does not match"):
        identity.verify(halted_run.frozen)


@pytest.mark.parametrize(
    "snapshot, message",
    [
        (None, "snapshot must be an object"),
        ([], "snapshot must be an object"),
        ({}, "repo_root"),
        (
            {
                "repo_root": ["/tmp/repo"],
                "commit": None,
                "tree": None,
                "artifact_path": "spec.md",
                "artifact_hash": "sha256:" + "0" * 64,
                "predecessor": None,
            },
            "repo_root",
        ),
        (
            {
                "repo_root": None,
                "commit": None,
                "tree": None,
                "artifact_path": {"path": "spec.md"},
                "artifact_hash": "sha256:" + "0" * 64,
                "predecessor": None,
            },
            "artifact_path",
        ),
        (
            {
                "repo_root": None,
                "commit": None,
                "tree": None,
                "artifact_path": "spec.md",
                "artifact_hash": ["sha256:" + "0" * 64],
                "predecessor": None,
            },
            "artifact_hash",
        ),
        (
            {
                "repo_root": None,
                "commit": None,
                "tree": None,
                "artifact_path": "spec.md",
                "artifact_hash": "sha256:" + "0" * 64,
            },
            "predecessor",
        ),
    ],
)
def test_malformed_nested_snapshot_fields_are_refused(snapshot, message):
    with pytest.raises(UsageError, match=message):
        SnapshotIdentity.from_meta({"snapshot": snapshot})


def test_repo_and_commit_must_be_present_together(halted_run):
    raw = {
        "repo_root": str(halted_run.repo),
        "commit": None,
        "tree": None,
        "artifact_path": str(halted_run.artifact),
        "artifact_hash": halted_run.meta["artifact_hash"],
        "predecessor": None,
    }
    with pytest.raises(UsageError, match=r"repo_root.*commit"):
        SnapshotIdentity.from_meta({"snapshot": raw})


def test_verify_derives_the_tree_and_persists_a_complete_identity(halted_run):
    verified = SnapshotIdentity.from_meta(halted_run.meta).verify(halted_run.frozen)
    assert verified.tree == _git(halted_run.repo, "rev-parse", f"{halted_run.commit}^{{tree}}")

    meta = dict(halted_run.meta)
    history = history_from_meta(meta, verified)
    record_snapshot(meta, verified, history)
    halted_run.store.write_run_json(meta)

    persisted = json.loads(halted_run.run_json.read_text(encoding="utf-8"))
    assert persisted["snapshot"]["tree"] == verified.tree
    assert persisted["snapshot_history"] == [persisted["snapshot"]]


def _repo_successor(identity):
    return dataclasses.replace(
        identity,
        commit="f" * 40,
        tree="e" * 40,
        artifact_path="artifact/revised.md",
        artifact_hash="sha256:" + "1" * 64,
        predecessor=identity.commit,
    )


@pytest.mark.parametrize("history", [None, [], {}, "history"])
def test_present_invalid_snapshot_history_is_not_treated_as_absent(halted_run, history):
    current = SnapshotIdentity.from_meta(halted_run.meta).verify(halted_run.frozen)
    with pytest.raises(UsageError, match=r"snapshot_history"):
        history_from_meta({"snapshot_history": history}, current)


def test_absent_snapshot_history_yields_the_current_identity(halted_run):
    current = SnapshotIdentity.from_meta(halted_run.meta).verify(halted_run.frozen)
    assert history_from_meta({}, current) == [current]


def test_snapshot_history_requires_predecessor_linkage_and_current_final(halted_run):
    first = SnapshotIdentity.from_meta(halted_run.meta).verify(halted_run.frozen)
    current = _repo_successor(first)
    broken = dataclasses.replace(current, predecessor="0" * 40)

    with pytest.raises(UsageError, match=r"snapshot_history.*predecessor"):
        history_from_meta({"snapshot_history": [first.to_dict(), broken.to_dict()]}, current)
    with pytest.raises(UsageError, match=r"snapshot_history.*current.*final"):
        history_from_meta({"snapshot_history": [first.to_dict(), current.to_dict()]}, first)


@pytest.mark.parametrize("positions", [(0, 0), (0, 1, 0)])
def test_snapshot_history_rejects_adjacent_and_nonadjacent_duplicate_identities(
    halted_run, positions
):
    first = SnapshotIdentity.from_meta(halted_run.meta).verify(halted_run.frozen)
    second = _repo_successor(first)
    identities = [first if position == 0 else second for position in positions]
    current = identities[-1]

    with pytest.raises(UsageError, match=r"snapshot_history.*duplicate"):
        history_from_meta(
            {"snapshot_history": [identity.to_dict() for identity in identities]}, current
        )


def test_non_repo_snapshot_history_uses_artifact_hash_predecessors():
    first = SnapshotIdentity(None, None, None, "artifact/spec.md", "sha256:" + "1" * 64)
    current = SnapshotIdentity(
        None,
        None,
        None,
        "artifact/revised.md",
        "sha256:" + "2" * 64,
        predecessor=first.artifact_hash,
    )
    meta = {"snapshot_history": [first.to_dict(), current.to_dict()]}

    assert history_from_meta(meta, current) == [first, current]

    broken = dataclasses.replace(current, predecessor="sha256:" + "3" * 64)
    with pytest.raises(UsageError, match=r"snapshot_history.*predecessor"):
        history_from_meta({"snapshot_history": [first.to_dict(), broken.to_dict()]}, broken)


def test_record_snapshot_rejects_duplicate_identity_tokens(halted_run):
    first = SnapshotIdentity.from_meta(halted_run.meta).verify(halted_run.frozen)
    second = _repo_successor(first)
    meta: dict[str, object] = {}

    with pytest.raises(UsageError, match=r"snapshot_history.*duplicate"):
        record_snapshot(meta, first, [first, second, first])

    assert meta == {}


def test_snapshot_fields_and_history_have_deterministic_order(halted_run):
    identity = SnapshotIdentity.from_meta(halted_run.meta).verify(halted_run.frozen)
    meta: dict[str, object] = {}
    record_snapshot(meta, identity, [identity])

    assert list(meta) == ["snapshot", "snapshot_history"]
    assert list(meta["snapshot"]) == [
        "repo_root",
        "commit",
        "tree",
        "artifact_path",
        "artifact_hash",
        "predecessor",
        "source_path",
        "artifact_bound_to_snapshot",
        "base_commit",
        "base_dirty",
    ]
    assert meta["snapshot_history"] == [identity.to_dict()]


def test_unchanged_loop_revision_creates_no_successor(monkeypatch, halted_run):
    identity = SnapshotIdentity.from_meta(halted_run.meta).verify(halted_run.frozen)
    create = Mock(side_effect=AssertionError("successor created"))
    monkeypatch.setattr(SnapshotIdentity, "create", create)

    revision = freeze_revision(
        halted_run.store,
        halted_run.artifact,
        halted_run.frozen,
        halted_run.meta["artifact_hash"],
        False,
        None,
        identity,
        2,
    )

    assert revision.identity == identity
    create.assert_not_called()


def test_changed_loop_revision_creates_one_successor_pointing_to_predecessor(
    monkeypatch, halted_run
):
    identity = SnapshotIdentity.from_meta(halted_run.meta).verify(halted_run.frozen)
    halted_run.artifact.write_text("# revised contract\n", encoding="utf-8")
    real_create = SnapshotIdentity.create
    create = Mock(wraps=real_create)
    monkeypatch.setattr(SnapshotIdentity, "create", create)

    revision = freeze_revision(
        halted_run.store,
        halted_run.artifact,
        halted_run.frozen,
        halted_run.meta["artifact_hash"],
        False,
        halted_run.meta["artifact_hash"],
        identity,
        2,
    )

    assert create.call_count == 1
    assert revision.identity.commit != identity.commit
    assert revision.identity.predecessor == identity.commit
    assert revision.identity.artifact_hash == revision.digest
    assert revision.identity.tree == _git(
        halted_run.repo, "rev-parse", f"{revision.identity.commit}^{{tree}}"
    )


def test_first_fresh_loop_revision_detects_change_since_initial_identity(monkeypatch, halted_run):
    identity = SnapshotIdentity.from_meta(halted_run.meta).verify(halted_run.frozen)
    halted_run.artifact.write_text("# changed before iteration one\n", encoding="utf-8")
    real_create = SnapshotIdentity.create
    create = Mock(wraps=real_create)
    monkeypatch.setattr(SnapshotIdentity, "create", create)

    revision = freeze_revision(
        halted_run.store,
        halted_run.artifact,
        halted_run.frozen,
        halted_run.meta["artifact_hash"],
        False,
        None,
        identity,
        1,
    )

    assert create.call_count == 1
    assert revision.identity.predecessor == identity.commit
    assert revision.identity.artifact_hash == revision.digest
    assert revision.identity.artifact_hash != identity.artifact_hash
