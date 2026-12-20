"""A per-run Kimi Code home for a confined kimi friend.

kimi 2.5.0 writes session state beside its configuration and has no
ephemeral-session flag, so the friend needs a writable home. Granting the
operator's own `~/.kimi-code` for that also granted `config.toml`, which
decides what kimi runs on its next, unconfined launch (hooks, MCP servers).
A trusted kimi launches a repository's `.mcp.json` servers inside the
sandbox even with their tools hidden, so a hostile checkout could plant a hook
that runs as the operator later. Measured: narrowing the grant to kimi's state subdirectories
fails the turn ("storage write failed"), because it also rewrites top-level
files.

Instead the friend gets `KIMI_CODE_HOME` pointed at a fresh directory inside
its private root, seeded with COPIES of the files that select its provider,
model and login, and removed as soon as the friend exits, even under --keep.
Nothing of the operator's home is granted, not even OAuth `credentials/`: a
live read-write link let a
repository-launched process swap the operator's tokens.

What copies do NOT solve: an OAuth token refreshed during a review stays in
the copy, and concurrent OAuth friends can still race one rotating refresh
token at the provider, so the operator may have to `/login` again. And the
copied keys are readable by anything running in the friend's sandbox,
repository-launched MCP servers included, for as long as the friend runs.
API-key providers avoid the first problem; only trusted repositories avoid
the second.
"""

import contextlib
import errno
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tomllib
from typing import Any

# What selects the provider, model, identity and login. Not mcp.json or
# plugins/: the operator's own MCP servers and plugins are external tools a
# review does not need, and leaving them out narrows what the friend starts.
SEED_FILES = ("config.toml", "local.toml", "device_id", "region.json")
SEED_DIRS = ("credentials",)
# When the friend may not use external tools, these force the repository's
# own MCP servers (`.mcp.json`, `.kimi-code/mcp.json`) to stay behind kimi's
# workspace-trust gate. Measured against kimi 2.5.0: with no trust record and
# this unset, a print-mode run printed "this folder is not trusted; skipped 2
# project-level MCP servers" and a canary server in each file never started;
# with KIMI_CODE_TRUST_WORKSPACE=1 both started. The seeded home carries no
# trust record (`workspace-trust/` is never copied), and the value is pinned
# rather than inherited so `--pass-env KIMI_CODE_TRUST_WORKSPACE` cannot undo it.
ISOLATION_ENV = {"KIMI_CODE_TRUST_WORKSPACE": "0"}

_HOOKS_TABLE = re.compile(r"^\s*\[\[\s*(?:hooks|\"hooks\"|'hooks')\s*\]\]\s*(?:#.*)?$")
_ANY_TABLE = re.compile(r"^\s*\[")
_INLINE_HOOKS = re.compile(r"^\s*(?:hooks|\"hooks\"|'hooks')\s*=.*$")


def strip_hooks(text: str) -> str:
    """Return config.toml without its `[[hooks]]` commands, or raise ValueError.

    kimi runs every `[[hooks]]` command in the copied config.toml on its
    events (measured: a SessionStart and a UserPromptSubmit hook both ran in a
    print-mode turn). Those are the operator's own automations -- they can
    post, sync or notify with the operator's credentials -- so a friend
    denied external tools runs without them. The result is re-parsed and must
    equal the original minus `hooks`; anything this line filter cannot remove
    cleanly is refused rather than half-removed.
    """
    original: dict[str, Any] = tomllib.loads(text)
    if "hooks" not in original:
        return text
    kept: list[str] = []
    in_hooks = False
    top_level = True
    for line in text.splitlines(keepends=True):
        if _HOOKS_TABLE.match(line):
            in_hooks = True
            top_level = False
            continue
        if _ANY_TABLE.match(line):
            in_hooks = False
            top_level = False
        if in_hooks or (top_level and _INLINE_HOOKS.match(line)):
            continue
        kept.append(line)
    stripped = "".join(kept)
    expected = {key: value for key, value in original.items() if key != "hooks"}
    try:
        reparsed = tomllib.loads(stripped)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"cannot remove hooks from kimi config.toml: {exc}") from exc
    if reparsed != expected:
        raise ValueError(
            "cannot remove hooks from kimi config.toml cleanly; move them to plain "
            "[[hooks]] tables or grant this provider external tools"
        )
    return stripped


def source_home(environ: dict[str, str] | os._Environ[str]) -> Path:
    """The operator's kimi home, as kimi itself resolves it, made absolute.

    Anchored here because the friend runs from another directory: a relative
    KIMI_CODE_HOME would otherwise name a different place inside it.
    """
    configured = environ.get("KIMI_CODE_HOME")
    home = Path(configured).expanduser() if configured else Path.home() / ".kimi-code"
    return home.absolute()


def private_home(private_root: Path, source: Path, *, strip_config_hooks: bool = False) -> Path:
    """Seed `<private_root>/kimi-code` with copies from `source`.

    A symlinked seed (a dotfiles-managed config.toml) is copied from its
    target: the operator owns this home, not the repository under review, and
    skipping it turned a working install into a misleading auth failure.
    A symlinked seed directory is copied too, but links inside it stay links
    whose targets the sandbox never grants.
    """
    home = private_root / "kimi-code"
    resolved_source = source.resolve()
    if resolved_source == home.resolve() or home.resolve() in resolved_source.parents:
        raise ValueError(f"kimi source home {source} overlaps the friend's private home")
    # Always fresh: a home left by an interrupted run would replay stale
    # tokens and whatever an earlier sandboxed process left in it.
    if home.exists() or home.is_symlink():
        remove(home)
    private_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    home.mkdir(mode=0o700)
    try:
        _seed(home, source, strip_config_hooks=strip_config_hooks)
    except BaseException:
        remove(home)
        raise
    return home


