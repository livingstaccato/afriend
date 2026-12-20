"""Snapshot the repository and hand each friend an isolated copy.

`git stash create` is deliberately not used: its synopsis is
`git stash create [<message>]` with no -u, so it omits untracked files. A
newly added file would then appear in the diff artifact but be missing from
the worktree, forcing every claim about it to 'unverifiable' and blaming the
judge for a broken snapshot. Instead, a temporary index is populated with
`git add -A` (tracked, staged, and untracked-but-not-ignored files alike) and
turned into a commit object with `commit-tree`, without ever touching the
operator's real index or working tree.
"""

import os
from pathlib import Path
import tempfile
import threading

from . import gitproc
from .errors import AfError
from .secureio import secure_copy, secure_mkdir

# The hardened flags, and the bounded runner that prepends them, live in
# gitproc so that every git call shares one deadline-and-abort path.
NO_HOOKS = gitproc.NO_HOOKS
SAFE_GIT_CONFIG = gitproc.SAFE_GIT_CONFIG

# Snapshot identity depends on the frozen artifact's raw bytes on disk
# exactly matching the git blob's bytes for that same path (see
# snapshots.py's SnapshotIdentity.verify, which hashes both and compares).
# `core.autocrlf=true` -- the standard Git for Windows installer default --
# breaks that: `git add` converts CRLF to LF while staging, so the blob it
# writes is not a byte-for-byte copy of the file that was hashed. Found by
# running this tool's own test suite on Windows: every snapshot-identity
# test failed with "saved commit artifact does not match the frozen
# artifact identity" despite the artifact never having been edited between
# freeze and verify. Forcing it off here, on both the snapshot commit and
# the worktree checkout a friend actually reads from, makes content flow
# through byte-for-byte regardless of the operator's ambient git config --
# on any platform, not just Windows, since nothing stops a POSIX user from
# setting the same option. `core.safecrlf=false` alongside it suppresses a
# warning-turned-error some git versions raise for a file whose line
# endings would otherwise become inconsistent after conversion; irrelevant
# once conversion itself is off, but harmless to state explicitly.
NO_CRLF_CONVERSION = ["-c", "core.autocrlf=false", "-c", "core.safecrlf=false"]

# Identity stamped on the throwaway snapshot commit (see snapshot_commit).
# Deliberately not the operator's own identity: the object is internal, never
# pushed, and depending on ambient git config made repo scope fail wherever
# none was set.
SNAPSHOT_IDENTITY_NAME = "afriend"
SNAPSHOT_IDENTITY_EMAIL = "af-snapshot@localhost"


def _git(
    repo: Path,
    *args: str,
    env: dict[str, str] | None = None,
    timeout_s: float | None = None,
    abort_event: threading.Event | None = None,
) -> str:
    result = gitproc.run_git(repo, *args, env=env, timeout_s=timeout_s, abort_event=abort_event)
    if result.returncode != 0:
        raise AfError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout.strip()


_FILTER_KEY_SUFFIXES = (".clean", ".smudge", ".process", ".required")


def filter_overrides(
    repo: Path,
    timeout_s: float | None = None,
    abort_event: threading.Event | None = None,
) -> list[str]:
    """`-c` flags that disable every filter driver `repo` has configured.

    SAFE_GIT_CONFIG blanks only the lfs driver. Any other configured driver
    -- `filter.review.clean = sh ./filter.sh` with `* filter=review` in a
    committed .gitattributes -- would run as the operator, outside any
    sandbox, on `git add -A` (clean) and on worktree checkout (smudge).
    Attributes cannot be switched off from the command line (the in-tree
    .gitattributes and $GIT_DIR/info/attributes are always read), but a
    driver git cannot find a command for is a no-op, so each configured
    driver's commands are overridden with empty values and `required` is
    forced off -- the same mechanism SAFE_GIT_CONFIG already uses for lfs.
    Enumerated per call, from the same config (includes and all) git itself
    is about to read.
    """
    result = gitproc.run_git(
        repo,
        "config",
        "--includes",
        "--get-regexp",
        r"^filter\..+\.(clean|smudge|process|required)$",
        timeout_s=timeout_s,
        abort_event=abort_event,
    )
    if result.returncode not in (0, 1):  # 1: nothing matched
        raise AfError(f"git config failed: {result.stderr.strip()}")
    names: set[str] = set()
    for line in result.stdout.splitlines():
        key = line.split(maxsplit=1)[0] if line.strip() else ""
        for suffix in _FILTER_KEY_SUFFIXES:
            if key.startswith("filter.") and key.endswith(suffix):
                names.add(key[len("filter.") : -len(suffix)])
    flags: list[str] = []
    for name in sorted(names):
        for setting in ("clean=", "smudge=", "process=", "required=false"):
            flags += ["-c", f"filter.{name}.{setting}"]
    return flags


