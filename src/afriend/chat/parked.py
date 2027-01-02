"""Mail addressed to a peer who is not here yet. Parking grants nothing.

A selector that matches nobody when a message is sent is kept with the
message. When exactly one open peer answers to it, the message reaches that
peer's inbox and the sender's thread records who and when. While two answer
to it the message is held: a wrong recipient is worse than a delay.
"""

import json
import sqlite3

from . import selectors
from .common import ChatError, Context, Fields

_OPEN = ("parked", "ambiguous")


def _sync(db: sqlite3.Connection, event: int, candidates: dict[str, list[Fields]]) -> None:
    """Rewrite the stored envelope so every reader sees the current holds."""
    row = db.execute("SELECT envelope FROM events WHERE seq=?", (event,)).fetchone()
    envelope = json.loads(row["envelope"])
    entries = []
    for hold in db.execute(
        """SELECT p.selector,p.state,p.peer,p.at,m.name FROM parked p
           LEFT JOIN members m ON m.id=p.peer WHERE p.event=? ORDER BY p.rowid""",
        (event,),
    ):
        entry: Fields = dict(selector=hold["selector"], state=hold["state"])
        if hold["state"] == "bound":
            entry.update(peer=hold["peer"], peer_name=hold["name"], at=hold["at"])
            if hold["peer"] not in envelope["recipients"]:
                envelope["recipients"].append(hold["peer"])
                envelope["recipient_names"].append(hold["name"])
        elif hold["state"] == "ambiguous":
            entry["candidates"] = candidates.get(hold["selector"], [])
        entries.append(entry)
    envelope["parked"] = entries
    envelope["delivery"] = (
        "queued" if envelope["recipients"] or envelope["visibility"] == "room" else "parked"
    )
    db.execute(
        "UPDATE events SET envelope=? WHERE seq=?",
        (json.dumps(envelope, ensure_ascii=False), event),
    )


def park(ctx: Context, event: int, waiting: list[str]) -> None:
    ctx.db.executemany(
        "INSERT INTO parked(event,selector,room,sender,state) VALUES(?,?,?,?,'parked')",
        [(event, selector, ctx.room, ctx.session) for selector in waiting],
    )


def settle(db: sqlite3.Connection, room: str, now: int) -> None:
    """Deliver each hold that one open peer now answers to. Hold the rest."""
    holds = db.execute(
        f"""SELECT p.event,p.selector,p.sender,p.state FROM parked p
            JOIN events e ON e.seq=p.event
            WHERE p.room=? AND p.state IN ({",".join("?" * len(_OPEN))}) AND e.expires>?
            ORDER BY p.event""",
        (room, *_OPEN, now),
    ).fetchall()
    for hold in holds:
        found = selectors.matching(db, room, now, hold["selector"], hold["sender"])
        where = (hold["event"], hold["selector"])
        if len(found) == 1:
            peer = found[0]["id"]
            db.execute("INSERT OR IGNORE INTO inbox(recipient,event) VALUES(?,?)", (peer, where[0]))
            db.execute(
                "UPDATE parked SET state='bound',peer=?,at=? WHERE event=? AND selector=?",
                (peer, now, *where),
            )
            _sync(db, hold["event"], {})
            continue
        state = "ambiguous" if found else "parked"
        if state != hold["state"] or found:
            db.execute("UPDATE parked SET state=? WHERE event=? AND selector=?", (state, *where))
            _sync(db, hold["event"], {hold["selector"]: [selectors.card(db, row) for row in found]})


def held_for(db: sqlite3.Connection, member: str, room: str, now: int) -> list[Fields]:
    """Messages held because this member and another both answer to them.

    Only that a message is held, and for which selector. Never its body: the
    member is not yet a recipient.
    """
    rows = db.execute(
        """SELECT e.id,p.selector,m.name FROM parked p JOIN events e ON e.seq=p.event
           JOIN members m ON m.id=p.sender
           WHERE p.room=? AND p.state='ambiguous' AND p.sender<>? AND e.expires>?
           ORDER BY p.event""",
        (room, member, now),
    ).fetchall()
    return [
        dict(message=row["id"], selector=row["selector"], sender_name=row["name"])
        for row in rows
        if selectors.names_self(db, member, row["selector"])
    ]


def waiting(db: sqlite3.Connection, event: int) -> list[str]:
    rows = db.execute(
        f"""SELECT selector FROM parked WHERE event=? AND state IN ({",".join("?" * len(_OPEN))})
            ORDER BY rowid""",
        (event, *_OPEN),
    )
    return [str(row[0]) for row in rows]


def retract(ctx: Context) -> Fields:
    """Withdraw the holds of one of the sender's own messages. Bound mail stays."""
    row = ctx.db.execute(
        "SELECT seq,id FROM events WHERE id=? AND room=? AND sender=? AND expires>?",
        (ctx.fields["message"], ctx.room, ctx.session, ctx.now),
    ).fetchone()
    withdrawn = waiting(ctx.db, row["seq"]) if row else []
    if not withdrawn:
        raise ChatError("unavailable", "No parked message from this session has that ID.")
    ctx.db.execute(
        f"""UPDATE parked SET state='cancelled',at=? WHERE event=?
            AND state IN ({",".join("?" * len(_OPEN))})""",
        (ctx.now, row["seq"], *_OPEN),
    )
    _sync(ctx.db, row["seq"], {})
    return {"message": row["id"], "retracted": withdrawn}
