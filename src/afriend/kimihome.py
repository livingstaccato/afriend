"""A per-run Kimi Code home for a confined kimi friend.

kimi 2.5.0 writes session state beside its configuration and has no
ephemeral-session flag, so the friend needs a writable home. Granting the
operator's own `~/.kimi-code` for that also granted `config.toml`, which
decides what kimi runs on its next, unconfined launch (hooks, MCP servers).
kimi launches a repository's `.mcp.json` servers inside the sandbox even with
their tools hidden, so a hostile checkout could plant a hook that runs as the
operator later. Measured: narrowing the grant to kimi's state subdirectories
fails the turn ("storage write failed"), because it also rewrites top-level
files.

Instead the friend gets `KIMI_CODE_HOME` pointed at a fresh directory inside
its private root, seeded with COPIES of the files that select its provider,
model and login, and removed as soon as the friend exits, even under --keep.
Nothing of the operator's home is granted, not even OAuth `credentials/`: a
live read-write link let a
repository-launched process swap the operator's tokens, and let concurrent
friends race one rotating refresh token. The cost is that an OAuth token
refreshed during a review stays in the copy, so a provider that rotates
refresh tokens may ask the operator to `/login` again. API-key providers are
unaffected.
"""

import os
from pathlib import Path
import shutil

# What selects the provider, model, identity and login. Not mcp.json or
# plugins/: the operator's own MCP servers and plugins are external tools a
# review does not need, and leaving them out narrows what the friend starts.
SEED_FILES = ("config.toml", "local.toml", "device_id", "region.json")
SEED_DIRS = ("credentials",)


def source_home(environ: dict[str, str] | os._Environ[str]) -> Path:
    """The operator's kimi home, as kimi itself resolves it, made absolute.

    Anchored here because the friend runs from another directory: a relative
    KIMI_CODE_HOME would otherwise name a different place inside it.
    """
    configured = environ.get("KIMI_CODE_HOME")
    home = Path(configured).expanduser() if configured else Path.home() / ".kimi-code"
    return home.absolute()


def private_home(private_root: Path, source: Path) -> Path:
    """Seed `<private_root>/kimi-code` with copies from `source`.

    A symlinked seed (a dotfiles-managed config.toml) is copied from its
    target: the operator owns this home, not the repository under review, and
    skipping it turned a working install into a misleading auth failure.
    Directory symlinks are materialized too, so the copy links nowhere.
    """
    home = private_root / "kimi-code"
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name in SEED_FILES:
        origin = source / name
        if origin.is_file():
            shutil.copyfile(origin, home / name)
            (home / name).chmod(0o600)
    for name in SEED_DIRS:
        origin = source / name
        if origin.is_dir() and not (home / name).exists():
            shutil.copytree(origin, home / name)
    return home
