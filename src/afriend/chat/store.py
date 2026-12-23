"""Private per-user SQLite state. SQLite reopens by name inside the checked directory."""

from collections.abc import Iterator
from contextlib import closing, contextmanager, suppress
import os
from pathlib import Path
import sqlite3
import threading

from ..secureio import secure_create_bytes, secure_init_root, secure_open_read
from .common import ChatError
from .schema import migrate

# A separate close() of the database descriptor can drop POSIX process locks.
# Serialize file validation with database use in this process.
_LOCK = threading.Lock()


def _private(info: os.stat_result) -> None:
    if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise ChatError("unsafe_store", "Chat state must be private and owned by the current user.")


def _prepare(home: Path) -> Path:
    root = secure_init_root(home / "afriend" / "chat")
    _private(root.lstat())
    path = root / "chat.sqlite3"
    if not path.exists():
        with suppress(FileExistsError):
            secure_create_bytes(path, b"", root=root)
    for suffix in ("", "-journal", "-wal", "-shm"):
        candidate = root / (path.name + suffix)
        try:
            fd = secure_open_read(candidate, root=root)
        except FileNotFoundError:
            if suffix:
                continue
            raise
        try:
            info = os.fstat(fd)
            _private(info)
            if info.st_nlink > 1:
                raise ChatError("unsafe_store", "Chat state must not be hard-linked.")
        finally:
            os.close(fd)
    return path


@contextmanager
def transaction(home: Path) -> Iterator[sqlite3.Connection]:
    try:
        with _LOCK:
            path = _prepare(home)
            with closing(sqlite3.connect(path, timeout=3.0, isolation_level=None)) as db:
                db.row_factory = sqlite3.Row
                db.execute("PRAGMA trusted_schema=OFF")
                db.execute("PRAGMA foreign_keys=ON")
                db.execute("BEGIN IMMEDIATE")
                migrate(db)
                yield db
                db.commit()
    except sqlite3.Error as exc:
        if getattr(exc, "sqlite_errorcode", 0) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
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
