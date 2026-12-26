"""Per-run private CLI homes for confined friends that require writable state.

Codex writes session state, logs, and sqlite databases under CODEX_HOME on
every run. Mounting the operator's `~/.codex` read-write inside a confined
sandbox allows an untrusted repository or prompt-injected friend to modify
files that affect future unconfined launches. Seeding a per-run copy inside
the friend's private isolation root keeps credentials readable for the turn
without granting host-persistent write access, and removing the private root
in `finally` ensures copied credentials never outlive the dispatch.

agy has no home variable of its own: it finds `.gemini` under `$HOME`, so a
confined agy gets a private `$HOME` holding a narrow `.gemini` copy instead.
"""

from collections.abc import Mapping
import os
from pathlib import Path
import re
import shutil
import sys
from urllib.parse import urlsplit
from urllib.request import url2pathname

from . import kimihome

CODEX_SEED_FILES = ("auth.json", "config.toml", "credentials.json")
# Measured against installed agy 1.6.1 by running `agy models` with `HOME`
# pointed at a scratch directory: empty, it reports "Please sign in"; seeded
# with the oauth token and the 0-byte unified-session marker alone, it lists
# models. settings.json carries the operator's agy settings. The two legacy
# root-level files are what earlier agy releases read credentials from.
# Deliberately NOT copied: conversations, history, brain, MCP and plugin
# config -- state a friend has no need to see.
#
# That measurement passed for the wrong reason (#21). Only HOME was moved, so
# agy still found the session bus at /run/user/<uid>/bus and read its token
# from the desktop keyring. Confined there is no bus: agy logs "Using
# file-based token storage because no D-Bus session bus detected" and, traced
# under bwrap, opens `antigravity-cli/antigravity-oauth-token` -- which was
# never seeded, so a confined agy was never signed in. The same `-unified`
# token copied to that name signs in and refreshes; it stands in when the
# file-storage name itself is absent (AGY_FILE_TOKEN below).
AGY_FILE_TOKEN = "antigravity-cli/antigravity-oauth-token"
AGY_SEED_FILES = (
    AGY_FILE_TOKEN,
    "antigravity-cli/antigravity-oauth-token-unified",
    "antigravity-cli/antigravity-oauth-token-unified-session",
    "antigravity-cli/settings.json",
    "antigravity-unified-session",
    "gemini-credentials.json",
    "oauth_creds.json",
)
# pi's credentials and provider catalog. Not settings.json, trust.json or
# sessions/: a confined friend reads no operator settings or history.
PI_SEED_FILES = ("auth.json", "models.json")
# omp keeps its login database apart from its settings when XDG is in use.
OMP_LOGIN_FILES = ("agent.db", "agent.db-wal", "agent.db-shm")
OMP_SETTINGS_FILES = ("config.yml", "models.yml")
# What moves omp's agent directory besides PI_CODING_AGENT_DIR.
OMP_PROFILE_ENV = ("OMP_PROFILE", "PI_PROFILE")
OMP_CONFIG_DIR_ENV = "PI_CONFIG_DIR"
_OMP_PROFILE_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}(?<!\.)")
_WINDOWS_DEVICE = re.compile(r"(?:con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\..*)?")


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


def seed_pi_home(private_root: Path, source: Path) -> Path:
    """Seed `<private_root>/pi-agent` with narrow copies from `source`.

    A seed that is a directory (or a link to one) is skipped: a malformed
    endpoint must never be copied as a tree.
    """
    home = private_root / "pi-agent"
    resolved_source = source.resolve()
    resolved_home = home.resolve()
    if resolved_source == resolved_home or resolved_home in resolved_source.parents:
        raise ValueError(f"pi source home {source} overlaps the friend's private home")
    if home.exists() or home.is_symlink():
        remove(home)
    private_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    home.mkdir(mode=0o700)
    try:
        for name in PI_SEED_FILES:
            origin = source / name
            if origin.is_file():
                shutil.copyfile(origin, home / name)
                (home / name).chmod(0o600)
    except BaseException:
        remove(home)
        raise
    return home


def omp_profile(environ: Mapping[str, str]) -> str | None:
    """The named omp profile in effect, None for the default one.

    `PI_PROFILE` is the older name, read only while `OMP_PROFILE` is unset: an
    empty `OMP_PROFILE` selects the default profile. Raises ValueError for a
    name omp itself refuses to start with.
    """
    current, older = OMP_PROFILE_ENV
    name = environ.get(current, environ.get(older, "")).strip()
    if name in ("", "default"):
        return None
    if not _OMP_PROFILE_NAME.fullmatch(name) or _WINDOWS_DEVICE.fullmatch(name):
        raise ValueError(f"invalid omp profile {name!r}")
    return name


