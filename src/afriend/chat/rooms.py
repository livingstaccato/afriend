"""One session belongs to exactly one room, even when its working directory changes."""

import hashlib
import os
from pathlib import Path
import sqlite3

from .. import gitproc
from ..errors import AfError
from . import emblems, names, selectors
from .common import NOTICE_HOSTS, RETENTION, ChatError, Context, Fields, new_id, span
from .schema import PEOPLE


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


def place(cwd: Path) -> str | None:
    """The worktree and branch a conversation works in, as `worktree@branch`."""
    try:
        top = gitproc.run_git(cwd, "rev-parse", "--show-toplevel")
        if top.returncode != 0 or not top.stdout.strip():
            return None
        worktree = Path(top.stdout.rstrip("\r\n")).name
        branch = gitproc.run_git(cwd, "symbolic-ref", "--quiet", "--short", "HEAD")
    except (OSError, AfError):
        return None
    name = branch.stdout.strip() if branch.returncode == 0 else ""
    text = f"{worktree}@{name}" if name else worktree
    return text[:128] if text.isprintable() else None


def identity(row: sqlite3.Row) -> Fields:
    emoji = row["emoji"] or emblems.choose(row["name"])
    info = dict(name=row["name"], emoji=emoji, harness=row["harness"])
    for key in ("nickname", "role", "model", "task"):
        if row[key]:
            info[key] = row[key]
    return info


def display_name(info: Fields) -> str:
    """How a peer is always shown: `🎶 lark · codex · <task>`. Any word selects it."""
    name = str(info["name"])
    parts = [f"{info.get('emoji') or emblems.choose(name)} {name}"]
    if info.get("harness") not in (None, "unknown", info["name"]):
        parts.append(str(info["harness"]))
    if info.get("task"):
        parts.append(str(info["task"]))
    return " · ".join(parts)


def _view(row: sqlite3.Row, key: str, now: int) -> Fields:
    """A member as its peers may see it. Never add the session ID here."""
    info = identity(row)
    view = dict(
        id=row["id"],
        room=row["room"],
        scope=label(key),
        **info,
        display=display_name(info),
        harness_source=row["harness_source"],
        requested_delivery=row["delivery"],
        effective_delivery="live" if connected(row, now) else "manual",
        connected=connected(row, now),
        delivery_reason=row["delivery_error"]
        or ("listener offline" if row["delivery"] == "live" and not connected(row, now) else None),
        joined=row["joined"],
        seen=row["seen"],
        availability="left" if row["closed"] is not None else availability(row, now),
        capabilities=["message", "task", "review"],
    )
    if row["place"]:
        view["where"] = row["place"]
    if row["detected"] and row["detected"] != row["harness"]:
        # The conversation said one host and its environment showed another.
        view["harness_mismatch"] = True
        view["detected_harness"] = row["detected"]
    return view


def host_key(host: str, conversation: str) -> str:
    return hashlib.sha256(f"{host}:{conversation}".encode()).hexdigest()


def bound_session(db: sqlite3.Connection, binding: str, now: int) -> str | None:
    db.execute(
        "UPDATE members SET binding=NULL WHERE binding=? AND (closed IS NOT NULL OR seen<=?)",
        (binding, now - RETENTION),
    )
    row = db.execute("SELECT handle FROM members WHERE binding=?", (binding,)).fetchone()
    return str(row[0]) if row else None


def _taken(db: sqlite3.Connection, room: str, now: int, apart_from: str = "") -> set[str]:
    rows = db.execute(
        """SELECT name,nickname FROM members
           WHERE room=? AND closed IS NULL AND seen>? AND id<>?""",
        (room, now - RETENTION, apart_from),
    )
    return {str(value).casefold() for row in rows for value in row if value}


def _harness(ctx: Context) -> tuple[str, str]:
    declared, detected = ctx.fields.get("harness"), ctx.host
    if declared and declared != detected:
        return declared, "declared"
    return (detected, "detected") if detected else ("unknown", "unknown")


def _check_delivery(delivery: str, harness: str) -> None:
    if delivery == "live" and harness not in NOTICE_HOSTS:
        raise ChatError(
            "unsupported_delivery",
            "Live delivery requires a supported chat host and a listener. Otherwise use manual.",
        )


