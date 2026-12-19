"""The snapshot records the branch commit it was built on, and whether it differs."""

from pathlib import Path
import subprocess

from e2e_helpers import _git_commit, _git_repo
import pytest

from afriend import isolation
from afriend.snapshots import SnapshotIdentity

pytestmark = pytest.mark.git


def _head(repo: Path) -> str:
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def _committed_repo(tmp_path: Path) -> Path:
    repo = _git_repo(tmp_path / "repo")
    (repo / "a.txt").write_text("one\n", encoding="utf-8")
    subprocess.run(["git", "add", "a.txt"], cwd=repo, check=True, capture_output=True)
    _git_commit(repo, "first")
    return repo


def test_clean_tree_records_head_and_not_dirty(tmp_path):
    repo = _committed_repo(tmp_path)
    commit, base, dirty = isolation.snapshot_commit_with_base(repo)
    assert base == _head(repo)
    assert dirty is False
    assert commit != base
    assert isolation.snapshot_commit(repo) != ""


def test_modified_tracked_file_is_dirty(tmp_path):
    repo = _committed_repo(tmp_path)
    (repo / "a.txt").write_text("two\n", encoding="utf-8")
    _commit, base, dirty = isolation.snapshot_commit_with_base(repo)
    assert base == _head(repo)
    assert dirty is True


def test_untracked_file_is_dirty(tmp_path):
    repo = _committed_repo(tmp_path)
    (repo / "new.txt").write_text("x\n", encoding="utf-8")
    _commit, base, dirty = isolation.snapshot_commit_with_base(repo)
    assert base == _head(repo)
    assert dirty is True


def test_unborn_head_has_no_base(tmp_path):
    repo = _git_repo(tmp_path / "repo")
    (repo / "new.txt").write_text("x\n", encoding="utf-8")
    _commit, base, dirty = isolation.snapshot_commit_with_base(repo)
    assert base is None
    assert dirty is True


def _identity(base_commit, base_dirty):
    return SnapshotIdentity(
        repo_root=Path("/r"),
        commit="a" * 40,
        tree="b" * 40,
        artifact_path="/frozen/spec.md",
        artifact_hash="sha256:" + "c" * 64,
        base_commit=base_commit,
        base_dirty=base_dirty,
    )


def test_identity_round_trips_base_fields():
    original = _identity("d" * 40, True)
    data = original.to_dict()
    assert data["base_commit"] == "d" * 40
    assert data["base_dirty"] is True
    loaded = SnapshotIdentity._from_dict(data)
    assert loaded.base_commit == "d" * 40
    assert loaded.base_dirty is True


def test_old_snapshot_dict_without_base_fields_loads():
    data = _identity(None, None).to_dict()
    del data["base_commit"]
    del data["base_dirty"]
    loaded = SnapshotIdentity._from_dict(data)
    assert loaded.base_commit is None
    assert loaded.base_dirty is None


def test_loader_rejects_wrong_base_field_types():
    from afriend.errors import UsageError

    data = _identity(None, None).to_dict()
    data["base_dirty"] = "yes"
    with pytest.raises(UsageError):
        SnapshotIdentity._from_dict(data)
    data = _identity(None, None).to_dict()
    data["base_commit"] = 7
    with pytest.raises(UsageError):
        SnapshotIdentity._from_dict(data)


def test_create_records_base_fields(tmp_path):
    from afriend.runstore import RunStore

    repo = _committed_repo(tmp_path)
    artifact = repo / "spec.md"
    artifact.write_text("# spec\n", encoding="utf-8")
    store = RunStore(tmp_path / "runs", "run-base")
    frozen, digest = store.artifact_copy(artifact)
    identity = SnapshotIdentity.create(repo, frozen, digest)
    assert identity.base_commit == _head(repo)
    assert identity.base_dirty is True  # spec.md is untracked


# --- The round that first reviewed each revision ----------------------------


def test_history_entries_record_their_first_round():
    from afriend.snapshots import history_first_rounds, history_from_meta, record_snapshot

    current = _identity("d" * 40, False)
    meta: dict[str, object] = {}
    record_snapshot(meta, current, [current], first_rounds=[1])
    assert meta["snapshot_history"] == [{**current.to_dict(), "first_round": 1}]
    assert "first_round" not in meta["snapshot"]
    history = history_from_meta(meta, current)
    assert history == [current]
    assert history_first_rounds(meta, history) == [1]
    # Rewriting the history without new values keeps the saved ones.
    record_snapshot(meta, current, history)
    assert meta["snapshot_history"][0]["first_round"] == 1


def test_history_entries_without_first_round_still_load():
    from afriend.snapshots import history_first_rounds, history_from_meta, record_snapshot

    current = _identity(None, None)
    meta: dict[str, object] = {}
    record_snapshot(meta, current, [current])
    assert "first_round" not in meta["snapshot_history"][0]
    history = history_from_meta(meta, current)
    assert history == [current]
    assert history_first_rounds(meta, history) == [None]


@pytest.mark.parametrize("value", ["1", 0, -2, True, 1.0])
def test_a_malformed_first_round_is_refused(value):
    from afriend.errors import UsageError
    from afriend.snapshots import history_from_meta

    current = _identity(None, None)
    meta = {"snapshot_history": [{**current.to_dict(), "first_round": value}]}
    with pytest.raises(UsageError, match="first_round"):
        history_from_meta(meta, current)
