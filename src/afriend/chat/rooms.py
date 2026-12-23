"""One session belongs to exactly one room, even when its working directory changes."""

import os
from pathlib import Path
import sqlite3

from .. import gitproc
from ..errors import AfError
from .common import RETENTION, ChatError, Context, Fields, new_id


def scope(cwd: Path, fields: Fields) -> str:
    if "room" in fields:
        return "named:" + str(fields["room"])
    try:
        result = gitproc.run_git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
        path = Path(result.stdout.rstrip("\r\n"))
        if result.returncode == 0 and path.is_absolute() and path.is_dir():
            return "git:" + os.path.normcase(str(path.resolve()))
    except (OSError, AfError):
        pass
    raise ChatError(
        "room_required", "Cannot identify a Git checkout. Join an explicit room with --room NAME."
    )


def _label(key: str) -> str:
    if key.startswith("named:"):
        return key
    path = Path(key[4:])
    return "repo:" + (path.parent.name if path.name == ".git" else path.name)


def _view(row: sqlite3.Row, key: str, now: int) -> Fields:
    status = (
        "left" if row["closed"] is not None else "listening" if row["listening"] > now else "manual"
    )
    return dict(
        session=row["id"],
        room=row["room"],
        scope=_label(key),
        name=row["name"],
        harness=row["harness"],
        requested_delivery=row["delivery"],
        effective_delivery="manual",
        seen=row["seen"],
        availability=status,
        capabilities=["message", "task", "review"],
    )


def join(ctx: Context, key: str) -> Fields:
    ctx.db.execute("INSERT OR IGNORE INTO rooms VALUES(?,?)", (new_id("room"), key))
    room = ctx.db.execute("SELECT id FROM rooms WHERE scope=?", (key,)).fetchone()[0]
    sid = new_id("s")
    ctx.db.execute(
        """INSERT INTO members(id,room,name,harness,delivery,joined,seen)
                       VALUES(?,?,?,?, 'manual',?,?)""",
        (sid, room, ctx.fields["name"], ctx.fields.get("harness", "unknown"), ctx.now, ctx.now),
    )
    return _view(
        ctx.db.execute("SELECT * FROM members WHERE id=?", (sid,)).fetchone(), key, ctx.now
    )


def check_session(db: sqlite3.Connection, sid: str, now: int) -> str:
    row = db.execute(
        "SELECT room FROM members WHERE id=? AND closed IS NULL AND seen>?", (sid, now - RETENTION)
    ).fetchone()
    if row is None:
        raise ChatError(
            "unavailable", "Unknown, closed or expired session. Join again to get a new ID."
        )
    db.execute("UPDATE members SET seen=? WHERE id=? AND seen<?", (now, sid, now))
    return str(row[0])


def handle(ctx: Context) -> Fields:
    key = ctx.db.execute("SELECT scope FROM rooms WHERE id=?", (ctx.room,)).fetchone()[0]
    if ctx.op == "peers":
        rows = ctx.db.execute(
            """SELECT * FROM members WHERE room=? AND id<>? AND closed IS NULL
                             AND seen>? ORDER BY name,id""",
            (ctx.room, ctx.session, ctx.now - RETENTION),
        )
        return {
            "room": ctx.room,
            "scope": _label(key),
            "peers": [_view(row, key, ctx.now) for row in rows],
        }
    if ctx.op == "leave":
        ctx.db.execute("UPDATE members SET closed=? WHERE id=?", (ctx.now, ctx.session))
    return _view(
        ctx.db.execute("SELECT * FROM members WHERE id=?", (ctx.session,)).fetchone(), key, ctx.now
    )


def resolve(ctx: Context, name: str) -> str:
    rows = ctx.db.execute(
        """SELECT id FROM members WHERE room=? AND closed IS NULL AND seen>?
                           AND (name=? OR id=?) LIMIT 2""",
        (ctx.room, ctx.now - RETENTION, name, name),
    ).fetchall()
    if not rows:
        raise ChatError("unavailable", "Peer unavailable in this room. Check the peer list.")
    if len(rows) > 1:
        raise ChatError("ambiguous", "More than one peer has that name. Use the full session ID.")
    if rows[0][0] == ctx.session:
        raise ChatError("self_target", "Choose a peer other than the sending session.")
    return str(rows[0][0])