def _wear(ctx: Context, sid: str, room: str, name: str) -> None:
    """Keep the emoji this member chose, or give it one that fits its name."""
    chosen = ctx.fields.get("emoji")
    held = ctx.db.execute("SELECT chosen FROM emblems WHERE member=?", (sid,)).fetchone()
    if chosen is None and held is not None and held["chosen"]:
        return
    worn = {
        str(row["emoji"] or emblems.choose(row["name"]))
        for row in ctx.db.execute(
            f"""SELECT name,emoji FROM {PEOPLE}
                WHERE room=? AND closed IS NULL AND seen>? AND id<>?""",
            (room, ctx.now - RETENTION, sid),
        )
    }
    ctx.db.execute(
        "INSERT OR REPLACE INTO emblems VALUES(?,?,?)",
        (sid, chosen or emblems.choose(name, worn), chosen is not None),
    )


def _restate(ctx: Context, sid: str) -> None:
    """Apply what an explicit join chose to the membership this conversation has."""
    row = ctx.db.execute(f"SELECT * FROM {PEOPLE} WHERE id=?", (sid,)).fetchone()
    harness, source = (row["harness"], row["harness_source"])
    if "harness" in ctx.fields:
        harness, source = _harness(ctx)
    _check_delivery(ctx.fields.get("delivery", row["delivery"]), harness)
    name, nickname = row["name"], row["nickname"]
    if "name" in ctx.fields and ctx.fields["name"] != name:
        name = ctx.fields["name"]
        taken = _taken(ctx.db, row["room"], ctx.now, sid)
        nickname = names.pick(names.pool(), taken, None) if name.casefold() in taken else None
    ctx.db.execute(
        """UPDATE members SET name=?,nickname=?,harness=?,harness_source=?,role=?,model=?,
           task=?,delivery=?,place=? WHERE id=?""",
        (
            name,
            nickname,
            harness,
            source,
            ctx.fields.get("role", row["role"]),
            ctx.fields.get("model", row["model"]),
            ctx.fields.get("task", row["task"]),
            ctx.fields.get("delivery", row["delivery"]),
            ctx.place or row["place"],
            sid,
        ),
    )
    if name != row["name"] or "emoji" in ctx.fields or not row["emoji"]:
        _wear(ctx, sid, row["room"], name)


