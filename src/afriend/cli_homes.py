"""Per-run private CLI homes for confined friends that require writable state.

Codex writes session state, logs, and sqlite databases under CODEX_HOME on
every run. Mounting the operator's `~/.codex` read-write inside a confined
sandbox allows an untrusted repository or prompt-injected friend to modify
files that affect future unconfined launches. Seeding a per-run copy inside
the friend's private isolation root keeps credentials readable for the turn
without granting host-persistent write access, and removing the private root
in `finally` ensures copied credentials never outlive the dispatch.
"""

from collections.abc import Mapping
from pathlib import Path
import shutil
from urllib.parse import urlsplit
from urllib.request import url2pathname

from . import kimihome

CODEX_SEED_FILES = ("auth.json", "config.toml", "credentials.json")
OMP_SEED_FILES = ("agent.db", "agent.db-wal", "agent.db-shm", "config.yml", "models.yml")


def codex_source_home(environ: Mapping[str, str]) -> Path:
    """Return the operator's CODEX_HOME, anchored to the launch directory."""
    configured = environ.get("CODEX_HOME")
    home = Path(configured).expanduser() if configured else Path.home() / ".codex"
    return home.absolute()


def seed_codex_home(private_root: Path, source: Path) -> Path:
    """Seed `<private_root>/codex` with narrow copies from `source`."""
    home = private_root / "codex"
    resolved_source = source.resolve()
    resolved_home = home.resolve()
    if resolved_source == resolved_home or resolved_home in resolved_source.parents:
        raise ValueError(f"codex source home {source} overlaps the friend's private home")
    if home.exists() or home.is_symlink():
        remove(home)
    private_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    home.mkdir(mode=0o700)
    try:
        for name in CODEX_SEED_FILES:
            origin = source / name
            if origin.is_file():
                shutil.copyfile(origin, home / name)
                (home / name).chmod(0o600)
    except BaseException:
        remove(home)
        raise
    return home


def omp_source_home(environ: Mapping[str, str]) -> Path:
    """Return the operator's omp agent dir (`PI_CODING_AGENT_DIR` or `~/.omp/agent`)."""
    raw = environ.get("PI_CODING_AGENT_DIR")
    if not raw:
        return (Path.home() / ".omp" / "agent").absolute()
    if raw == "~":
        return Path.home().absolute()
    if raw.startswith("~/"):
        return (Path.home() / raw[2:].lstrip("/")).absolute()
    if raw.startswith("file://"):
        return Path(url2pathname(urlsplit(raw).path)).absolute()
    path = Path(raw)
    if not path.is_absolute():
        return (Path.cwd() / path).resolve()
    return path.absolute()


def seed_omp_home(private_root: Path, source: Path) -> Path:
    """Seed `<private_root>/omp-agent` with narrow copies from `source`."""
    home = private_root / "omp-agent"
    resolved_source = source.resolve()
    resolved_home = home.resolve()
    if resolved_source == resolved_home or resolved_home in resolved_source.parents:
        raise ValueError(f"omp source home {source} overlaps the friend's private home")
    if home.exists() or home.is_symlink():
        remove(home)
    private_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    home.mkdir(mode=0o700)
    try:
        for name in OMP_SEED_FILES:
            origin = source / name
            if origin.is_file():
                shutil.copyfile(origin, home / name)
                (home / name).chmod(0o600)
    except BaseException:
        remove(home)
        raise
    return home


def remove(home: Path) -> None:
    """Delete a seeded home, repairing permissions changed inside it."""
    kimihome.remove(home)
