"""Shared operation context. One transaction per operation, never per conversation."""

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from ..errors import AfError

if TYPE_CHECKING:
    import sqlite3

Fields = dict[str, Any]
MAX_BODY = 16 * 1024
MAX_ARTIFACT = 1024 * 1024
RETENTION = 30 * 86400
PAGE = 50
NOTICE_HOSTS = ("codex", "claude", "omp", "agy", "opencode", "kimi", "pi")
EFFECTS = ("slam", "gentle", "heart", "confetti", "spotlight")


class ChatError(AfError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        details: "Fields | None" = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable
        # Structured facts about the refusal, such as an ambiguous
        # selector's candidates. Copied into the JSON error as they are.
        self.details = details or {}


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex}"


@dataclass(frozen=True)
class Context:
    db: "sqlite3.Connection"
    session: str
    room: str
    op: str
    fields: Fields
    now: int
    cwd: Path
    key: str
    # The hash of the host's conversation ID and the harness afriend detected,
    # both taken from the process environment and never from a peer.
    binding: str | None = None
    host: str | None = None
    # The caller's worktree and branch, read before the store is locked.
    place: str | None = None


def span(seconds: int) -> str:
    """A length of time for a one-line status, or nothing under a minute."""
    for divisor, unit in ((86400, "d"), (3600, "h"), (60, "min")):
        if seconds >= divisor:
            return f"{seconds // divisor} {unit}"
    return ""
