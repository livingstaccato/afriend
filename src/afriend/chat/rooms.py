"""One session belongs to exactly one room, even when its working directory changes."""

import hashlib
import os
from pathlib import Path
import re
import secrets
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


def label(key: str) -> str:
    if key.startswith("named:"):
        return key
    path = Path(key[4:])
    return "repo:" + (path.parent.name if path.name == ".git" else path.name)


def connected(row: sqlite3.Row, now: int) -> bool:
    columns = row.keys()
    return "lease" in columns and row["lease"] > now and row["closed"] is None


def availability(row: sqlite3.Row, now: int) -> str:
    if connected(row, now) or row["listening"] > now:
        return "listening"
    return "away" if row["seen"] <= now - 86400 else "manual"


def identity(row: sqlite3.Row) -> Fields:
    info = dict(name=row["name"], harness=row["harness"])
    columns = row.keys()
    for key in ("nickname", "role", "model"):
        if key in columns and row[key]:
            info[key] = row[key]
    return info


def _view(row: sqlite3.Row, key: str, now: int) -> Fields:
    """A member as its peers may see it. Never add the session ID here."""
    return dict(
        id=row["id"],
        room=row["room"],
        scope=label(key),
        **identity(row),
        requested_delivery=row["delivery"],
        effective_delivery="live" if connected(row, now) else "manual",
        connected=connected(row, now),
        delivery_reason=dict(row).get("delivery_error")
        or ("listener offline" if row["delivery"] == "live" and not connected(row, now) else None),
        seen=row["seen"],
        availability="left" if row["closed"] is not None else availability(row, now),
        capabilities=["message", "task", "review"],
    )


_NAMES = (
    "Aster",
    "Birch",
    "Cedar",
    "Clover",
    "Dune",
    "Ember",
    "Fern",
    "Finch",
    "Hazel",
    "Iris",
    "Jade",
    "Juniper",
    "Kite",
    "Lark",
    "Maple",
    "Moss",
    "Olive",
    "Otter",
    "Pearl",
    "Pip",
    "Robin",
    "Sage",
    "Willow",
    "Wren",
)


def _unused(taken: set[str]) -> str:
    available = [name for name in _NAMES if name not in taken]
    if available:
        return secrets.choice(available)
    base = secrets.choice(_NAMES)
    index = 2
    while f"{base}-{index}" in taken:
        index += 1
    return f"{base}-{index}"


def host_key(host: str, conversation: str) -> str:
    return hashlib.sha256(f"{host}:{conversation}".encode()).hexdigest()


def bound_session(db: sqlite3.Connection, binding: str, now: int) -> str | None:
    db.execute(
        "UPDATE members SET binding=NULL WHERE binding=? AND (closed IS NOT NULL OR seen<=?)",
        (binding, now - RETENTION),
    )
    row = db.execute("SELECT handle FROM members WHERE binding=?", (binding,)).fetchone()
    return str(row[0]) if row else None


def join(ctx: Context, key: str, binding: str | None = None) -> Fields:
    if binding:
        existing = bound_session(ctx.db, binding, ctx.now)
        if existing:
            sid, room = check_session(ctx.db, existing, ctx.now)
            current = member(ctx, sid, key)
            if ctx.db.execute("SELECT scope FROM rooms WHERE id=?", (room,)).fetchone()[
                0
            ] != key or any(current.get(k) != v for k, v in ctx.fields.items() if k != "room"):
                raise ChatError(
                    "already_joined", "Use checkin, or leave before changing rooms or names."
                )
            return current
    ctx.db.execute("INSERT OR IGNORE INTO rooms VALUES(?,?)", (new_id("room"), key))
    room = ctx.db.execute("SELECT id FROM rooms WHERE scope=?", (key,)).fetchone()[0]
    sid = new_id("p")
    rows = ctx.db.execute("SELECT name,nickname FROM members WHERE room=?", (room,))
    taken = {value for row in rows for value in row if value}
    name = ctx.fields.get("name") or _unused(taken)
    nickname = _unused(taken) if name in taken else None
    ctx.db.execute(
        """INSERT INTO members(id,handle,room,name,harness,delivery,joined,seen,role,model,nickname,binding)
                       VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            sid,
            new_id("s"),
            room,
            name,
            ctx.fields.get("harness", "unknown"),
            ctx.fields.get("delivery", "manual"),
            ctx.now,
            ctx.now,
            ctx.fields.get("role"),
            ctx.fields.get("model"),
            nickname,
            binding,
        ),
    )
    return member(ctx, sid, key)


def member(ctx: Context, sid: str, key: str) -> Fields:
    """A member as it sees itself, with the session ID it acts with."""
    row = ctx.db.execute("SELECT * FROM members WHERE id=?", (sid,)).fetchone()
    return dict(session=row["handle"], **_view(row, key, ctx.now))


def check_session(db: sqlite3.Connection, handle: str, now: int) -> tuple[str, str]:
    """The member a private session ID acts as, and its room."""
    row = db.execute(
        "SELECT id,room FROM members WHERE handle=? AND closed IS NULL AND seen>?",
        (handle, now - RETENTION),
    ).fetchone()
    if row is None:
        raise ChatError(
            "unavailable", "Unknown, closed or expired session. Join again to get a new ID."
        )
    db.execute("UPDATE members SET seen=? WHERE id=? AND seen<?", (now, row["id"], now))
    return str(row["id"]), str(row["room"])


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
            "scope": label(key),
            "peers": [_view(row, key, ctx.now) for row in rows],
        }
    if ctx.op in {"unlisten", "leave"}:
        ctx.db.execute(
            "UPDATE members SET listener=NULL,lease=0,delivery='manual',delivery_error=NULL WHERE id=?",
            (ctx.session,),
        )
    if ctx.op == "leave":
        ctx.db.execute(
            "UPDATE members SET closed=?,binding=NULL WHERE id=?", (ctx.now, ctx.session)
        )
    return member(ctx, ctx.session, key)


def named(ctx: Context, name: str) -> list[str]:
    """Open peers answering to a name or ID. Refuses a name two of them share."""
    if re.fullmatch(r"s_[a-f0-9]{32}", name):
        raise ChatError(
            "private_id",
            "A session ID is private to its own conversation. Use the peer's name or its p_ ID from chat peers.",
        )
    rows = ctx.db.execute(
        """SELECT id FROM members WHERE room=? AND closed IS NULL AND seen>?
                           AND (name=? OR id=?) LIMIT 2""",
        (ctx.room, ctx.now - RETENTION, name, name),
    ).fetchall()
    if len(rows) > 1:
        raise ChatError(
            "ambiguous", "More than one peer has that name. Use its ID from chat peers."
        )
    return [str(row[0]) for row in rows]


def resolve(ctx: Context, name: str) -> str:
    rows = named(ctx, name)
    if not rows:
        raise ChatError("unavailable", "Peer unavailable in this room. Check the peer list.")
    if rows[0] == ctx.session:
        raise ChatError("self_target", "Choose a peer other than the sending session.")
    return rows[0]
