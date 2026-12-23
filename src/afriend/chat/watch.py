"""Read-only, room-scoped snapshots and bounded catch-up for chat observers."""

from dataclasses import dataclass
import json
from pathlib import Path
import sqlite3
import time

from . import rooms
from .common import PAGE, RETENTION, ChatError, Fields
from .schema import VERSION
from .store import snapshot
from .validation import validate


@dataclass(frozen=True)
class Batch:
    scope: str
    peers: list[Fields]
    items: list[Fields]
    more: bool = False


def _visible(row: sqlite3.Row) -> Fields:
    # Never include session handles, retry keys or hidden sequence numbers in a stream.
    event = json.loads(row["envelope"])
    return {
        name: event[name]
        for name in (
            "sender_name",
            "recipient_names",
            "message",
            "thread",
            "kind",
            "created",
            "body",
        )
    } | {
        "effect": event.get("effect", "auto"),
        "visibility": event.get("visibility", "participants"),
    }


class Watch:
    def __init__(self, home: Path, cwd: Path, session: str | None, fields: Fields) -> None:
        validate("watch", session, fields, observer=True)
        if not home.is_absolute():
            raise ChatError("storage", "Chat requires an absolute state directory.")
        self.home = home
        self.session = session
        self.key = "" if session else rooms.scope(cwd, fields)
        self.thread = fields.get("thread")
        self.peer = fields.get("peer")
        self.tail = fields.get("tail", 20)
        self.cursor: int | None = None

    def _empty(self) -> Batch:
        if self.session:
            raise ChatError("unavailable", "Unknown, closed or expired session.")
        self.cursor = 0
        return Batch(rooms.label(self.key), [], [])

    def poll(self) -> Batch:
        """Read one consistent page. Release the database before output or sleeping."""
        with snapshot(self.home) as db:
            if db is None:
                return self._empty()
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                return self._empty()
            if version not in (4, VERSION):
                raise ChatError(
                    "unsupported_schema", "This chat store requires a different version of afriend."
                )
            now = int(time.time())
            if self.session:
                room = db.execute(
                    """SELECT r.id,r.scope FROM rooms r JOIN members m ON r.id=m.room
                           WHERE m.id=? AND m.closed IS NULL AND m.seen>?""",
                    (self.session, now - RETENTION),
                ).fetchone()
            else:
                room = db.execute(
                    "SELECT id,scope FROM rooms WHERE scope=?", (self.key,)
                ).fetchone()
            if room is None:
                return self._empty()
            rid = room["id"]
            peers = [
                dict(
                    name=row["name"],
                    harness=row["harness"],
                    availability="listening" if row["listening"] > now else "manual",
                )
                for row in db.execute(
                    """SELECT name,harness,listening FROM members WHERE
                       room=? AND closed IS NULL AND seen>? ORDER BY name,id""",
                    (rid, now - RETENTION),
                )
            ]
            items, more = self._events(db, rid, now, version)
            return Batch(rooms.label(room["scope"]), peers, items, more)

    def _events(
        self, db: sqlite3.Connection, rid: str, now: int, version: int
    ) -> tuple[list[Fields], bool]:
        initial = self.cursor is None
        high = db.execute("SELECT COALESCE(MAX(seq),0) FROM events").fetchone()[0]
        if (
            high == self.cursor
            or (initial and self.tail == 0)
            or (version == 4 and not self.session)
        ):
            self.cursor = high
            return [], False
        clauses = ["e.room=:room", "e.expires>:now", "e.seq>:cursor"]
        if self.session:
            clauses.append("""(e.sender=:sid OR EXISTS(
                SELECT 1 FROM inbox WHERE recipient=:sid AND event=e.seq))""")
        else:
            clauses.append("e.room_post=1")
        if self.thread:
            clauses.append("e.thread=:thread")
        if self.peer:
            clauses.append("""EXISTS(SELECT 1 FROM members m WHERE m.room=e.room
                AND (m.name=:peer OR m.id=:peer)
                AND (e.sender=m.id OR EXISTS(
                SELECT 1 FROM inbox WHERE recipient=m.id AND event=e.seq)))""")
        order = "DESC" if initial else "ASC"
        limit = self.tail if initial else PAGE
        rows = db.execute(
            "SELECT e.seq,e.envelope FROM events e WHERE "
            + " AND ".join(clauses)
            + f" ORDER BY e.seq {order} LIMIT :limit",
            dict(
                room=rid,
                now=now,
                cursor=self.cursor or 0,
                sid=self.session,
                thread=self.thread,
                peer=self.peer,
                limit=limit,
            ),
        ).fetchall()
        if initial:
            rows.reverse()
        more = not initial and len(rows) == limit
        self.cursor = rows[-1]["seq"] if more else high
        return [_visible(row) for row in rows], more