def _resolve_head(
    repo: Path, timeout_s: float | None = None, abort_event: threading.Event | None = None
) -> str | None:
    """Return HEAD's sha, or None if the branch is unborn (repo has no
    commits yet). Distinct from "not a git repository at all", which is
    checked separately so that case gets its own clear error instead of
    silently being treated as an empty repo.
    """
    result = gitproc.run_git(
        repo, "rev-parse", "--verify", "-q", "HEAD", timeout_s=timeout_s, abort_event=abort_event
    )
    if result.returncode == 0:
        return result.stdout.strip()
    return None


def _require_repo_root(
    repo: Path, timeout_s: float | None = None, abort_event: threading.Event | None = None
) -> None:
    """Raise AfError unless `repo` is itself the root of a git repository.

    Checked by identity against `git rev-parse --show-toplevel`, not by
    `.git`'s mere presence: `.git` is a FILE (not a directory) in a linked
    worktree or a submodule, so a bare `.exists()` check can't tell those
    apart from "not a repository at all", and it also can't tell a genuine
    repository root apart from a subdirectory nested inside a larger repo
    (git's own upward `.git` search finds the outer repo either way).
    `--show-toplevel` reports a linked worktree's own root (not the main
    repo it was created from) and a submodule's own root (its own repo
    boundary), so both are correctly accepted; a nested, non-root
    subdirectory reports the *enclosing* repo's root, which does not match
    `repo` and is correctly rejected -- verified directly against real git
    worktrees and submodules before writing this.
    """
    resolved = repo.resolve()
    result = gitproc.run_git(
        repo, "rev-parse", "--show-toplevel", timeout_s=timeout_s, abort_event=abort_event
    )
    if result.returncode != 0:
        raise AfError(f"not a git repository: {repo}")
    toplevel = Path(result.stdout.strip()).resolve()
    if toplevel != resolved:
        raise AfError(f"not the root of its git repository: {repo} (repository root is {toplevel})")


def snapshot_commit(repo: Path, timeout_s: float | None = None) -> str:
    """Create the snapshot commit; see `snapshot_commit_with_base`."""
    return snapshot_commit_with_base(repo, timeout_s)[0]


