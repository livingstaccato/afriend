"""What a membership should know without asking: unread mail and new peers.

Every chat operation reports it, so a conversation on manual delivery learns
of mail the next time it runs any chat command, and no model turn is spent
to find out.
"""

import sqlite3

from . import parked, rooms
from .common import PAGE, RETENTION, Fields, span
from .schema import PEOPLE, VERSION

PREFIX = "afriend: "


def sender(row: sqlite3.Row) -> Fields:
    """Who a message is from, or to, as a conversation names them."""
    return dict(
        id=row["id"],
        name=row["name"],
        harness=row["harness"],
        display=rooms.display_name(dict(row)),
    )


def by_sender(rows: list[sqlite3.Row]) -> list[Fields]:
    """One entry per sender, in the order their oldest message arrived."""
    found: dict[str, Fields] = {}
    for row in rows:
        entry = found.setdefault(row["id"], {**sender(row), "count": 0, "oldest": row["created"]})
        entry["count"] += 1
        entry["oldest"] = min(entry["oldest"], row["created"])
    return list(found.values())


def _senders(db: sqlite3.Connection, member: str, now: int) -> list[Fields]:
    rows = db.execute(
        f"""SELECT m.id,m.name,m.harness,m.task,m.emoji,e.created
           FROM inbox i JOIN events e ON i.event=e.seq JOIN {PEOPLE} m ON m.id=e.sender
           WHERE i.recipient=? AND i.acked IS NULL AND e.expires>? ORDER BY i.event""",
        (member, now),
    ).fetchall()
    return by_sender(rows)


def _oldest(senders: list[Fields]) -> int | None:
    return min((sender["oldest"] for sender in senders), default=None)


def arrivals(db: sqlite3.Connection, member: str, room: str, now: int) -> list[Fields]:
    """Open peers that joined since this membership was last told. Marks them told."""
    (noticed,) = db.execute("SELECT noticed FROM members WHERE id=?", (member,)).fetchone()
    rows = db.execute(
        f"""SELECT * FROM {PEOPLE} WHERE room=? AND id<>? AND seq>?
           AND closed IS NULL AND seen>? ORDER BY seq""",
        (room, member, noticed, now - RETENTION),
    ).fetchall()
    (high,) = db.execute("SELECT COALESCE(MAX(seq),0) FROM members").fetchone()
    db.execute("UPDATE members SET noticed=? WHERE id=?", (high, member))
    return [
        dict(id=row["id"], display=rooms.display_name(rooms.identity(row)), **rooms.identity(row))
        for row in rows[:PAGE]
    ]


def report(db: sqlite3.Connection, member: str, room: str, now: int) -> Fields:
    row = db.execute(f"SELECT * FROM {PEOPLE} WHERE id=?", (member,)).fetchone()
    info = rooms.identity(row)
    senders = _senders(db, member, now)
    found: Fields = dict(
        you=dict(id=member, display=rooms.display_name(info), **info),
        unread=sum(sender["count"] for sender in senders),
        unread_from=senders,
        oldest=_oldest(senders),
        joined=arrivals(db, member, room, now),
    )
    held = parked.held_for(db, member, room, now)
    if held:
        found["held"] = held
    return found


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" + ("" if number == 1 else "s")


def line(found: Fields, now: int) -> str:
    """One line for a person or a host to read, or nothing when all is quiet."""
    parts = []
    if found["unread"]:
        who = ", ".join(sender["display"] for sender in found["unread_from"])
        age = span(now - found["oldest"])
        parts.append(f"{found['unread']} unread from {who}" + (f", oldest {age}" if age else ""))
    if found["joined"]:
        parts.append(", ".join(peer["display"] for peer in found["joined"]) + " joined")
    if found.get("held"):
        parts.append(_count(len(found["held"]), "message") + " held as ambiguous")
    return PREFIX + "; ".join(parts) if parts else ""


def peek(db: sqlite3.Connection, binding: str, now: int) -> str:
    """The unread line for a command outside chat, from a read-only store."""
    if db.execute("PRAGMA user_version").fetchone()[0] != VERSION:
        return ""
    row = db.execute(
        "SELECT id FROM members WHERE binding=? AND closed IS NULL AND seen>?",
        (binding, now - RETENTION),
    ).fetchone()
    senders = _senders(db, row["id"], now) if row else []
    unread = sum(sender["count"] for sender in senders)
    return line(dict(unread=unread, unread_from=senders, oldest=_oldest(senders), joined=[]), now)
