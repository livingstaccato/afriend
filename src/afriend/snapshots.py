"""Immutable artifact/repository identity for fresh runs and resumes."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, MutableMapping, Sequence
import dataclasses
from dataclasses import dataclass
import errno
import hashlib
import os
from pathlib import Path
import threading
import sys

from . import gitproc, isolation
from .errors import AfError, UsageError
from .jsonio import MAX_JSON_FILE_BYTES
from .secureio import secure_open_directory, secure_open_read, secure_validate_directory
from .snapshotvalidation import (
    COMMIT_RE,
    HASH_RE,
    _optional_bool,
    _optional_string,
    _required_string,
    _string_mapping,
    _validate_commit,
    _validate_source_path,
)

EXPLICIT_REPOSITORY_SCOPE_AUDIT = (
    "repository scope selected explicitly; frozen artifact independently "
    "bound (not Git-blob-bound)."
)
_SNAPSHOT_FIELDS = frozenset(
    {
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
    }
)


def _unavailable(detail: str) -> UsageError:
    return UsageError(f"cannot resume: saved snapshot is unavailable: {detail}")


def _git(repo: Path, *args: str) -> str:
    try:
        result = gitproc.run_git(repo, *args)
    except (OSError, AfError) as exc:
        raise _unavailable(str(exc)) from exc
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or "git lookup failed"
        raise _unavailable(detail)
    return result.stdout.strip()


def _stream_sha256(path: Path, *, max_bytes: int = MAX_JSON_FILE_BYTES) -> str:
    """Hash a regular file safely via secureio with a bounded streaming read."""
    descriptor = secure_open_read(path, root=path.parent)
    try:
        digest = hashlib.sha256()
        total = 0
        while True:
            chunk = os.read(descriptor, 64 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > max_bytes:
                raise OSError(
                    errno.EFBIG,
                    f"artifact exceeds the {max_bytes}-byte limit",
                    str(path),
                )
            digest.update(chunk)
        return "sha256:" + digest.hexdigest()
    finally:
        os.close(descriptor)


def resume_frozen_artifact(run_dir: Path) -> Path:
    artifact_dir = run_dir / "artifact"
    try:
        if sys.platform == "win32":
            secure_validate_directory(artifact_dir, root=run_dir)
            names = [entry.name for entry in artifact_dir.iterdir()]
        else:
            descriptor = secure_open_directory(artifact_dir, root=run_dir)
            try:
                names = os.listdir(descriptor)  # noqa: PTH208
            finally:
                os.close(descriptor)
    except OSError as exc:
        raise _unavailable(
            f"frozen artifact directory is unavailable: {artifact_dir}: {exc}"
        ) from exc
    if len(names) != 1:
        raise _unavailable(
            f"frozen artifact directory must contain exactly one entry; found {len(names)}"
        )
    frozen = artifact_dir / names[0]
    try:
        file_fd = secure_open_read(frozen, root=run_dir)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.EISDIR, errno.ENOTDIR, errno.ENXIO):
            raise _unavailable(
                f"frozen artifact must be one non-symlink regular file: {frozen}"
            ) from exc
        raise _unavailable(f"frozen artifact is unavailable: {frozen}: {exc}") from exc
    else:
        os.close(file_fd)
    return frozen


def verify_commit(repo: Path, commit: str) -> None:
    _validate_commit(commit)
    _git(repo, "cat-file", "-e", f"{commit}^{{commit}}")


def git_tree(repo: Path, commit: str) -> str:
    _validate_commit(commit)
    tree = _git(repo, "rev-parse", f"{commit}^{{tree}}")
    if COMMIT_RE.fullmatch(tree) is None:
        raise _unavailable("git returned an invalid tree object name")
    return tree


def _repository_artifact(repo: Path, artifact: Path) -> tuple[Path | None, Path]:
    try:
        resolved_repo = repo.resolve(strict=True)
        resolved_artifact = artifact.resolve(strict=True)
    except OSError as exc:
        raise UsageError(
            f"cannot create snapshot: repository artifact is unavailable: {exc}"
        ) from exc
    try:
        relative = resolved_artifact.relative_to(resolved_repo)
    except ValueError:
        return None, resolved_artifact
    if relative.is_absolute() or not relative.parts or ".." in relative.parts:
        raise UsageError("cannot create snapshot: repository artifact path is unsafe")
    return relative, resolved_artifact


def _verify_source_target(artifact: Path, expected: Path) -> None:
    try:
        current = artifact.resolve(strict=True)
    except OSError as exc:
        raise UsageError(
            f"cannot create snapshot: repository artifact became unavailable: {exc}"
        ) from exc
    if current != expected:
        raise UsageError(
            "cannot create snapshot: repository artifact target changed while "
            "the snapshot was captured"
        )


def _commit_blob(repo: Path, commit: str, relative: Path) -> bytes:
    try:
        result = gitproc.run_git_bytes(repo, "cat-file", "blob", f"{commit}:{relative.as_posix()}")
    except (OSError, AfError) as exc:
        raise UsageError(
            f"cannot create snapshot: cannot read captured artifact blob: {exc}"
        ) from exc
    if result.returncode != 0:
        detail = result.stderr.decode(errors="replace").strip() or "blob is missing"
        raise UsageError(
            f"cannot create snapshot: captured commit artifact is unavailable: {detail}"
        )
    return result.stdout


def _resume_commit_blob(repo: Path, commit: str, source_path: str) -> bytes:
    try:
        result = gitproc.run_git_bytes(repo, "cat-file", "blob", f"{commit}:{source_path}")
    except (OSError, AfError) as exc:
        raise _unavailable(f"cannot read saved commit artifact: {exc}") from exc
    if result.returncode != 0:
        detail = result.stderr.decode(errors="replace").strip() or "blob is missing"
        raise _unavailable(f"saved commit artifact is unavailable: {detail}")
    return result.stdout


@dataclass(frozen=True)
class SnapshotIdentity:
    repo_root: Path | None
    commit: str | None
    tree: str | None
    artifact_path: str
    artifact_hash: str
    predecessor: str | None = None
    source_path: str | None = None
    artifact_bound_to_snapshot: bool = False
    # The branch commit the snapshot commit was built on, and whether the
    # snapshot's tree differs from it. None on runs recorded before these
    # fields existed (and base_commit is None for an unborn HEAD).
    base_commit: str | None = None
    base_dirty: bool | None = None

    @classmethod
    def create(
        cls,
        repo_root: Path | None,
        artifact: Path,
        digest: str,
        *,
        predecessor: str | None = None,
        source_artifact: Path | None = None,
        abort_event: threading.Event | None = None,
    ) -> SnapshotIdentity:
        if repo_root is not None and not isinstance(repo_root, Path):
            raise UsageError("snapshot repo_root must be a Path or null")
        if not isinstance(artifact, Path):
            raise UsageError("snapshot artifact must be a Path")
        if not isinstance(digest, str):
            raise UsageError("snapshot artifact hash must be a string")
        if HASH_RE.fullmatch(digest) is None:
            raise UsageError("snapshot artifact hash must be sha256:<64 lowercase hex digits>")
        if predecessor is not None and (
            not isinstance(predecessor, str)
            or (COMMIT_RE.fullmatch(predecessor) is None and HASH_RE.fullmatch(predecessor) is None)
        ):
            raise UsageError("snapshot predecessor must be a commit or artifact hash")
        if source_artifact is not None and not isinstance(source_artifact, Path):
            raise UsageError("snapshot source_artifact must be a Path or null")
        binding = (
            _repository_artifact(repo_root, source_artifact)
            if repo_root is not None and source_artifact is not None
            else None
        )
        relative = binding[0] if binding is not None else None
        source_target = binding[1] if binding is not None else None
        try:
            actual_digest = _stream_sha256(artifact)
        except OSError as exc:
            raise UsageError(
                f"cannot create snapshot: artifact is unreadable: {artifact}: {exc}"
            ) from exc
        if actual_digest != digest:
            raise UsageError("snapshot artifact hash does not match the artifact's exact bytes")
        if repo_root is not None and source_artifact is not None and relative is None:
            return cls(None, None, None, str(artifact), digest, predecessor)
        captured_repo = repo_root
        commit: str | None = None
        base_commit: str | None = None
        base_dirty: bool | None = None
        if captured_repo is not None:
            commit, base_commit, base_dirty = isolation.snapshot_commit_with_base(
                captured_repo, abort_event=abort_event
            )
        if commit is not None:
            _validate_commit(commit)
            if relative is not None:
                if captured_repo is None or source_artifact is None or source_target is None:
                    raise UsageError(
                        "cannot create snapshot: repository artifact binding is incomplete"
                    )
                _verify_source_target(source_artifact, source_target)
                blob_digest = (
                    "sha256:"
                    + hashlib.sha256(_commit_blob(captured_repo, commit, relative)).hexdigest()
                )
                if blob_digest != digest:
                    raise UsageError(
                        "cannot create snapshot: captured commit artifact does not match "
                        "the frozen artifact bytes"
                    )
        tree = (
            git_tree(captured_repo, commit)
            if captured_repo is not None and commit is not None
            else None
        )
        return cls(
            captured_repo,
            commit,
            tree,
            str(artifact),
            digest,
            predecessor,
            relative.as_posix() if relative is not None else None,
            relative is not None,
            base_commit,
            base_dirty,
        )

    @classmethod
    def _from_dict(cls, raw: object) -> SnapshotIdentity:
        raw = _string_mapping(raw, "snapshot")
        # The allowlist below was defined and then never referenced, so an
        # unknown key was accepted here and silently destroyed by the next
        # `record_snapshot` rewrite. Every sibling reader in this codebase
        # rejects instead (ContextManifest.from_dict, ledger.record_from_dict),
        # and accepting-then-erasing is the worst of the three options.
        unexpected = set(raw) - _SNAPSHOT_FIELDS
        if unexpected:
            raise UsageError(
                f"cannot resume: saved snapshot has unexpected fields: {sorted(unexpected)}"
            )
        repo_text = _optional_string(raw, "repo_root")
        commit = _optional_string(raw, "commit")
        tree = _optional_string(raw, "tree")
        artifact_path = _required_string(raw, "artifact_path")
        artifact_hash = _required_string(raw, "artifact_hash")
        predecessor = _optional_string(raw, "predecessor")
        source_path = _optional_string(raw, "source_path") if "source_path" in raw else None
        base_commit = _optional_string(raw, "base_commit") if "base_commit" in raw else None
        base_dirty = None if raw.get("base_dirty") is None else _optional_bool(raw, "base_dirty")
        stored_binding = _optional_bool(raw, "artifact_bound_to_snapshot")
        artifact_bound = source_path is not None if stored_binding is None else stored_binding
        if (repo_text is None) != (commit is None):
            raise UsageError(
                "cannot resume: saved snapshot repo_root and commit must be present together"
            )
        if repo_text is None and tree is not None:
            raise UsageError("cannot resume: saved snapshot tree requires repo_root and commit")
        if commit is not None:
            _validate_commit(commit)
        if tree is not None:
            _validate_commit(tree, "tree")
        if base_commit is not None:
            _validate_commit(base_commit, "base_commit")
        if predecessor is not None and (
            COMMIT_RE.fullmatch(predecessor) is None and HASH_RE.fullmatch(predecessor) is None
        ):
            raise UsageError(
                "cannot resume: saved snapshot predecessor must be a commit or artifact hash"
            )
        if HASH_RE.fullmatch(artifact_hash) is None:
            raise UsageError(
                "cannot resume: saved snapshot artifact_hash must be "
                "sha256:<64 lowercase hex digits>"
            )
        if source_path is not None:
            _validate_source_path(source_path)
        if repo_text is None and source_path is not None:
            raise UsageError("cannot resume: saved snapshot source_path requires a repository")
        if artifact_bound and repo_text is None:
            raise UsageError(
                "cannot resume: saved snapshot artifact_bound_to_snapshot requires a repository"
            )
        if artifact_bound and source_path is None:
            raise UsageError(
                "cannot resume: saved snapshot artifact_bound_to_snapshot requires source_path"
            )
        if not artifact_bound and source_path is not None:
            raise UsageError(
                "cannot resume: saved snapshot source_path requires artifact_bound_to_snapshot"
            )
        return cls(
            Path(repo_text) if repo_text is not None else None,
            commit,
            tree,
            artifact_path,
            artifact_hash,
            predecessor,
            source_path,
            artifact_bound,
            base_commit,
            base_dirty,
        )

    @classmethod
    def from_meta(cls, meta: object) -> SnapshotIdentity:
        """Read the saved identity. The nested snapshot is the only one there is."""
        mapped = _string_mapping(meta, "snapshot metadata")
        if "snapshot" not in mapped:
            raise UsageError("cannot resume: saved snapshot field is required")
        return cls._from_dict(_string_mapping(mapped["snapshot"], "snapshot"))

    def _verify_repo_root(self) -> None:
        assert self.repo_root is not None
        try:
            if not self.repo_root.is_dir():
                raise _unavailable(f"saved snapshot repository is unavailable: {self.repo_root}")
            recorded = self.repo_root.resolve()
        except OSError as exc:
            raise _unavailable(
                f"saved snapshot repository is unavailable: {self.repo_root}: {exc}"
            ) from exc
        try:
            top = Path(_git(self.repo_root, "rev-parse", "--show-toplevel")).resolve()
        except OSError as exc:
            raise _unavailable(
                f"saved snapshot repository is unavailable: {self.repo_root}: {exc}"
            ) from exc
        if top != recorded:
            raise UsageError(
                "cannot resume: saved snapshot repository root does not match "
                f"the available repository: recorded {recorded}, actual {top}"
            )

    def verify(self, frozen: Path) -> SnapshotIdentity:
        try:
            actual_hash = _stream_sha256(frozen)
        except OSError as exc:
            raise _unavailable(
                f"frozen artifact is missing or unreadable: {frozen}: {exc}"
            ) from exc
        if actual_hash != self.artifact_hash:
            raise UsageError("cannot resume: frozen artifact hash does not match saved snapshot")
        if self.repo_root is None:
            return self
        assert self.commit is not None
        # Re-check here so even manually constructed identities cannot pass a
        # ref-like or option-like string to Git.
        _validate_commit(self.commit)
        self._verify_repo_root()
        try:
            verify_commit(self.repo_root, self.commit)
        except UsageError as exc:
            detail = str(exc)
            if "missing" not in detail:
                detail = f"saved snapshot commit is missing; {detail}"
            raise UsageError(detail) from exc
        actual_tree = git_tree(self.repo_root, self.commit)
        if self.tree is not None and actual_tree != self.tree:
            raise UsageError("cannot resume: saved snapshot tree does not match commit")
        if not self.artifact_bound_to_snapshot:
            return dataclasses.replace(self, tree=actual_tree)
        if self.source_path is None:
            raise UsageError(
                "cannot resume: saved repository snapshot has no source artifact binding"
            )
        _validate_source_path(self.source_path)
        commit_hash = (
            "sha256:"
            + hashlib.sha256(
                _resume_commit_blob(self.repo_root, self.commit, self.source_path)
            ).hexdigest()
        )
        if commit_hash != self.artifact_hash:
            raise UsageError(
                "cannot resume: saved commit artifact does not match the frozen artifact identity"
            )
        return dataclasses.replace(self, tree=actual_tree)

    def to_dict(self) -> dict[str, object]:
        return {
            "repo_root": str(self.repo_root) if self.repo_root is not None else None,
            "commit": self.commit,
            "tree": self.tree,
            "artifact_path": self.artifact_path,
            "artifact_hash": self.artifact_hash,
            "predecessor": self.predecessor,
            "source_path": self.source_path,
            "artifact_bound_to_snapshot": self.artifact_bound_to_snapshot,
            "base_commit": self.base_commit,
            "base_dirty": self.base_dirty,
        }


def select_snapshot(
    repo_root: Path | None,
    frozen: Path,
    digest: str,
    resume_meta: Mapping[str, object] | None,
    *,
    source_artifact: Path | None = None,
    abort_event: threading.Event | None = None,
) -> SnapshotIdentity:
    """Create exactly once for a fresh run; verify exactly once for resume."""
    if resume_meta is not None:
        return SnapshotIdentity.from_meta(resume_meta).verify(frozen)
    return SnapshotIdentity.create(
        repo_root, frozen, digest, source_artifact=source_artifact, abort_event=abort_event
    )


# A history entry may also say which global round first reviewed it. That is
# a fact about the loop, not about the snapshot, so it stays out of
# SnapshotIdentity; runs written before it existed simply lack it.
FIRST_ROUND = "first_round"


def _entry_first_round(entry: Mapping[str, object], index: int) -> int | None:
    value = entry.get(FIRST_ROUND)
    if value is None:
        return None
    if type(value) is not int or value < 1:
        raise UsageError(
            f"cannot resume: saved snapshot_history[{index}] {FIRST_ROUND} must be a "
            "positive integer"
        )
    return value


def _identity_fields(entry: Mapping[str, object]) -> dict[str, object]:
    return {key: value for key, value in entry.items() if key != FIRST_ROUND}


def history_first_rounds(
    meta: Mapping[str, object], history: Iterable[SnapshotIdentity]
) -> list[int | None]:
    """The saved first round of each `history` entry, or None where unknown.

    A saved value counts only when its entry is the same identity at the same
    position, so a rewritten history never inherits another revision's round.
    """
    saved = meta.get("snapshot_history")
    rounds: list[int | None] = []
    for index, identity in enumerate(history):
        entry = saved[index] if isinstance(saved, list) and index < len(saved) else None
        if isinstance(entry, Mapping) and _identity_fields(entry) == identity.to_dict():
            rounds.append(_entry_first_round(entry, index))
        else:
            rounds.append(None)
    return rounds


def history_from_meta(
    meta: Mapping[str, object], current: SnapshotIdentity
) -> list[SnapshotIdentity]:
    if "snapshot_history" not in meta:
        history = [current]
        validate_repository_scope(meta, current, history)
        return history
    raw = meta["snapshot_history"]
    if not isinstance(raw, list) or not raw:
        raise UsageError("cannot resume: saved snapshot_history must be a non-empty list")
    history = []
    for index, entry in enumerate(raw):
        if not isinstance(entry, Mapping):
            raise UsageError(f"cannot resume: saved snapshot_history[{index}] must be an object")
        try:
            _entry_first_round(entry, index)
            history.append(SnapshotIdentity._from_dict(_identity_fields(entry)))
        except UsageError as exc:
            raise UsageError(
                f"cannot resume: saved snapshot_history[{index}] is invalid: {exc}"
            ) from exc
    _validate_history_chain(history, current, repository_scope_mode(meta))
    validate_repository_scope(meta, current, history)
    return history


def repository_scope_mode(meta: Mapping[str, object]) -> str | None:
    """Read a declared scope mode; absence identifies a pre-feature run."""
    if "repository_scope_mode" not in meta:
        return None
    mode = meta["repository_scope_mode"]
    if not isinstance(mode, str) or mode not in {"automatic", "explicit"}:
        raise UsageError("cannot resume: saved repository_scope_mode must be automatic or explicit")
    return mode


def validate_repository_scope(
    meta: Mapping[str, object],
    current: SnapshotIdentity,
    history: Iterable[SnapshotIdentity],
) -> None:
    """Keep saved scope authority consistent with every saved identity.

    Current automatic repository snapshots always bind the artifact's Git
    blob. Runs without a declared mode predate this feature and retain their
    existing snapshot validation and replay behavior.
    """
    mode = repository_scope_mode(meta)
    if mode is None:
        return
    for identity in [current, *history]:
        if mode == "explicit":
            if (
                identity.repo_root is None
                or identity.commit is None
                or identity.tree is None
                or identity.artifact_bound_to_snapshot
                or identity.source_path is not None
            ):
                raise UsageError(
                    "cannot resume: explicit repository scope requires an independently "
                    "frozen repository snapshot"
                )
            continue
        if identity.repo_root is None or identity.artifact_bound_to_snapshot:
            continue
        raise UsageError(
            "cannot resume: automatic repository scope requires a Git-blob-bound snapshot"
        )


def _identity_token(identity: SnapshotIdentity, repository_scope_mode: str | None) -> str:
    # An independently frozen artifact can change while its explicitly
    # selected repository code remains at the same commit. Its artifact hash
    # is therefore the revision identity; commit-only would collapse two
    # distinct prompt inputs into one loop-history entry.
    if repository_scope_mode == "explicit" and not identity.artifact_bound_to_snapshot:
        return identity.artifact_hash
    return identity.commit or identity.artifact_hash


def _validate_history_chain(
    history: list[SnapshotIdentity],
    current: SnapshotIdentity,
    repository_scope_mode: str | None,
) -> None:
    seen: set[str] = set()
    for index, identity in enumerate(history):
        token = _identity_token(identity, repository_scope_mode)
        independently_frozen_explicit = (
            repository_scope_mode == "explicit" and not identity.artifact_bound_to_snapshot
        )
        if token in seen and not independently_frozen_explicit:
            raise UsageError(
                f"cannot resume: saved snapshot_history contains duplicate identity {token}"
            )
        seen.add(token)
        expected = (
            None if index == 0 else _identity_token(history[index - 1], repository_scope_mode)
        )
        if identity.predecessor != expected:
            raise UsageError(
                f"cannot resume: saved snapshot_history[{index}] predecessor does not "
                "link to the prior identity"
            )
    if history[-1] != current:
        raise UsageError(
            "cannot resume: saved snapshot_history must make the current snapshot final"
        )


def record_snapshot(
    meta: MutableMapping[str, object],
    current: SnapshotIdentity,
    history: Iterable[SnapshotIdentity],
    first_rounds: Sequence[int | None] | None = None,
) -> None:
    """Write the snapshot and its history. The nested shape is the only one.

    `first_rounds` gives each history entry's first reviewing round; without
    it, the rounds already saved in `meta` for the same entries are kept.
    """
    ordered = list(history)
    if not ordered:
        raise UsageError("cannot resume: saved snapshot_history must be a non-empty list")
    _validate_history_chain(ordered, current, repository_scope_mode(meta))
    validate_repository_scope(meta, current, ordered)
    rounds = list(first_rounds) if first_rounds is not None else None
    if rounds is None:
        rounds = history_first_rounds(meta, ordered)
    if len(rounds) != len(ordered):
        raise ValueError("first_rounds must name one round per snapshot_history entry")
    entries: list[dict[str, object]] = []
    for identity, first_round in zip(ordered, rounds, strict=True):
        entry = identity.to_dict()
        if first_round is not None:
            entry[FIRST_ROUND] = first_round
        entries.append(entry)
    meta["snapshot"] = current.to_dict()
    meta["snapshot_history"] = entries
