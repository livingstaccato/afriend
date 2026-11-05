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
its private root, seeded with copies of the files that select its provider
and model. Everything it writes is torn down with the round. OAuth tokens are
the one exception: `credentials/` is linked rather than copied, because a
refresh that rotated a copied token would sign the operator out. Tokens
grant no code execution on a later launch.
"""

import os
from pathlib import Path
import shutil

# What selects the provider, model and identity. Not mcp.json or plugins/:
# the operator's own MCP servers and plugins are external tools a review
# does not need, and leaving them out narrows what the friend can start.
SEED_FILES = ("config.toml", "local.toml", "device_id", "region.json")


def source_home(environ: dict[str, str] | os._Environ[str]) -> Path:
    """The operator's kimi home, as kimi itself resolves it."""
    configured = environ.get("KIMI_CODE_HOME")
    return Path(configured).expanduser() if configured else Path.home() / ".kimi-code"


def private_home(private_root: Path, source: Path) -> tuple[Path, tuple[str, ...]]:
    """Seed `<private_root>/kimi-code` from `source`.

    Returns the new home and the real paths the sandbox must grant read-write
    (the linked `credentials/`, when the operator has one).
    """
    home = private_root / "kimi-code"
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name in SEED_FILES:
        origin = source / name
        if origin.is_file() and not origin.is_symlink():
            shutil.copyfile(origin, home / name)
            (home / name).chmod(0o600)
    grants: tuple[str, ...] = ()
    credentials = source / "credentials"
    if credentials.is_dir() and not credentials.is_symlink():
        link = home / "credentials"
        if not link.exists():
            link.symlink_to(credentials, target_is_directory=True)
        grants = (str(credentials),)
    return home, grants