def join(ctx: Context, key: str) -> Fields:
    """Join the room at `key`, or restate the membership this conversation has."""
    if ctx.binding:
        existing = bound_session(ctx.db, ctx.binding, ctx.now)
        if existing:
            sid, room = check_session(ctx.db, existing, ctx.now)
            held = ctx.db.execute("SELECT scope FROM rooms WHERE id=?", (room,)).fetchone()[0]
            if "room" in ctx.fields and held != key:
                raise ChatError(
                    "already_joined",
                    "Already in another room. Run leave before joining a different one.",
                )
            _restate(ctx, sid)
            return member(ctx, sid, held)
    ctx.db.execute("INSERT OR IGNORE INTO rooms VALUES(?,?)", (new_id("room"), key))
    room = ctx.db.execute("SELECT id FROM rooms WHERE scope=?", (key,)).fetchone()[0]
    sid = new_id("p")
    taken = _taken(ctx.db, room, ctx.now)
    words = names.pool()
    # The same conversation draws the same word in the same room every time.
    seed = f"{ctx.binding}:{room}" if ctx.binding else None
    name = ctx.fields.get("name") or names.pick(words, taken, seed)
    nickname = names.pick(words, taken, None) if name.casefold() in taken else None
    harness, source = _harness(ctx)
    delivery = ctx.fields.get("delivery", "manual")
    _check_delivery(delivery, harness)
    ctx.db.execute(
        """INSERT INTO members(id,handle,room,name,nickname,harness,harness_source,detected,
                               role,model,task,place,delivery,joined,seen,binding)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            sid,
            new_id("s"),
            room,
            name,
            nickname,
            harness,
            source,
            ctx.host,
            ctx.fields.get("role"),
            ctx.fields.get("model"),
            ctx.fields.get("task"),
            ctx.place,
            delivery,
            ctx.now,
            ctx.now,
            ctx.binding,
        ),
    )
    _wear(ctx, sid, room, name)
    return member(ctx, sid, key)


def member(ctx: Context, sid: str, key: str) -> Fields:
    """A member as it sees itself, with the session ID it acts with."""
    row = ctx.db.execute(f"SELECT * FROM {PEOPLE} WHERE id=?", (sid,)).fetchone()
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


def _open(ctx: Context, *, with_self: bool) -> list[sqlite3.Row]:
    rows: list[sqlite3.Row] = ctx.db.execute(
        f"""SELECT * FROM {PEOPLE} WHERE room=? AND closed IS NULL AND seen>?
           ORDER BY name,id""",
        (ctx.room, ctx.now - RETENTION),
    ).fetchall()
    return [row for row in rows if with_self or row["id"] != ctx.session]


def _mail(ctx: Context, row: sqlite3.Row) -> Fields:
    """How a member's inbox stands, so a sender can tell nobody is reading it."""
    unread, oldest = ctx.db.execute(
        """SELECT COUNT(*),MIN(e.created) FROM inbox i JOIN events e ON i.event=e.seq
           WHERE i.recipient=? AND i.acked IS NULL AND e.expires>?""",
        (row["id"], ctx.now),
    ).fetchone()
    parts = [f"{unread} unread" if unread else "nothing unread"]
    if unread and (age := span(ctx.now - oldest)):
        parts.append(f"oldest {age}")
    last = row["last_read"]
    if last is None:
        parts.append("never read")
    else:
        age = span(ctx.now - last)
        parts.append(f"last read {age} ago" if age else "last read just now")
    return dict(unread=unread, oldest_unread=oldest, last_read=last, mail_status=", ".join(parts))


def mark_read(ctx: Context, items: list[Fields]) -> None:
    """Record that this member was shown its messages, and which."""
    ctx.db.execute(
        "UPDATE members SET last_read=? WHERE id=? AND COALESCE(last_read,0)<?",
        (ctx.now, ctx.session, ctx.now),
    )
    ctx.db.executemany(
        """INSERT OR IGNORE INTO marks SELECT i.recipient,i.event,'read',?
           FROM inbox i JOIN events e ON e.seq=i.event WHERE i.recipient=? AND e.id=?""",
        [(ctx.now, ctx.session, item["message"]) for item in items],
    )


def standing(ctx: Context, recipients: list[str]) -> list[Fields]:
    """How each recipient's inbox stands, in the order given."""
    found = []
    for sid in recipients:
        row = ctx.db.execute(f"SELECT * FROM {PEOPLE} WHERE id=?", (sid,)).fetchone()
        if row is not None:
            found.append(dict(id=sid, display=display_name(identity(row)), **_mail(ctx, row)))
    return found


def handle(ctx: Context) -> Fields:
    key = ctx.db.execute("SELECT scope FROM rooms WHERE id=?", (ctx.room,)).fetchone()[0]
    if ctx.op == "peers":
        roster: Fields = {
            "room": ctx.room,
            "scope": label(key),
            "peers": [
                dict(_view(row, key, ctx.now), **_mail(ctx, row))
                for row in _open(ctx, with_self=False)
            ],
        }
        if "match" in ctx.fields:
            found = selectors.matching(ctx.db, ctx.room, ctx.now, ctx.fields["match"], ctx.session)
            roster["match"] = ctx.fields["match"]
            roster["matched"] = [dict(_view(row, key, ctx.now), **_mail(ctx, row)) for row in found]
        return roster
    if ctx.op == "who":
        return {
            "room": ctx.room,
            "scope": label(key),
            "members": [
                dict(
                    _view(row, key, ctx.now),
                    you=row["id"] == ctx.session,
                    **_mail(ctx, row),
                )
                for row in _open(ctx, with_self=True)
            ],
        }
    if ctx.op == "checkin":
        ctx.db.execute(
            "UPDATE members SET place=COALESCE(?,place) WHERE id=?", (ctx.place, ctx.session)
        )
    if ctx.op in {"unlisten", "leave"}:
        ctx.db.execute(
            "UPDATE members SET listener=NULL,lease=0,delivery='manual',delivery_error=NULL WHERE id=?",
            (ctx.session,),
        )
    if ctx.op == "leave":
        ctx.db.execute(
            "UPDATE members SET closed=?,binding=NULL WHERE id=?", (ctx.now, ctx.session)
        )
        if ctx.binding:
            from . import lobby

            lobby.dismiss(ctx.db, ctx.binding, ctx.now)
    return member(ctx, ctx.session, key)


def named(ctx: Context, selector: str) -> list[str]:
    """Open peers answering to a selector. Refuses one that two of them share."""
    rows = selectors.matching(ctx.db, ctx.room, ctx.now, selector, ctx.session)
    if len(rows) > 1:
        raise selectors.ambiguous(ctx.db, selector, rows, ctx.now)
    return [str(row["id"]) for row in rows]


def resolve(ctx: Context, selector: str) -> str:
    """The one open peer a selector names. Never the sender, never a guess."""
    rows = named(ctx, selector)
    if not rows:
        if selectors.names_self(ctx.db, ctx.session, selector):
            raise ChatError("self_target", "Choose a peer other than the sending session.")
        raise ChatError("unavailable", "Peer unavailable in this room. Check the peer list.")
    return rows[0]
