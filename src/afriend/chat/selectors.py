"""Find the open peers a selector names. Matching never widens an audience.

A selector is what a person or an agent says to mean a peer: `@codex` (a
harness or a name), `@role:NAME`, `@task:WORDS`, or a `p_` ID. The leading
`@` is optional. Case is ignored.
"""

import re
import sqlite3

from . import emblems
from .common import RETENTION, ChatError, Fields
from .schema import PEOPLE

_ADDRESS = re.compile(r"p_[a-f0-9]{32}")
_SESSION = re.compile(r"s_[a-f0-9]{32}")


def is_address(selector: str) -> bool:
    return bool(_ADDRESS.fullmatch(selector))


def _words(text: str) -> str:
    return " ".join(text.casefold().split())


def _matches(row: sqlite3.Row, selector: str) -> bool:
    if is_address(selector):
        return bool(row["id"] == selector)
    text = selector.removeprefix("@")
    kind, colon, rest = text.partition(":")
    if colon and kind.casefold() == "role":
        return bool(row["role"]) and _words(row["role"]) == _words(rest)
    if colon and kind.casefold() == "task":
        return bool(row["task"]) and _words(row["task"]) == _words(rest)
    word = _words(text)
    return word in {_words(row[column] or "") for column in ("name", "nickname", "harness")}


def matching(
    db: sqlite3.Connection, room: str, now: int, selector: str, exclude: str
) -> list[sqlite3.Row]:
    """Open members of the room the selector names, other than `exclude`."""
    if _SESSION.fullmatch(selector):
        raise ChatError(
            "private_id",
            "A session ID is private to its own conversation. Use the peer's name, "
            "harness or its p_ ID from chat peers.",
        )
    rows = db.execute(
        f"""SELECT * FROM {PEOPLE} WHERE room=? AND closed IS NULL AND seen>? AND id<>?
           ORDER BY name,id""",
        (room, now - RETENTION, exclude),
    ).fetchall()
    return [row for row in rows if _matches(row, selector)]


def ever_matching(db: sqlite3.Connection, room: str, selector: str) -> list[str]:
    """Every member the selector names, those who left included. For reading only."""
    rows = db.execute("SELECT * FROM members WHERE room=?", (room,))
    return [str(row["id"]) for row in rows if _matches(row, selector)]


def names_self(db: sqlite3.Connection, member: str, selector: str) -> bool:
    row = db.execute("SELECT * FROM members WHERE id=?", (member,)).fetchone()
    return row is not None and _matches(row, selector)


def card(row: sqlite3.Row) -> Fields:
    """What tells two candidates apart. Never the session ID."""
    emoji = row["emoji"] or emblems.choose(row["name"])
    found = dict(id=row["id"], emoji=emoji, name=row["name"], harness=row["harness"])
    for key, column in (("task", "task"), ("where", "place"), ("role", "role")):
        if row[column]:
            found[key] = row[column]
    return found


def ambiguous(selector: str, rows: list[sqlite3.Row]) -> ChatError:
    cards = [card(row) for row in rows]
    listed = "; ".join(
        " · ".join(str(value) for key, value in item.items() if key != "id") + f" ({item['id']})"
        for item in cards
    )
    return ChatError(
        "ambiguous",
        f"More than one peer answers to {selector}: {listed}. Choose one by its ID.",
        details={"selector": selector, "candidates": cards},
    )
