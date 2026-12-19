"""Shared user-level configuration directory and atomic locked JSON storage."""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager, suppress
import json
import os
from pathlib import Path
import tempfile

from . import filelock
from .errors import UsageError


def user_config_dir(env: Mapping[str, str] | None = None) -> Path:
    """Return the trusted user-level afriend config directory."""
    source = os.environ if env is None else env
    configured = source.get("XDG_CONFIG_HOME")
    fallback = Path.home() / ".config"
    candidate = Path(configured).expanduser() if configured else fallback
    root = candidate if candidate.is_absolute() else fallback
    return root / "afriend"


def fsync_directory(directory: Path) -> None:
    descriptor: int | None = None
    try:
        descriptor = os.open(directory, os.O_RDONLY)
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        if descriptor is not None:
            with suppress(OSError):
                os.close(descriptor)


def atomic_write_json(path: Path, payload: object, *, label: str) -> None:
    """Durably replace ``path`` with formatted JSON."""
    temporary: Path | None = None
    descriptor: int | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
        )
        temporary = Path(temporary_name)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            descriptor = None
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        temporary.replace(path)
        temporary = None
        fsync_directory(path.parent)
    except OSError as exc:
        raise UsageError(f"{path}: cannot write {label}: {exc}") from exc
    finally:
        if descriptor is not None:
            with suppress(OSError):
                os.close(descriptor)
        if temporary is not None:
            with suppress(OSError):
                temporary.unlink(missing_ok=True)


@contextmanager
def config_lock(path: Path, *, label: str) -> Iterator[None]:
    """Serialize read-modify-write updates to a user-level config file."""
    lock_path = path.with_suffix(".lock")
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        handle = lock_path.open("a+b")
        try:
            filelock.lock_exclusive(handle.fileno())
        except OSError:
            handle.close()
            raise
    except OSError as exc:
        raise UsageError(f"{lock_path}: cannot lock {label}: {exc}") from exc
    try:
        yield
    finally:
        try:
            filelock.unlock(handle.fileno())
        finally:
            handle.close()
