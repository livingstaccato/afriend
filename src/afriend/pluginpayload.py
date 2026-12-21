"""The skill payload the installed CLI carries, and its managed copy on disk.

The wheel ships the four entrypoint skills, the shared review material and
the host manifests as package data. `payload_files()` rebuilds from them,
byte for byte, the tree host loaders read in a checkout's `plugins/`
directory (`scripts/check_plugin_sync.py` holds the checkout to the same
projection), plus a Codex marketplace file naming `./afriend`.

`materialize()` writes that tree to `$XDG_DATA_HOME/afriend/plugins/`
(default `~/.local/share/afriend/plugins/`): each distinct payload goes to
its own `versions/<version>-<digest>/`, written under a temporary name and
renamed into place, and `current` is then switched to it. Hosts are pointed
at `current`, so a host keeps reading a complete old copy until the new one
is whole. Old versions are never deleted here: a host whose own update
failed may still be loading one.
"""

from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import shutil
import tempfile

from . import __version__
from .filelock import lock_exclusive, unlock
from .paths import assets_root

PLUGIN_NAME = "afriend"
MARKETPLACE_NAME = "afriend"
SKILL_NAMES = ("review", "status", "configure", "resolve")

# Packaged manifest -> where host loaders expect it, relative to the plugins root.
MANIFESTS: dict[str, str] = {
    "claude-marketplace.json": ".claude-plugin/marketplace.json",
    "claude-plugin.json": "afriend/.claude-plugin/plugin.json",
    "codex-plugin.json": "afriend/.codex-plugin/plugin.json",
    "kimi-plugin.json": "afriend/.kimi-plugin/plugin.json",
}
# Shared review material lands under the skill that dispatches reviews.
_SKILL_PROJECTION = (
    ("entrypoints", ""),
    ("adapters", "review/adapters"),
    ("harnesses", "review/harnesses"),
    ("lenses", "review/lenses"),
)
CODEX_MARKETPLACE = ".agents/plugins/marketplace.json"


def _codex_marketplace() -> bytes:
    document = {
        "name": MARKETPLACE_NAME,
        "interface": {"displayName": PLUGIN_NAME},
        "plugins": [
            {
                "name": PLUGIN_NAME,
                "source": {"source": "local", "path": f"./{PLUGIN_NAME}"},
                "policy": {"installation": "AVAILABLE", "authentication": "ON_INSTALL"},
                "category": "Developer Tools",
            }
        ],
    }
    return (json.dumps(document, indent=2) + "\n").encode()


def _project(source: Path, prefix: str) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for path in sorted(source.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"packaged payload contains a symlink: {path}")
        if not path.is_file() or path.name == "__init__.py" or "__pycache__" in path.parts:
            continue
        relative = path.relative_to(source).as_posix()
        files[f"{prefix}/{relative}" if prefix else relative] = path.read_bytes()
    return files


def payload_files() -> dict[str, bytes]:
    """The plugins tree, relative POSIX path -> bytes, from package data only."""
    assets = assets_root()
    files: dict[str, bytes] = {}
    for directory, prefix in _SKILL_PROJECTION:
        skills_prefix = f"{PLUGIN_NAME}/skills/{prefix}".rstrip("/")
        files |= _project(assets / directory, skills_prefix)
    for name, destination in MANIFESTS.items():
        files[destination] = (assets / "manifests" / name).read_bytes()
    files[CODEX_MARKETPLACE] = _codex_marketplace()
    return files


def data_root(environ: Mapping[str, str]) -> Path:
    """`$XDG_DATA_HOME/afriend/plugins`, defaulting to `~/.local/share/...`."""
    raw = environ.get("XDG_DATA_HOME")
    base = Path(raw).expanduser() if raw else Path.home() / ".local" / "share"
    return base.absolute() / "afriend" / "plugins"


def digest(files: Mapping[str, bytes]) -> str:
    hasher = hashlib.sha256()
    for name in sorted(files):
        hasher.update(name.encode() + b"\0")
        hasher.update(hashlib.sha256(files[name]).digest())
    return hasher.hexdigest()