def _seed(home: Path, source: Path, *, strip_config_hooks: bool = False) -> None:
    for name in SEED_FILES:
        origin = source / name
        if not origin.is_file():
            continue
        if name == "config.toml" and strip_config_hooks:
            text = strip_hooks(origin.read_text(encoding="utf-8"))
            fd = os.open(home / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(text)
            continue
        shutil.copyfile(origin, home / name)
        (home / name).chmod(0o600)
    for name in SEED_DIRS:
        origin = source / name
        if origin.is_dir():
            # Links inside stay links: their targets are not granted to the
            # sandbox, so a link cannot smuggle another file into the copy.
            shutil.copytree(origin, home / name, symlinks=True)


_DIR_OPEN_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)


def _open_dir_for_remove(parent_fd: int, name: str) -> int:
    try:
        child = os.open(name, _DIR_OPEN_FLAGS, dir_fd=parent_fd)
    except PermissionError:
        info = os.stat(name, dir_fd=parent_fd, follow_symlinks=False)
        if not stat.S_ISDIR(info.st_mode):
            raise OSError(errno.ELOOP, "refusing to chmod non-directory", name) from None
        os.chmod(name, 0o700, dir_fd=parent_fd)
        child = os.open(name, _DIR_OPEN_FLAGS, dir_fd=parent_fd)
    try:
        os.fchmod(child, 0o700)
    except BaseException:
        os.close(child)
        raise
    return child


def _remove_posix(home: Path) -> None:
    try:
        info = os.lstat(home)
    except FileNotFoundError:
        return
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        home.unlink()
        return
    parent_fd = os.open(home.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        try:
            home_fd = _open_dir_for_remove(parent_fd, home.name)
        except FileNotFoundError:
            return
        # Stack entries: (dir_fd, parent_fd, dir_name, pending_names)
        stack: list[tuple[int, int, str, list[str]]] = [
            (home_fd, parent_fd, home.name, list(os.listdir(home_fd)))  # noqa: PTH208
        ]
        try:
            while stack:
                current_fd, enclosing_fd, dir_name, names = stack[-1]
                if not names:
                    stack.pop()
                    os.close(current_fd)
                    os.rmdir(dir_name, dir_fd=enclosing_fd)
                    continue
                name = names.pop()
                try:
                    entry_info = os.stat(name, dir_fd=current_fd, follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if stat.S_ISDIR(entry_info.st_mode):
                    child = _open_dir_for_remove(current_fd, name)
                    try:
                        child_names = list(os.listdir(child))  # noqa: PTH208
                    except BaseException:
                        os.close(child)
                        raise
                    stack.append((child, current_fd, name, child_names))
                else:
                    os.unlink(name, dir_fd=current_fd)
        finally:
            for fd, _enclosing_fd, _dir_name, _names in reversed(stack):
                with contextlib.suppress(OSError):
                    os.close(fd)
    finally:
        os.close(parent_fd)


def _remove_windows(home: Path) -> None:
    try:
        info = os.lstat(home)
    except FileNotFoundError:
        return
    if stat.S_ISLNK(info.st_mode):
        with contextlib.suppress(OSError):
            home.chmod(stat.S_IWRITE | stat.S_IREAD)
        try:
            home.unlink()
        except IsADirectoryError:
            home.rmdir()
        return
    if getattr(info, "st_reparse_tag", 0) != 0:
        raise OSError(errno.ELOOP, "refusing to traverse reparse point", str(home))
    if not stat.S_ISDIR(info.st_mode):
        with contextlib.suppress(OSError):
            home.chmod(stat.S_IWRITE | stat.S_IREAD)
        home.unlink()
        return

    # Iterative post-order removal: (path, expanded)
    stack: list[tuple[Path, bool]] = [(home, False)]
    while stack:
        current, expanded = stack.pop()
        if expanded:
            current.rmdir()
            continue
        with contextlib.suppress(OSError):
            current.chmod(stat.S_IRWXU)
        stack.append((current, True))
        with os.scandir(current) as entries:
            for entry in entries:
                entry_path = Path(entry.path)
                try:
                    entry_info = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if stat.S_ISLNK(entry_info.st_mode):
                    with contextlib.suppress(OSError):
                        entry_path.chmod(stat.S_IWRITE | stat.S_IREAD)
                    try:
                        entry_path.unlink()
                    except IsADirectoryError:
                        entry_path.rmdir()
                    continue
                if getattr(entry_info, "st_reparse_tag", 0) != 0:
                    raise OSError(
                        errno.ELOOP, "refusing to traverse reparse point", str(entry_path)
                    )
                if stat.S_ISDIR(entry_info.st_mode):
                    stack.append((entry_path, False))
                else:
                    with contextlib.suppress(OSError):
                        entry_path.chmod(stat.S_IWRITE | stat.S_IREAD)
                    entry_path.unlink()


def remove(home: Path) -> None:
    """Delete a seeded home, repairing permissions something inside changed.

    Never follows a planted symlink or Windows junction out of the tree, and
    never modifies `home.parent`'s permissions. A failure that survives the
    repair is raised: silently keeping copied keys on disk is the outcome this
    function exists to prevent.
    """
    if sys.platform == "win32":
        _remove_windows(home)
    else:
        _remove_posix(home)