def _omp_root(environ: Mapping[str, str]) -> tuple[Path, str | None]:
    """omp's configuration root and the named profile it holds, if any."""
    base = environ.get(OMP_CONFIG_DIR_ENV) or ".omp"
    root = Path(os.path.normpath(f"{Path.home()}/{base}"))
    try:
        profile = omp_profile(environ)
    except ValueError:
        profile = None
    return (root / "profiles" / profile if profile else root), profile


def omp_login_home(environ: Mapping[str, str]) -> Path:
    """Return the directory that holds the `agent.db` omp itself would open.

    Read from omp 19.8.14's `dirs.ts` and measured on macOS: once
    `$XDG_DATA_HOME/omp` exists (for a named profile, its own directory below
    that), the database lives there and one left in the agent directory is
    ignored. An agent directory other than the default one turns this off, and
    omp does not do it on Windows.
    """
    agent = omp_source_home(environ)
    data = environ.get("XDG_DATA_HOME")
    root, profile = _omp_root(environ)
    if not data or sys.platform == "win32" or agent != (root / "agent").absolute():
        return agent
    store = Path(data) / "omp"
    if profile:
        store = store / "profiles" / profile
    return store.absolute() if store.exists() else agent


def omp_source_home(environ: Mapping[str, str]) -> Path:
    """Return the operator's omp agent dir, chosen the way omp chooses it.

    Measured from omp 19.8.14's `pi-utils/src/dirs.ts`: a named profile has its
    own directory and ignores `PI_CODING_AGENT_DIR`; `PI_CONFIG_DIR` renames
    `.omp` below the home directory, even when it starts with a slash. A
    profile name omp refuses counts as the default here, as in omp's loader.
    """
    root, profile = _omp_root(environ)
    if profile is not None:
        return (root / "agent").absolute()
    raw = environ.get("PI_CODING_AGENT_DIR")
    if not raw:
        return (root / "agent").absolute()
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


def seed_omp_home(private_root: Path, source: Path, login: Path) -> Path:
    """Seed `<private_root>/omp-agent` with narrow copies.

    Settings come from `source` and the login database from `login`, usually
    the same directory. A missing database is not looked for in `source`: omp
    would not use one there, and it may be another account's.
    """
    home = private_root / "omp-agent"
    resolved_home = home.resolve()
    for origin in (source, login):
        resolved = origin.resolve()
        if resolved == resolved_home or resolved_home in resolved.parents:
            raise ValueError(f"omp source home {origin} overlaps the friend's private home")
    if home.exists() or home.is_symlink():
        remove(home)
    private_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    home.mkdir(mode=0o700)
    try:
        seeds = [login / name for name in OMP_LOGIN_FILES]
        seeds += [source / name for name in OMP_SETTINGS_FILES]
        for origin in seeds:
            if origin.is_file():
                shutil.copyfile(origin, home / origin.name)
                (home / origin.name).chmod(0o600)
    except BaseException:
        remove(home)
        raise
    return home


def agy_source_home(environ: Mapping[str, str]) -> Path:
    """Return the operator's agy state directory, `$HOME/.gemini`."""
    raw = environ.get("HOME")
    home = Path(raw).expanduser() if raw else Path.home()
    return (home / ".gemini").absolute()


def seed_agy_home(private_root: Path, source: Path) -> Path:
    """Seed `<private_root>/agy-home/.gemini` from `source`; return the new `$HOME`."""
    home = private_root / "agy-home"
    resolved_source = source.resolve()
    resolved_home = home.resolve()
    if resolved_source == resolved_home or resolved_home in resolved_source.parents:
        raise ValueError(f"agy source home {source} overlaps the friend's private home")
    if home.exists() or home.is_symlink():
        remove(home)
    private_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    home.mkdir(mode=0o700)
    try:
        gemini = home / ".gemini"
        gemini.mkdir(mode=0o700)
        for name in AGY_SEED_FILES:
            origin = source / name
            if name == AGY_FILE_TOKEN and not origin.is_file():
                origin = source / f"{AGY_FILE_TOKEN}-unified"
            if origin.is_file():
                target = gemini / name
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                shutil.copyfile(origin, target)
                target.chmod(0o600)
    except BaseException:
        remove(home)
        raise
    return home


def remove(home: Path) -> None:
    """Delete a seeded home, repairing permissions changed inside it."""
    kimihome.remove(home)
