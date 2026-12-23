"""Bounded synchronous waits. Each poll releases the store before sleeping."""

from collections.abc import Callable
from dataclasses import replace
import json
import time

from . import messages, tasks
from .common import ChatError, Context, Fields


def read(ctx: Context) -> Fields:
    if "request" in ctx.fields:
        status = tasks.status(replace(ctx, op="status", fields={"request": ctx.fields["request"]}))
        return {**status, "wait_state": "waiting" if status["state"] in tasks.OPEN else "ready"}
    if "thread" not in ctx.fields:
        # Select before limiting. A previous group reply must not block a
        # listener expecting a new proposal, even beyond the first inbox page.
        sender = ctx.fields.get("sender_filter")
        kind = ctx.fields.get("kind")
        row = ctx.db.execute(
            """SELECT e.envelope FROM inbox i JOIN events e ON i.event=e.seq
               JOIN members m ON m.id=e.sender
               WHERE i.recipient=? AND i.acked IS NULL AND e.room=? AND e.expires>?
                 AND (? IS NULL OR e.kind=?) AND (? IS NULL OR e.sender=? OR m.name=?)
               ORDER BY i.event LIMIT 1""",
            (ctx.session, ctx.room, ctx.now, kind, kind, sender, sender, sender),
        ).fetchone()
        return dict(
            state="ready" if row else "waiting",
            items=[json.loads(row[0])] if row else [],
            pending=[],
            pending_ids=[],
        )
    tid = ctx.fields["thread"]
    root = messages._event(ctx, tid)
    if root["thread"] != tid:
        raise ChatError("unavailable", "Use the original thread ID.")
    # Keep one response per member, even if a single peer sends many messages.
    rows = ctx.db.execute(
        """SELECT e.envelope FROM events e JOIN inbox i ON e.seq=i.event
        WHERE e.room=? AND e.thread=? AND i.recipient=? AND e.kind='reply'
        AND e.expires>? ORDER BY e.seq""",
        (ctx.room, tid, ctx.session, ctx.now),
    )

    msg = json.loads(root["envelope"])
    expected = dict(zip(msg["recipients"], msg["recipient_names"], strict=True))
    expected[msg["sender"]] = msg["sender_name"]
    expected.pop(ctx.session, None)
    required = ctx.fields.get("replies", 1)
    if required > len(expected):
        raise ChatError(
            "invalid_target", "Requested more replies than there are peers in this thread."
        )
    items: Fields = {}
    for row in rows:
        event = json.loads(row[0])
        if event["sender"] in expected:
            items.setdefault(event["sender"], event)
        if len(items) == len(expected):
            break
    return dict(
        state="ready" if len(items) >= required else "waiting",
        items=list(items.values()),
        pending=[n for sid, n in expected.items() if sid not in items],
        pending_ids=[sid for sid in expected if sid not in items],
    )


def wait_for(read: Callable[[int, bool], Fields], seconds: int) -> Fields:
    start = time.monotonic()
    try:
        while True:
            result = read(int(time.monotonic() - start), False)
            field = "wait_state" if "wait_state" in result else "state"
            if result[field] == "ready":
                return result
            remaining = start + seconds - time.monotonic()
            if remaining <= 0:
                return {**result, field: "timeout"}
            time.sleep(min(0.25, remaining))
    finally:
        if seconds:
            read(0, True)