def snapshot_commit_with_base(
    repo: Path,
    timeout_s: float | None = None,
    *,
    abort_event: threading.Event | None = None,
) -> tuple[str, str | None, bool]:
    """Create a commit object capturing tracked, staged, and untracked state.

    The working tree is never modified: a temporary index -- a fresh file in
    its own throwaway directory, never anywhere under the repo's own .git --
    is used for the read-tree/add/write-tree sequence, so the operator's
    dirty tree survives the run exactly as it was. Keeping the temp index
    outside .git entirely also means this never has to care whether .git is
    a directory, a file (worktree/submodule), or missing, and can never
    leave a stray lock file inside someone's repository. `git add -A` honors
    .gitignore, so ignored files (.env and similar) are deliberately absent
    from the snapshot -- friends never see them.

    The whole sequence of git calls shares one deadline, `timeout_s`
    (gitproc's SETUP_GIT_TIMEOUT_S when None), and stops early on
    `abort_event`.

    Returns `(snapshot_commit, base_commit, base_dirty)`: `base_commit` is the
    HEAD the snapshot was built on (None when HEAD is unborn) and `base_dirty`
    is True when the snapshot's tree differs from HEAD's tree (always True when
    HEAD is unborn), so a later reader can tell whether line numbers in the
    snapshot still match the branch commit.

    Works even when `repo` has no commits yet (an unborn HEAD): the snapshot
    becomes a parentless root commit built from whatever untracked,
    non-ignored files are present.
    """
    repo = Path(repo)
    deadline = gitproc.SetupDeadline(timeout_s)

    def git(*args: str, env: dict[str, str] | None = None) -> str:
        return _git(repo, *args, env=env, timeout_s=deadline.left(), abort_event=abort_event)

    _require_repo_root(repo, deadline.left(), abort_event)
    with tempfile.TemporaryDirectory(prefix="af-snapshot-index-") as tmpdir:
        index = Path(tmpdir) / "index"
        # The snapshot is a throwaway commit object that never enters the
        # operator's history and is never pushed, so it must neither require
        # nor borrow their git identity. Without an explicit identity here,
        # `git commit-tree` fails outright with "Author identity unknown"
        # anywhere none is configured -- a fresh container, a CI runner, or a
        # machine where the operator sets identity per-repository rather than
        # globally. That made repo-scope isolation unusable in exactly the
        # environments most likely to run this unattended.
        env = dict(
            os.environ,
            GIT_INDEX_FILE=str(index),
            GIT_AUTHOR_NAME=SNAPSHOT_IDENTITY_NAME,
            GIT_AUTHOR_EMAIL=SNAPSHOT_IDENTITY_EMAIL,
            GIT_COMMITTER_NAME=SNAPSHOT_IDENTITY_NAME,
            GIT_COMMITTER_EMAIL=SNAPSHOT_IDENTITY_EMAIL,
        )
        # Every index-touching step, not only `add`: write-tree re-hashes
        # racily-clean entries through the clean filter too (observed).
        no_filters = filter_overrides(repo, deadline.left(), abort_event)
        head = _resolve_head(repo, deadline.left(), abort_event)
        if head is not None:
            git(*no_filters, "read-tree", head, env=env)
        # honors .gitignore
        git(*no_filters, *NO_CRLF_CONVERSION, "add", "-A", env=env)
        tree = git(*no_filters, "write-tree", env=env)
        parent = ["-p", head] if head is not None else []
        base_dirty = True
        if head is not None:
            head_tree = git("rev-parse", f"{head}^{{tree}}")
            base_dirty = tree != head_tree
        commit = git(*no_filters, "commit-tree", tree, *parent, "-m", "af-snapshot", env=env)
        return commit, head, base_dirty


def add_worktree(
    repo: Path,
    sha: str,
    dest: Path,
    *,
    timeout_s: float | None = None,
    abort_event: threading.Event | None = None,
) -> Path:
    dest = Path(dest)
    secure_mkdir(dest, exist_ok=True, root=dest.parent)
    # Its two git calls share `timeout_s` (gitproc's default when None).
    deadline = gitproc.SetupDeadline(
        gitproc.DEFAULT_GIT_TIMEOUT_S if timeout_s is None else timeout_s
    )
    _git(
        Path(repo),
        *filter_overrides(Path(repo), deadline.left(), abort_event),
        *NO_CRLF_CONVERSION,
        "worktree",
        "add",
        "--detach",
        str(dest),
        sha,
        timeout_s=deadline.left(),
        abort_event=abort_event,
    )
    return dest


def remove_worktree(repo: Path, dest: Path, *, timeout_s: float | None = None) -> None:
    """Unregister and delete one worktree; raise AfError if git refuses.

    Deliberately not abortable: it runs during teardown, usually *because*
    the run was aborted, and abandoning it would leave the registration
    behind. The deadline still bounds it. A failure used to be discarded,
    so a worktree git would not remove stayed registered with nobody told.
    """
    _git(Path(repo), "worktree", "remove", "--force", str(dest), timeout_s=timeout_s)


def registered_worktrees(repo: Path, *, timeout_s: float | None = None) -> list[Path]:
    """Every linked worktree `repo` has registered (its main one excluded)."""
    listing = _git(Path(repo), "worktree", "list", "--porcelain", timeout_s=timeout_s)
    paths = [
        Path(line[len("worktree ") :])
        for line in listing.splitlines()
        if line.startswith("worktree ")
    ]
    return paths[1:]


def doc_scope_dir(dest: Path, artifact: Path) -> Path:
    """A bare directory holding only the artifact -- no repository at all.

    This is what makes doc scope containment rather than a prompt request: a
    write-capable friend can write whatever it likes, into a disposable
    directory with no path back to the source tree.
    """
    dest = Path(dest)
    secure_mkdir(dest, parents=True, exist_ok=True, root=dest.parent)
    target = dest / Path(artifact).name
    if target.exists():
        raise AfError(f"doc scope destination already occupied: {target}")
    secure_copy(artifact, target, root=dest.parent)
    return dest
