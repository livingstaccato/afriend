"""Read-only, room-scoped snapshots and bounded catch-up for chat observers."""

from dataclasses import dataclass
import json
from pathlib import Path
import sqlite3
import time
from typing import Protocol

from . import rooms, selectors
from .common import PAGE, RETENTION, ChatError, Fields
from .schema import PEOPLE, VERSION
from .store import snapshot
from .validation import validate


@dataclass(frozen=True)
class Batch:
    scope: str
    peers: list[Fields]
    items: list[Fields]
    more: bool = False


class Feed(Protocol):
    session: str | None

    def poll(self) -> Batch: ...


def _visible(row: sqlite3.Row, directory: dict[str, Fields]) -> Fields:
    # Never include session handles, retry keys or hidden sequence numbers in a stream.
    event = json.loads(row["envelope"])
    item = {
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
        "category": "peer_review"
        if row["reviewer"]
        else "handoff"
        if row["request_kind"]
        else "chat",
        "effect": event.get("effect", "auto"),
        "visibility": event.get("visibility", "participants"),
    }

    def person(sid: str, name: str) -> Fields:
        info = directory.get(sid, {"name": name, "harness": "unknown"})
        if sid == row["reviewer"]:
            return {**info, "role": row["lens"]}
        return info

    if "sender" in event:
        item["sender_info"] = person(event["sender"], event["sender_name"])
        item["recipient_info"] = [
            person(sid, name)
            for sid, name in zip(event["recipients"], event["recipient_names"], strict=True)
        ]
    return item


class Watch:
    def __init__(self, home: Path, cwd: Path, session: str | None, fields: Fields) -> None:
        validate("watch", session, fields, observer=True)
        if not home.is_absolute():
            raise ChatError("storage", "Chat requires an absolute state directory.")
        self.home = home
        self.session = session
        self.member: str | None = None
        self.key = "" if session else rooms.scope(cwd, fields)
        self.thread = fields.get("thread")
        self.peer = fields.get("peer")
        self.tail = fields.get("tail", 20)
        self.cursor: int | None = None
        self.reached: set[int] = set()
        self.room_id: str | None = None

    def _empty(self, *, missing_store: bool = False) -> Batch:
        if self.session and not (missing_store and self.room_id):
            raise ChatError("unavailable", "Unknown, closed or expired session.")
        if self.room_id is not None:
            raise ChatError("disconnected", "Room unavailable. Reconnecting…", retryable=True)
        self.cursor = 0
        return Batch(rooms.label(self.key), [], [])

    def poll(self, *, now: int | None = None) -> Batch:
        """Read one consistent page. Release the database before output or sleeping."""
        with snapshot(self.home) as db:
            if db is None:
                return self._empty(missing_store=True)
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version == 0:
                return self._empty(missing_store=True)
            if version != VERSION:
                raise ChatError(
                    "unsupported_schema", "This chat store requires a different version of afriend."
                )
            if now is None:
                now = int(time.time())
            if self.session:
                room = db.execute(
                    """SELECT r.id,r.scope,m.id AS member FROM rooms r JOIN members m
                           ON r.id=m.room WHERE m.handle=? AND m.closed IS NULL AND m.seen>?""",
                    (self.session, now - RETENTION),
                ).fetchone()
            else:
                room = db.execute(
                    "SELECT id,scope FROM rooms WHERE scope=?", (self.key,)
                ).fetchone()
            if room is None:
                return self._empty()
            if self.session:
                self.member = room["member"]
            rid = room["id"]
            if self.room_id and rid != self.room_id:
                self.cursor = 0
            self.room_id = rid
            peers = [
                dict(
                    **rooms.identity(row),
                    availability=rooms.availability(row, now),
                )
                for row in db.execute(
                    f"""SELECT * FROM {PEOPLE} WHERE
                       room=? AND closed IS NULL AND seen>? ORDER BY name,id""",
                    (rid, now - RETENTION),
                )
            ]
            items, more = self._events(db, rid, now)
            return Batch(rooms.label(room["scope"]), peers, items, more)

    def _late(self, db: sqlite3.Connection) -> list[int]:
        """Parked messages that reached this session since the last poll.

        They were sent before the cursor passed them, so it would skip them.
        """
        if not self.session:
            return []
        reached = {
            int(row[0])
            for row in db.execute(
                "SELECT event FROM parked WHERE peer=? AND state='bound'", (self.member,)
            )
        }
        fresh = [] if self.cursor is None else sorted(reached - self.reached)
        self.reached = reached
        return [seq for seq in fresh if seq <= (self.cursor or 0)]

    def _events(self, db: sqlite3.Connection, rid: str, now: int) -> tuple[list[Fields], bool]:
        initial = self.cursor is None
        high = db.execute("SELECT COALESCE(MAX(seq),0) FROM events").fetchone()[0]
        late = self._late(db)
        if (high == self.cursor and not late) or (initial and self.tail == 0):
            self.cursor = high
            return [], False
        # Sequence numbers are ours, so they are safe to place in the query.
        after = (
            f"(e.seq>:cursor OR e.seq IN ({','.join(map(str, late))}))" if late else "e.seq>:cursor"
        )
        clauses = ["e.room=:room", "e.expires>:now", after]
        if self.session:
            clauses.append("""(e.sender=:sid OR EXISTS(
                SELECT 1 FROM inbox WHERE recipient=:sid AND event=e.seq))""")
        else:
            clauses.append("e.room_post=1")
        if self.thread:
            clauses.append("e.thread=:thread")
        if self.peer:
            # IDs are ours, generated as p_ and hex digits.
            ids = ",".join(f"'{i}'" for i in selectors.ever_matching(db, rid, self.peer))
            clauses.append(f"""(e.sender IN ({ids}) OR EXISTS(
                SELECT 1 FROM inbox WHERE recipient IN ({ids}) AND event=e.seq))""")
        order = "DESC" if initial else "ASC"
        limit = self.tail if initial else PAGE
        rows = db.execute(
            """SELECT e.seq,e.envelope,r.lens,r.reviewer,q.kind AS request_kind FROM events e
            LEFT JOIN requests q ON q.thread=e.thread AND q.room=e.room
            LEFT JOIN reviews r ON r.request_id=q.id WHERE """
            + " AND ".join(clauses)
            + f" ORDER BY e.seq {order} LIMIT :limit",
            dict(
                room=rid,
                now=now,
                cursor=self.cursor or 0,
                sid=self.member,
                thread=self.thread,
                limit=limit,
            ),
        ).fetchall()
        if initial:
            rows.reverse()
        more = not initial and len(rows) == limit
        self.cursor = rows[-1]["seq"] if more else high
        directory = {}
        if rows:
            directory = {
                row["id"]: rooms.identity(row)
                for row in db.execute(f"SELECT * FROM {PEOPLE} WHERE room=?", (rid,))
            }
        return [_visible(row, directory) for row in rows], more
