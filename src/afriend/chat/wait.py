"""Bounded synchronous waits. Each poll releases the store before sleeping."""

from collections.abc import Callable
from dataclasses import replace
import json
import time

from . import messages, parked, rooms, tasks
from .common import ChatError, Context, Fields

# How long a finished wait keeps trying to clear its own presence.
_CLEANUP_SECONDS = 1.0


def read(ctx: Context) -> Fields:
    if "request" in ctx.fields:
        status = tasks.status(replace(ctx, op="status", fields={"request": ctx.fields["request"]}))
        return {**status, "wait_state": "waiting" if status["state"] in tasks.OPEN else "ready"}
    if "thread" not in ctx.fields:
        # Select before limiting. A previous group reply must not block a
        # listener expecting a new proposal, even beyond the first inbox page.
        sender = ctx.fields.get("sender_filter")
        peer = sender
        if sender is not None:
            # A selector two open peers answer to must not let both satisfy
            # the filter. A sender who has left still matches by name.
            found = rooms.named(ctx, sender)
            peer = found[0] if found else sender
            sender = sender.removeprefix("@")
        kind = ctx.fields.get("kind")
        row = ctx.db.execute(
            """SELECT e.envelope FROM inbox i JOIN events e ON i.event=e.seq
               JOIN members m ON m.id=e.sender
               WHERE i.recipient=? AND i.acked IS NULL AND e.room=? AND e.expires>?
                 AND (? IS NULL OR e.kind=?) AND (? IS NULL OR e.sender=? OR m.name=?)
               ORDER BY i.event LIMIT 1""",
            (ctx.session, ctx.room, ctx.now, kind, kind, sender, peer, sender),
        ).fetchone()
        found_items = [json.loads(row[0])] if row else []
        if row:
            rooms.mark_read(ctx, found_items)
        return dict(
            state="ready" if row else "waiting",
            items=found_items,
            pending=[],
            pending_ids=[],
        )
    tid = ctx.fields["thread"]
    root = messages._event(ctx, tid)
    if root["thread"] != tid:
        raise ChatError("unavailable", "Use the original thread ID.")
    # Replies can arrive out of order. Scope a follow-up to the question the
    # caller most recently sent, even when both questions share a timestamp.
    question = ctx.db.execute(
        """SELECT seq, id, envelope FROM events WHERE room=? AND thread=? AND sender=?
           AND kind='reply' ORDER BY seq DESC LIMIT 1""",
        (ctx.room, tid, ctx.session),
    ).fetchone()
    parent = question["id"] if question else tid
    msg = json.loads((question or root)["envelope"])
    expected = dict(zip(msg["recipients"], msg["recipient_names"], strict=True))
    expected[msg["sender"]] = msg["sender_name"]
    expected.pop(ctx.session, None)
    required = ctx.fields.get("replies", 1)
    # A parked recipient may still arrive and answer.
    arriving = parked.waiting(ctx.db, (question or root)["seq"]) if not question else []
    if required > len(expected) + len(arriving):
        raise ChatError(
            "invalid_target", "Requested more replies than there are peers in this thread."
        )
    # A poll repeats several times a second. Read each responder's first
    # reply and nothing else, however long the thread has grown.
    rows = ctx.db.execute(
        f"""SELECT e.envelope, MIN(e.seq) FROM events e JOIN inbox i ON e.seq=i.event
        WHERE e.room=? AND e.thread=? AND i.recipient=? AND e.kind='reply'
        AND e.expires>? AND e.parent=? AND e.sender IN ({",".join("?" * len(expected))})
        GROUP BY e.sender ORDER BY MIN(e.seq)""",
        (ctx.room, tid, ctx.session, ctx.now, parent, *expected),
    )
    items: Fields = {}
    for row in rows:
        event = json.loads(row[0])
        items[event["sender"]] = event
    if items:
        rooms.mark_read(ctx, list(items.values()))
    return dict(
        state="ready" if len(items) >= required else "waiting",
        items=list(items.values()),
        pending=[n for sid, n in expected.items() if sid not in items] + arriving,
        pending_ids=[sid for sid in expected if sid not in items],
    )


def wait_for(read: Callable[[int, bool], Fields], seconds: int) -> Fields:
    start = time.monotonic()
    deadline = start + seconds
    last: Fields | None = None
    field = "state"
    try:
        while True:
            try:
                result = read(int(time.monotonic() - start), False)
            except ChatError as exc:
                if not exc.retryable or not seconds:
                    raise
            else:
                if seconds and time.monotonic() >= deadline:
                    break
                field = "wait_state" if "wait_state" in result else "state"
                if result[field] == "ready":
                    return result
                last = result
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(0.25, remaining))
            if time.monotonic() >= deadline:
                break
        if last is None:
            raise ChatError("busy", "No snapshot available before the deadline.", retryable=True)
        return {**last, field: "timeout"}
    finally:
        if seconds:
            # Listening is a lease. A failed cleanup expires by itself and
            # must never replace a collected answer or the original error.
            # A busy store usually clears within moments, so try for a
            # bounded time before leaving the lease to expire.
            give_up = time.monotonic() + _CLEANUP_SECONDS
            while True:
                try:
                    read(0, True)
                except ChatError as exc:
                    if exc.retryable and time.monotonic() < give_up:
                        time.sleep(0.05)
                        continue
                break
