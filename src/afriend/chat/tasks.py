"""Private, explicitly accepted work requests inside one chat transaction."""

from sqlite3 import Row

from .common import ChatError, Context, Fields, new_id
from .messages import emit
from .rooms import resolve

SCHEMA = (
    """CREATE TABLE requests(
        id TEXT PRIMARY KEY, room TEXT NOT NULL REFERENCES rooms(id),
        sender TEXT NOT NULL REFERENCES members(id),
        recipient TEXT NOT NULL REFERENCES members(id),
        kind TEXT NOT NULL, thread TEXT NOT NULL UNIQUE,
        state TEXT NOT NULL, predecessor TEXT,
        deadline INTEGER NOT NULL, version INTEGER NOT NULL,
        accepted INTEGER, detail TEXT, late TEXT)""",
    "CREATE INDEX outstanding ON requests(sender, state, deadline)",
)

OPEN = ("pending", "active", "stop_requested")


def check_capacity(ctx: Context, count: int) -> None:
    (active,) = ctx.db.execute(
        """SELECT COUNT(*) FROM requests WHERE sender=? AND deadline>?
           AND state IN ('pending','active','stop_requested')""",
        (ctx.session, ctx.now),
    ).fetchone()
    if active + count > 32:
        raise ChatError("request_limit", "A sender can have at most 32 open requests.")


def create(ctx: Context, recipient: str, kind: str, body: str) -> Fields:
    rid = new_id("req")
    event = emit(ctx, [recipient], kind, body, request=rid)
    ctx.db.execute(
        """INSERT INTO requests(id,room,sender,recipient,kind,thread,state,
                                predecessor,deadline,version)
           VALUES(?,?,?,?,?,?,'pending',?,?,1)""",
        (
            rid,
            ctx.room,
            ctx.session,
            recipient,
            kind,
            event["thread"],
            ctx.fields.get("predecessor"),
            ctx.now + ctx.fields.get("deadline", 86400),
        ),
    )
    return request_view(lookup(ctx, rid))


def _offer(ctx: Context) -> Fields:
    names = ctx.fields["to"]
    if len(names) != 1:
        raise ChatError("invalid_target", "A work offer requires one recipient.")
    previous = ctx.fields.get("predecessor")
    warn = False
    if previous:
        row = lookup(ctx, previous)
        if row["sender"] != ctx.session or row["kind"] != "offer":
            raise ChatError("unavailable", "No such work offer from this session.")
        warn = row["state"] in OPEN or (
            row["state"] == "expired" and row["accepted"] is not None and not row["late"]
        )
    check_capacity(ctx, 1)
    result = create(ctx, resolve(ctx, names[0]), "offer", ctx.fields["body"])
    if warn:
        result["warning"] = "The previous worker may still be active. A stop is unconfirmed."
    return result


def lookup(ctx: Context, rid: str) -> Row:
    row: Row | None = ctx.db.execute(
        """SELECT * FROM requests WHERE id=? AND room=? AND (sender=? OR recipient=?)""",
        (rid, ctx.room, ctx.session, ctx.session),
    ).fetchone()
    if row is None:
        raise ChatError("unavailable", "No such request for this session.")
    if row["state"] in OPEN and row["deadline"] <= ctx.now:
        _update(ctx, row, "expired")
        return lookup(ctx, rid)
    return row


def request_view(row: Row) -> Fields:
    result = dict(row)
    result["request"] = result.pop("id")
    return result


def status(ctx: Context) -> Fields:
    row = lookup(ctx, ctx.fields["request"])
    result = request_view(row)
    if row["kind"] == "review":
        from .reviews import metadata

        result.update(metadata(ctx, row["id"]))
    return result


def _update(ctx: Context, row: Row, state: str, late: str | None = None) -> None:
    # A late report can annotate expiry once. It cannot change the terminal state.
    accepted = ctx.now if ctx.op == "accept" and state == "active" else row["accepted"]
    detail = ctx.fields.get("body") if ctx.op in ("progress", "fail", "complete") else None
    changed = ctx.db.execute(
        """UPDATE requests SET state=?,version=version+1,accepted=?,detail=?,late=?
           WHERE id=? AND room=? AND sender=? AND recipient=? AND state=? AND version=?
             AND ((deadline>? AND ?!='expired') OR (deadline<=? AND ?='expired'))
             AND late IS NULL""",
        (
            state,
            accepted,
            detail if state != "expired" or late else None,
            late,
            row["id"],
            ctx.room,
            row["sender"],
            row["recipient"],
            row["state"],
            row["version"],
            ctx.now,
            state,
            ctx.now,
            state,
        ),
    )
    if changed.rowcount != 1:
        raise ChatError("conflict", "This request has already changed.")


def _next_state(ctx: Context, row: Row) -> str:
    state = row["state"]
    if row["sender"] == ctx.session:
        if ctx.op == "cancel" and state in ("pending", "active"):
            return "cancelled" if state == "pending" else "stop_requested"
        raise ChatError("conflict", "A requester can only cancel pending or active work.")
    if state == "pending" and ctx.op in ("accept", "decline"):
        return "active" if ctx.op == "accept" else "declined"
    if state == "stop_requested" and ctx.op == "cancel":
        return "cancelled"
    if state == "active" and ctx.op == "progress":
        return "active"
    if row["accepted"] is not None and (state in ("active", "stop_requested", "expired")):
        completion = "submit" if row["kind"] == "review" else "complete"
        if ctx.op in (completion, "fail"):
            return "failed" if ctx.op == "fail" else "complete"
    raise ChatError("conflict", "This action is unavailable for the request's kind or state.")


def transition(ctx: Context, row: Row) -> Fields:
    state = _next_state(ctx, row)
    late = row["state"] == "expired"
    _update(ctx, row, "expired" if late else state, state if late else None)
    other = row["recipient"] if row["sender"] == ctx.session else row["sender"]
    # Review JSON belongs in the private report, never in the message stream.
    body = ctx.fields["body"] if ctx.op in ("progress", "complete", "fail") else state
    kind = f"late_{ctx.op}" if late else ctx.op
    emit(ctx, [other], kind, body, request=row["id"], thread=row["thread"])
    return request_view(lookup(ctx, row["id"]))


def handle(ctx: Context) -> Fields:
    if ctx.op == "offer":
        return _offer(ctx)
    if ctx.op == "status":
        return status(ctx)
    return transition(ctx, lookup(ctx, ctx.fields["request"]))
