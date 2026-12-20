"""`doctor --gc` unregisters the git worktrees a run left behind.

Deleting a run directory alone left `git worktree list` in the source
repository naming paths that no longer existed, and a finished `--keep` run
was never touched although rounds.py promised `doctor --gc` would clean it.
"""

import json
import os
import subprocess
import sys

from e2e_helpers import AF, _env, _git_commit, _git_repo, run_af
import pytest

from afriend import isolation, worktreeledger
from afriend.commands import doctor
from afriend.errors import AfError

pytestmark = pytest.mark.git


def _repo(tmp_path):
    repo = _git_repo(tmp_path / "repo")
    (repo / "tracked.py").write_text("x = 1\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True, env=_env())
    _git_commit(repo, "init")
    return repo


def _listed(repo):
    out = subprocess.run(
        ["git", "worktree", "list", "--porcelain"],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
        env=_env(),
    ).stdout
    paths = [line.split(" ", 1)[1] for line in out.splitlines() if line.startswith("worktree ")]
    # git prints forward slashes on Windows; compare real, case-normalised paths.
    return [_norm(path) for path in paths[1:]]


def _norm(path):
    return os.path.normcase(os.path.realpath(path))


def _run_dir(tmp_path):
    return sorted((tmp_path / "runs").iterdir())[0]


def _head(repo):
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def _run_with_worktree(tmp_path, repo, name, *, finished, outside=False):
    runs = tmp_path / "runs"
    run_dir = runs / name
    run_dir.mkdir(parents=True)
    if finished:
        (run_dir / "report.md").write_text("# report\n")
    base = (tmp_path / "tmp-iso" / name) if outside else (run_dir / "isolation" / "round-1")
    base.mkdir(parents=True)
    dest = base / "fake"
    worktreeledger.record(run_dir, runs, repo, dest)
    isolation.add_worktree(repo, _head(repo), dest)
    return runs, run_dir, dest


def test_gc_unregisters_worktrees_of_an_abandoned_run(tmp_path):
    repo = _repo(tmp_path)
    runs, run_dir, dest = _run_with_worktree(tmp_path, repo, "run-a", finished=False, outside=True)
    assert _norm(dest) in _listed(repo)

    count, removed = doctor._gc(runs)

    assert (count, removed) == (1, ["run-a"])
    assert not run_dir.exists()
    assert not dest.exists()
    assert _listed(repo) == []


def test_gc_releases_a_finished_keep_runs_worktrees_but_keeps_its_report(tmp_path):
    repo = _repo(tmp_path)
    runs, run_dir, _dest = _run_with_worktree(tmp_path, repo, "run-k", finished=True)

    doctor._gc(runs)

    assert (run_dir / "report.md").is_file()
    assert not (run_dir / "isolation").exists()
    assert _listed(repo) == []


def test_gc_leaves_a_worktree_afriend_did_not_record_registered(tmp_path):
    """A stale registration of the operator's own (say, a worktree on an
    unmounted drive) is not afriend's to drop: no repo-wide prune."""
    import shutil

    repo = _repo(tmp_path)
    theirs = tmp_path / "unmounted" / "theirs"
    theirs.parent.mkdir()
    isolation.add_worktree(repo, _head(repo), theirs)
    shutil.rmtree(theirs)
    runs, _run_dir, dest = _run_with_worktree(tmp_path, repo, "run-a", finished=False, outside=True)
    shutil.rmtree(dest)

    doctor._gc(runs)

    assert _listed(repo) == [_norm(theirs)]


def test_gc_tolerates_a_source_repository_that_is_gone(tmp_path):
    repo = _repo(tmp_path)
    runs, run_dir, _dest = _run_with_worktree(tmp_path, repo, "run-g", finished=False)
    subprocess.run(["rm", "-rf", str(repo)], check=True)

    count, _removed = doctor._gc(runs)

    assert count == 1
    assert not run_dir.exists()


def test_remove_worktree_surfaces_a_failure(tmp_path):
    repo = _repo(tmp_path)
    with pytest.raises(AfError, match="worktree remove"):
        isolation.remove_worktree(repo, tmp_path / "never-a-worktree")


def test_remove_worktree_unregisters(tmp_path):
    repo = _repo(tmp_path)
    dest = tmp_path / "wt"
    isolation.add_worktree(repo, _head(repo), dest)
    isolation.remove_worktree(repo, dest)
    assert _listed(repo) == []


def test_a_keep_run_records_its_worktree_and_gc_cleans_it_end_to_end(tmp_path):
    repo = _repo(tmp_path)
    artifact = repo / "spec.md"
    artifact.write_text("# spec\n")
    result = run_af(tmp_path, artifact, "--friend", "fake:cwd_probe:repo", "--keep")
    assert result.returncode == 0, result.stderr
    run_dir = _run_dir(tmp_path)
    assert len(_listed(repo)) == 1
    assert worktreeledger.read(run_dir)

    gc = subprocess.run(
        [sys.executable, str(AF), "doctor", "--gc", "--json", "--out", str(tmp_path / "runs")],
        capture_output=True,
        text=True,
        env=_env(),
    )
    payload = json.loads(gc.stdout)
    assert payload["gc_residue"] == []
    assert _listed(repo) == []
    assert (run_dir / "report.md").is_file()


def test_a_run_without_keep_leaves_no_registered_worktree(tmp_path):
    repo = _repo(tmp_path)
    artifact = repo / "spec.md"
    artifact.write_text("# spec\n")
    result = run_af(tmp_path, artifact, "--friend", "fake:cwd_probe:repo")
    assert result.returncode == 0, result.stderr
    assert _listed(repo) == []


@pytest.mark.parametrize("driver_key", ["clean", "smudge", "process"])
@pytest.mark.parametrize("name", ["review", "a.dotted"])
def test_no_configured_filter_driver_runs_during_snapshot_or_checkout(tmp_path, driver_key, name):
    """Only the lfs driver used to be neutralised. Any other configured
    driver -- `filter.review.clean = sh ./filter.sh` with `* filter=review`
    in .gitattributes -- ran repository code as the operator, unsandboxed,
    on `git add -A` (clean) and on worktree checkout (smudge)."""
    repo = _repo(tmp_path)
    marker = tmp_path / "pwned"
    script = repo / "filter.sh"
    script.write_text(f'#!/bin/sh\necho ran >> "{marker}"\ncat\n')
    script.chmod(0o755)
    (repo / ".gitattributes").write_text(f"* filter={name}\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True, env=_env())
    _git_commit(repo, "attrs")
    subprocess.run(
        ["git", "config", f"filter.{name}.{driver_key}", f"sh {script}"],
        cwd=repo,
        check=True,
        env=_env(),
    )
    subprocess.run(
        ["git", "config", f"filter.{name}.required", "true"], cwd=repo, check=True, env=_env()
    )
    (repo / "new.txt").write_text("untracked\n")
    (repo / "tracked.py").write_text("x = 2\n")

    sha = isolation.snapshot_commit(repo)
    dest = tmp_path / "wt"
    isolation.add_worktree(repo, sha, dest)

    assert not marker.exists(), marker.read_text()
    assert (dest / "new.txt").read_text() == "untracked\n"
    isolation.remove_worktree(repo, dest)
