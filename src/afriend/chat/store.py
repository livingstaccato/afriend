"""Private per-user SQLite state. SQLite reopens by name inside the checked directory."""

from collections.abc import Iterator
from contextlib import closing, contextmanager, suppress
import os
from pathlib import Path
import sqlite3
import stat
import threading

from ..secureio import (
    secure_create_bytes,
    secure_init_root,
    secure_open_read,
    secure_validate_directory,
)
from .common import ChatError
from .schema import ensure, stand_in

# A separate close() of the database descriptor can drop POSIX process locks.
# Serialize file validation with database use in this process.
_LOCK = threading.Lock()
_WINDOWS = os.name == "nt"


def _private(info: os.stat_result) -> None:
    if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise ChatError("unsafe_store", "Chat state must be private and owned by the current user.")


def _file_info(root: Path, path: Path, suffix: str) -> os.stat_result:
    candidate = root / (path.name + suffix)
    if _WINDOWS and suffix:
        # A CRT read handle on the rollback journal denies delete sharing.
        # SQLite removes that file on commit. Inspect the directory entry
        # under the validated root without opening a competing read handle.
        try:
            info = candidate.lstat()
        except OSError as exc:
            # Sharing violation, lock violation or delete pending.
            if getattr(exc, "winerror", None) in (32, 33, 303):
                raise ChatError(
                    "busy", "Chat journal in use. Retry shortly.", retryable=True
                ) from exc
            raise
        if not stat.S_ISREG(info.st_mode) or getattr(info, "st_reparse_tag", 0) != 0:
            raise ChatError("unsafe_store", "Chat side files must be regular files without links.")
        return info
    fd = secure_open_read(candidate, root=root)
    try:
        return os.fstat(fd)
    finally:
        os.close(fd)


def _prepare(home: Path, *, create: bool) -> Path:
    root = home / "afriend" / "chat"
    if create:
        secure_init_root(root)
    else:
        secure_validate_directory(root, root=Path(root.anchor))
    _private(root.lstat())
    path = root / "chat.sqlite3"
    if create and not path.exists():
        with suppress(FileExistsError):
            secure_create_bytes(path, b"", root=root)
    for suffix in ("", "-journal", "-wal", "-shm"):
        try:
            info = _file_info(root, path, suffix)
        except FileNotFoundError:
            if suffix:
                continue
            raise
        _private(info)
        if info.st_nlink > 1:
            raise ChatError("unsafe_store", "Chat state must not be hard-linked.")
    return path


@contextmanager
def _access(*, nonblocking: bool = False) -> Iterator[None]:
    if not _LOCK.acquire(blocking=not nonblocking):
        raise ChatError("busy", "The chat store is busy. Retry shortly.", retryable=True)
    try:
        yield
    except sqlite3.Error as exc:
        code = getattr(exc, "sqlite_errorcode", 0)
        if code == sqlite3.SQLITE_READONLY_ROLLBACK:
            raise ChatError(
                "recovery_required",
                "Waiting for SQLite recovery. Run afriend chat checkin --session ID as a participant.",
                retryable=True,
            ) from exc
        if code & 255 in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise ChatError(
                "busy", "The chat store is busy. Retry shortly.", retryable=True
            ) from exc
        raise ChatError(
            "storage", "Cannot use the local chat database. Check its version and integrity."
        ) from exc
    except OSError as exc:
        raise ChatError(
            "storage",
            "Cannot access private chat state. Check permissions and the state directory.",
        ) from exc
    finally:
        _LOCK.release()


@contextmanager
def transaction(home: Path, *, nonblocking: bool = False) -> Iterator[sqlite3.Connection]:
    with _access(nonblocking=nonblocking):
        path = _prepare(home, create=True)
        timeout = 0.0 if nonblocking else 3.0
        with closing(sqlite3.connect(path, timeout=timeout, isolation_level=None)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
            ensure(db)
            yield db
            db.commit()


@contextmanager
def snapshot(home: Path) -> Iterator[sqlite3.Connection | None]:
    """Watchers can start before the first join. Never initialize or migrate state."""
    with _access(nonblocking=True):
        try:
            path = _prepare(home, create=False)
        except FileNotFoundError:
            yield None
            return
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0.3)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA trusted_schema=OFF")
            stand_in(db)
            db.execute("PRAGMA query_only=ON")
            db.execute("BEGIN")
            yield db
