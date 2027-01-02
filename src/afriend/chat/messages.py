"""Ordered event delivery. Membership changes never widen an existing audience."""

import json
from sqlite3 import Row

from . import claims, emblems, parked, selectors
from .common import PAGE, RETENTION, ChatError, Context, Fields, new_id
from .rooms import mark_read, named
from .schema import PEOPLE


def _unavailable() -> ChatError:
    return ChatError("unavailable", "Message or thread unavailable for this session.")


def _event(ctx: Context, mid: str) -> Row:
    row: Row | None = ctx.db.execute(
        """SELECT e.* FROM events e WHERE e.id=? AND e.room=? AND e.expires>?
           AND (e.sender=? OR EXISTS(SELECT 1 FROM inbox WHERE recipient=? AND event=e.seq))""",
        (mid, ctx.room, ctx.now, ctx.session, ctx.session),
    ).fetchone()
    if row is None:
        raise _unavailable()
    return row


def emit(
    ctx: Context,
    recipients: list[str],
    kind: str,
    body: str,
    *,
    request: str | None = None,
    thread: str | None = None,
    parent: str | None = None,
    room_post: bool = False,
    waiting: tuple[str, ...] = (),
    claimed: list[Fields] | None = None,
) -> Fields:
    if (not recipients and not room_post and not waiting) or len(recipients) > PAGE:
        raise ChatError("invalid_target", f"Choose between 1 and {PAGE} recipients.")
    ids = [ctx.session, *recipients]
    marks = ",".join("?" for _ in ids)
    people = ctx.db.execute(
        f"SELECT id,name,emoji FROM {PEOPLE} WHERE room=? AND id IN ({marks})", (ctx.room, *ids)
    ).fetchall()
    names = {row["id"]: row["name"] for row in people}
    emoji = {row["id"]: row["emoji"] for row in people}
    if len(names) != len(ids):
        raise _unavailable()
    message = new_id("m")
    event: Fields = dict(
        schema="afriend.chat.event/1",
        key=ctx.key,
        message=message,
        room=ctx.room,
        thread=thread or message,
        parent=parent,
        request=request,
        kind=kind,
        sender=ctx.session,
        sender_name=names[ctx.session],
        sender_emoji=emoji[ctx.session] or emblems.choose(names[ctx.session]),
        recipients=recipients,
        recipient_names=[names[r] for r in recipients],
        created=ctx.now,
        expires=ctx.now + RETENTION,
        body=body,
        visibility="room" if room_post else "participants",
        effect=ctx.fields.get("effect", "auto"),
        fyi=ctx.fields.get("fyi", False),
        claims=claimed or [],
        # Queued reached an inbox or the room. Parked has no recipient yet.
        delivery="queued" if recipients or room_post else "parked",
        parked=[dict(selector=selector, state="parked") for selector in waiting],
    )
    cur = ctx.db.execute(
        """INSERT INTO events(id,room,sender,thread,parent,
                         request_id,kind,envelope,created,expires,room_post) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (
            message,
            ctx.room,
            ctx.session,
            event["thread"],
            parent,
            request,
            kind,
            json.dumps(event, ensure_ascii=False),
            ctx.now,
            event["expires"],
            room_post,
        ),
    )
    ctx.db.executemany(
        "INSERT INTO inbox(recipient,event) VALUES(?,?)",
        [(sid, cur.lastrowid) for sid in recipients],
    )
    if waiting and cur.lastrowid is not None:
        parked.park(ctx, cur.lastrowid, list(waiting))
    return event


def _send(ctx: Context) -> Fields:
    waiting: list[str] = []
    if ctx.fields.get("broadcast"):
        ids = [
            r[0]
            for r in ctx.db.execute(
                """SELECT id FROM members WHERE room=? AND id<>?
              AND closed IS NULL AND seen>? ORDER BY id LIMIT ?""",
                (ctx.room, ctx.session, ctx.now - RETENTION, PAGE + 1),
            )
        ]
    else:
        ids = []
        for selector in dict.fromkeys(ctx.fields["to"]):
            found = named(ctx, selector)
            if found:
                ids.append(found[0])
            elif selectors.is_address(selector):
                # An ID names one membership for good. Nobody can arrive as it.
                if selector == ctx.session:
                    raise ChatError("self_target", "Choose a peer other than the sending session.")
                raise ChatError(
                    "unavailable", "Peer unavailable in this room. Check the peer list."
                )
            else:
                waiting.append(selector)
        ids = list(dict.fromkeys(ids))
    return emit(
        ctx,
        ids,
        "message",
        ctx.fields["body"],
        room_post=ctx.fields.get("broadcast", False),
        waiting=tuple(waiting),
        claimed=claims.announced(ctx),
    )


def _reply(ctx: Context) -> Fields:
    row = _event(ctx, ctx.fields["message"])
    msg = json.loads(row["envelope"])
    audience = [msg["sender"], *msg["recipients"]]
    live = {
        r[0]
        for r in ctx.db.execute(
            "SELECT id FROM members WHERE room=? AND closed IS NULL AND seen>?",
            (ctx.room, ctx.now - RETENTION),
        )
    }
    recipients = [sid for sid in audience if sid != ctx.session and sid in live]
    if not recipients:
        raise ChatError("unavailable", "No original recipients are available for this reply.")
    return emit(
        ctx,
        recipients,
        "reply",
        ctx.fields["body"],
        parent=msg["message"],
        thread=msg["thread"],
        room_post=bool(row["room_post"]),
        claimed=claims.announced(ctx),
    )


def _page(ctx: Context) -> Fields:
    thread = ctx.fields.get("thread")
    last = 0
    if cursor := ctx.fields.get("cursor"):
        anchor = _event(ctx, cursor)
        if (thread and anchor["thread"] != thread) or (
            not thread and anchor["sender"] == ctx.session
        ):
            raise _unavailable()
        last = anchor["seq"]
    if thread:
        rows = ctx.db.execute(
            """SELECT e.envelope FROM events e WHERE e.room=? AND e.thread=?
            AND e.seq>? AND e.expires>? AND (e.sender=? OR EXISTS(
            SELECT 1 FROM inbox WHERE recipient=? AND event=e.seq)) ORDER BY e.seq LIMIT ?""",
            (ctx.room, thread, last, ctx.now, ctx.session, ctx.session, PAGE + 1),
        ).fetchall()
        if not rows and not last:
            raise _unavailable()
    else:
        rows = ctx.db.execute(
            """SELECT e.envelope FROM inbox i JOIN events e ON i.event=e.seq
          WHERE i.recipient=? AND i.acked IS NULL AND i.event>? AND e.room=? AND e.expires>?
          ORDER BY i.event LIMIT ?""",
            (ctx.session, last, ctx.room, ctx.now, PAGE + 1),
        ).fetchall()
    items = [json.loads(r[0]) for r in rows[:PAGE]]
    mark_read(ctx, items)
    return {"items": items, "next_cursor": items[-1]["message"] if len(rows) > PAGE else None}


def handle(ctx: Context) -> Fields:
    if ctx.op == "send":
        return _send(ctx)
    if ctx.op == "reply":
        return _reply(ctx)
    if ctx.op == "retract":
        return parked.retract(ctx)
    if ctx.op == "ack":
        row = _event(ctx, ctx.fields["message"])
        if not ctx.db.execute(
            "UPDATE inbox SET acked=COALESCE(acked,?) WHERE recipient=? AND event=?",
            (ctx.now, ctx.session, row["seq"]),
        ).rowcount:
            raise _unavailable()
        return {"message": row["id"], "acked": True}
    return _page(ctx)
