"""Translate explicit local input and operation responses at the CLI boundary."""

import argparse
import errno
import json
import os
from pathlib import Path
import stat
import sys
from typing import Any

from ..secureio import secure_read_bytes

_SCHEMA = "afriend.chat/1"
_CLI_FIELDS = {"command", "home_json", "chat_command", "json", "session", "file", "stdin"}


def _state_home() -> Path:
    configured = Path(os.environ.get("XDG_STATE_HOME", ""))
    home = configured if configured.is_absolute() else Path.home() / ".local" / "state"
    # Pin the operator's own directory to its canonical spelling, as the run
    # store does. Darwin reaches /tmp and its temp directory through links,
    # and the chat store refuses any link on the way to its files. Everything
    # below this directory is still walked without following one.
    return home.resolve()


# Links replaced before giving up on one path: a system has a handful.
_SYSTEM_LINKS = 16


def _system_spelling(path: Path) -> Path:
    """Replace the links in a path that only root could have placed.

    Chat input must not come through a link: a checkout can hold one that
    names a private file. Darwin, though, reaches /tmp and /var through links
    of its own. A link is replaced by its target only while every directory
    above it belongs to root and nobody else may write there, so the link
    cannot be one a user or a repository supplied. From the first directory
    anyone else controls, the path is left as given and the read refuses any
    link in it.
    """
    if os.name != "posix":
        return path
    for _ in range(_SYSTEM_LINKS):
        current = Path(path.anchor)
        parts = path.parts[1:]
        for index, part in enumerate(parts):
            try:
                above = current.lstat()
                info = (current / part).lstat()
            except OSError:
                return path
            if above.st_uid != 0 or above.st_mode & 0o022:
                return path
            if stat.S_ISLNK(info.st_mode):
                if info.st_uid != 0:
                    return path
                target = os.path.normpath(current / (current / part).readlink())
                path = Path(target).joinpath(*parts[index + 1 :])
                break
            current /= part
        else:
            return path
    return path


def _read_body(filename: str | None, limit: int) -> str:
    from ..chat.common import ChatError

    try:
        if filename is None:
            payload = sys.stdin.buffer.read(limit + 1)
            if len(payload) > limit:
                raise OSError(errno.EFBIG, "input exceeds byte limit")
        else:
            path = _system_spelling(Path(filename).absolute())
            # Anchor above every user-selected directory, so the secure walk
            # checks the parent and ancestors as well as the final component.
            payload = secure_read_bytes(path, root=Path(path.anchor), max_bytes=limit)
        return payload.decode("utf-8")
    except UnicodeError as exc:
        raise ChatError("invalid_utf8", "Chat input must be UTF-8.") from exc
    except OSError as exc:
        if exc.errno == errno.EFBIG:
            raise ChatError("too_large", f"Input exceeds {limit // 1024} KiB.") from exc
        if filename is None:
            raise ChatError("unreadable_input", "Cannot read standard input.") from exc
        raise ChatError("unreadable_file", "Choose a readable regular file without links.") from exc


def _call(args: argparse.Namespace) -> dict[str, Any] | None:
    from ..chat.common import MAX_ARTIFACT, MAX_BODY, ChatError

    try:
        from ..chat.service import LocalChat

        if args.chat_command == "setup":
            from ..chat.setup import setup

            return setup(args.host, args.install, repair=args.repair, uninstall=args.uninstall)

        if args.chat_command == "mcp":
            from ..chat.codex_mcp import serve

            serve(_state_home())
            return None

        if args.chat_command == "listen":
            from ..chat.delivery import listen

            listen(args, _state_home(), _SCHEMA)
            return None

        if args.chat_command == "watch":
            from ..chatwatch import follow
            from ..errors import UsageError

            try:
                follow(args, _state_home(), _SCHEMA)
            except UsageError as exc:
                raise ChatError("unavailable", str(exc)) from exc
            return None
    except ImportError as exc:
        if exc.name not in ("sqlite3", "_sqlite3"):
            raise
        raise ChatError(
            "sqlite_unavailable", "Local chat requires Python with SQLite support."
        ) from exc

    op = args.chat_command
    fields = {k: v for k, v in vars(args).items() if k not in _CLI_FIELDS and v is not None}
    filename = getattr(args, "file", None)
    if getattr(args, "stdin", False) or filename is not None:
        limit = MAX_ARTIFACT if op in ("review", "submit") else MAX_BODY
        fields["body"] = _read_body(filename, limit)
    return LocalChat(_state_home()).call(
        op,
        session=getattr(args, "session", None),
        fields=fields,
        cwd=Path.cwd(),
        now=None,
    )


def cmd_chat(args: argparse.Namespace) -> int:
    from ..chat.common import ChatError
    from ..chatdisplay import display, display_error

    try:
        data = _call(args)
        if data is None:
            return 0
    except ChatError as exc:
        if args.json:
            error = {"code": exc.code, "message": str(exc), "retryable": exc.retryable}
            print(json.dumps({"schema": _SCHEMA, "ok": False, "error": error}))
        else:
            display_error(exc.code, str(exc))
        return exc.exit_code

    failed = (
        args.chat_command == "setup"
        and (args.install or args.repair or args.uninstall)
        and any(
            row["status"]
            in ("conflict", "left behind", "unavailable", "unsupported", "moved", "update plugin")
            or (args.host and row["status"] == "off PATH")
            for row in data["receivers"]
        )
    )
    if args.json:
        envelope = {"schema": _SCHEMA, "ok": not failed, "data": data}
        if failed:
            envelope["error"] = {
                "code": "setup_failed",
                "message": "Check the receiver statuses.",
                "retryable": False,
            }
        print(json.dumps(envelope))
    else:
        display(args.chat_command, data, confirmed=getattr(args, "confirm", False))
    return int(failed)