@dataclass(frozen=True)
class Payload:
    """Where the CLI's payload lives, or would live, on disk."""

    root: Path
    version: str
    digest: str

    @property
    def version_dir(self) -> Path:
        return self.root / "versions" / f"{self.version}-{self.digest[:12]}"

    @property
    def current(self) -> Path:
        return self.root / "current"

    @property
    def plugin_dir(self) -> Path:
        """The plugin directory hosts load, through `current`."""
        return self.current / PLUGIN_NAME

    def skill_dir(self, name: str) -> Path:
        return self.plugin_dir / "skills" / name


def describe(environ: Mapping[str, str]) -> Payload:
    """The payload this CLI carries and where it goes; writes nothing."""
    return Payload(data_root(environ), __version__, digest(payload_files()))


def _write_tree(target: Path, files: Mapping[str, bytes]) -> None:
    for name, content in files.items():
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)


def _tree_matches(root: Path, files: Mapping[str, bytes]) -> bool:
    if not root.is_dir():
        return False
    found = {
        path.relative_to(root).as_posix(): path
        for path in root.rglob("*")
        if path.is_file() or path.is_symlink()
    }
    if found.keys() != files.keys():
        return False
    return all(
        not found[name].is_symlink() and found[name].read_bytes() == files[name] for name in files
    )


def _write_version(payload: Payload, files: Mapping[str, bytes]) -> bool:
    """Write `versions/<...>` under a temporary name, then rename it in."""
    final = payload.version_dir
    if _tree_matches(final, files):
        return False
    final.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".tmp-", dir=final.parent))
    try:
        _write_tree(staging, files)
        if final.exists():
            # A torn earlier write that never got renamed cannot be here (the
            # rename is the last step), so a mismatch means tampering: set it
            # aside rather than load from it.
            final.rename(final.with_name(f".bad-{final.name}-{staging.name[5:]}"))
        staging.rename(final)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return True


def _point_current(payload: Payload, files: Mapping[str, bytes]) -> bool:
    """Switch `current` to the version directory: an atomic symlink replace,
    or, where symlinks are unavailable, a swap of two real directories."""
    current = payload.current
    relative = Path("versions") / payload.version_dir.name
    if current.is_symlink() and current.readlink() == relative:
        return False
    if not current.is_symlink() and _tree_matches(current, files):
        return False
    link = payload.root / f".tmp-current-{payload.digest[:12]}"
    if link.is_symlink() or link.exists():
        _remove(link)
    try:
        link.symlink_to(relative, target_is_directory=True)
    except OSError:
        _swap_directory(payload, files)
        return True
    old = payload.root / f".tmp-old-current-{payload.digest[:12]}"
    if current.exists() and not current.is_symlink():
        current.rename(old)
        link.replace(current)
        shutil.rmtree(old, ignore_errors=True)
        return True
    try:
        link.replace(current)
    except OSError:
        # Windows will not replace a directory symlink in one step; move the
        # old link aside first. A reader in between finds no `current` for a
        # moment, which beats leaving it on the old version.
        if not current.is_symlink():
            _remove(link)
            raise
        if old.is_symlink() or old.exists():
            _remove(old)
        current.rename(old)
        try:
            link.rename(current)
        except OSError:
            old.rename(current)
            _remove(link)
            raise
        old.unlink()
    return True


def _swap_directory(payload: Payload, files: Mapping[str, bytes]) -> None:
    staging = Path(tempfile.mkdtemp(prefix=".tmp-current-", dir=payload.root))
    old = payload.root / f".tmp-old-{staging.name}"
    try:
        _write_tree(staging, files)
        if payload.current.is_symlink() or payload.current.exists():
            payload.current.rename(old)
        staging.rename(payload.current)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        if old.is_symlink():
            old.unlink()
        else:
            shutil.rmtree(old, ignore_errors=True)


def _remove(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)


def is_materialized(payload: Payload) -> bool:
    """True when the version directory is whole and `current` shows it."""
    files = payload_files()
    return _tree_matches(payload.version_dir, files) and _tree_matches(payload.current, files)


def materialize(payload: Payload) -> bool:
    """Write the payload and switch `current` to it; False when both were
    already in place. Serialized by a lock file in the data root."""
    files = payload_files()
    payload.root.mkdir(parents=True, exist_ok=True)
    with (payload.root / ".lock").open("a+b") as handle:
        lock_exclusive(handle.fileno())
        try:
            wrote = _write_version(payload, files)
            switched = _point_current(payload, files)
        finally:
            unlock(handle.fileno())
    return wrote or switched
