"""What a membership should know without asking: unread mail and new peers.

Every chat operation reports it, so a conversation on manual delivery learns
of mail the next time it runs any chat command, and no model turn is spent
to find out.
"""

import sqlite3

from . import parked, rooms
from .common import PAGE, RETENTION, Fields


def _senders(
    db: sqlite3.Connection, member: str, now: int, *, untold: bool = False
) -> list[Fields]:
    rows = db.execute(
        """SELECT m.id,m.name,m.harness,m.task,COUNT(*) AS count
           FROM inbox i JOIN events e ON i.event=e.seq JOIN members m ON m.id=e.sender
           WHERE i.recipient=? AND i.acked IS NULL AND e.expires>? AND (?=0 OR i.told IS NULL)
           GROUP BY m.id ORDER BY MIN(i.event)""",
        (member, now, untold),
    ).fetchall()
    return [
        dict(
            id=row["id"],
            name=row["name"],
            harness=row["harness"],
            display=rooms.display_name(dict(row)),
            count=row["count"],
        )
        for row in rows
    ]


def _arrivals(db: sqlite3.Connection, member: str, room: str, now: int) -> list[Fields]:
    """Open peers that joined since this membership was last told. Marks them told."""
    (noticed,) = db.execute("SELECT noticed FROM members WHERE id=?", (member,)).fetchone()
    rows = db.execute(
        """SELECT * FROM members WHERE room=? AND id<>? AND seq>?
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
    row = db.execute("SELECT * FROM members WHERE id=?", (member,)).fetchone()
    info = rooms.identity(row)
    senders = _senders(db, member, now)
    found: Fields = dict(
        you=dict(id=member, display=rooms.display_name(info), **info),
        unread=sum(sender["count"] for sender in senders),
        unread_from=senders,
        joined=_arrivals(db, member, room, now),
    )
    held = parked.held_for(db, member, room, now)
    if held:
        found["held"] = held
    return found


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" + ("" if number == 1 else "s")


def line(found: Fields) -> str:
    """One line for a person or a host to read, or nothing when all is quiet."""
    parts = []
    if found["unread"]:
        who = ", ".join(sender["display"] for sender in found["unread_from"])
        parts.append(f"{found['unread']} unread from {who}")
    if found["joined"]:
        parts.append(", ".join(peer["display"] for peer in found["joined"]) + " joined")
    if found.get("held"):
        parts.append(_count(len(found["held"]), "message") + " held as ambiguous")
    return "afriend: " + "; ".join(parts) if parts else ""


def notice(db: sqlite3.Connection, member: str, room: str, now: int) -> str:
    """The line for a host's own surface. Mail already announced is not repeated."""
    senders = _senders(db, member, now, untold=True)
    # Marked per message: one parked long ago can reach this inbox after newer mail.
    db.execute("UPDATE inbox SET told=? WHERE recipient=? AND told IS NULL", (now, member))
    found: Fields = dict(
        unread=sum(sender["count"] for sender in senders),
        unread_from=senders,
        joined=_arrivals(db, member, room, now),
    )
    return line(found)
