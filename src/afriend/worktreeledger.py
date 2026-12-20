"""Which git worktrees a run created, so `doctor --gc` can unregister them.

A worktree's registration lives in the *source* repository, not in the run
directory. Deleting an abandoned run's directory therefore left `git
worktree list` naming paths that no longer existed, and a worktree created
under a temporary directory by a run that was killed outright was never
found at all. Each run now appends one line per worktree to
`worktrees.jsonl` in its own directory, *before* `git worktree add` runs,
so even a process killed mid-add leaves a record that names the owning
repository.
"""

import contextlib
import json
import os
from pathlib import Path

from . import isolation
from .errors import AfError
from .secureio import secure_open_append, secure_read_bytes

LEDGER_NAME = "worktrees.jsonl"
_MAX_LEDGER_BYTES = 1 << 20


def record(run_dir: Path, root: Path, repo: Path, dest: Path) -> None:
    """Append `(repo, dest)` to the run's ledger; `root` is the runs root."""
    line = json.dumps({"repo": str(Path(repo).resolve()), "path": str(Path(dest))}) + "\n"
    payload = line.encode("utf-8")
    descriptor = secure_open_append(Path(run_dir) / LEDGER_NAME, root=Path(root))
    try:
        view = memoryview(payload)
        while view:
            view = view[os.write(descriptor, view) :]
    finally:
        os.close(descriptor)


def read(run_dir: Path, root: Path | None = None) -> list[tuple[Path, Path]]:
    """Every well-formed `(repo, dest)` the run recorded; [] if none."""
    run_dir = Path(run_dir)
    ledger = run_dir / LEDGER_NAME
    if not ledger.is_file():
        return []
    try:
        raw = secure_read_bytes(
            ledger, root=run_dir.parent if root is None else root, max_bytes=_MAX_LEDGER_BYTES
        )
    except (OSError, ValueError, AfError):
        return []
    entries: list[tuple[Path, Path]] = []
    for line in raw.decode("utf-8", errors="replace").splitlines():
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            repo, dest = item.get("repo"), item.get("path")
            if isinstance(repo, str) and isinstance(dest, str):
                entries.append((Path(repo), Path(dest)))
    return entries


def _same(a: Path, b: Path) -> bool:
    return os.path.realpath(a) == os.path.realpath(b)


def release(entries: list[tuple[Path, Path]]) -> list[str]:
    """Remove and unregister every recorded worktree; return what remains.

    `git worktree remove --force` deletes the directory and its
    registration, and drops the registration alone when the directory is
    already gone. Only the recorded paths are touched: a repo-wide `git
    worktree prune` would also drop the operator's own stale registrations
    (a worktree on an unmounted drive, say). A repository that no longer
    exists holds no registration to drop. Anything still listed afterwards
    is residue, reported rather than silently left.
    """
    by_repo: dict[Path, list[Path]] = {}
    for repo, dest in entries:
        by_repo.setdefault(repo, []).append(dest)
    residue: list[str] = []
    for repo, dests in by_repo.items():
        if not repo.is_dir():
            continue
        try:
            listed = isolation.registered_worktrees(repo)
            for dest in dests:
                if any(_same(dest, path) for path in listed):
                    with contextlib.suppress(AfError):
                        isolation.remove_worktree(repo, dest)
            listed = isolation.registered_worktrees(repo)
        except (AfError, OSError) as exc:
            residue.append(f"{repo}: {exc}")
            continue
        residue.extend(
            f"{repo}: {dest}" for dest in dests if any(_same(dest, path) for path in listed)
        )
    return residue
