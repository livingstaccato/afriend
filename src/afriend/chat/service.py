"""Chat operations for the CLI and future host integrations."""

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import time
from typing import Protocol

from . import messages, rooms, wait
from .common import RETENTION, ChatError, Context, Fields, new_id
from .store import transaction
from .validation import MUTATIONS, validate


class ChatService(Protocol):
    def call(
        self, operation: str, *, session: str | None, fields: Fields, cwd: Path, now: int | None
    ) -> Fields: ...


def _dispatch(ctx: Context) -> Fields:
    if ctx.op in {"peers", "leave", "checkin"}:
        return rooms.handle(ctx)
    if ctx.op in {"send", "reply", "ack", "thread", "inbox"}:
        return messages.handle(ctx)
    if ctx.op == "prune":
        from . import retention

        return retention.handle(ctx)
    if ctx.op in {"review", "submit", "result"}:
        from . import reviews

        return reviews.handle(ctx)
    from . import tasks

    return tasks.handle(ctx)


def _once(ctx: Context) -> Fields:
    # Look up the original result before resolving names again after a retry.
    signature = hashlib.sha256(
        json.dumps([ctx.op, ctx.fields], sort_keys=True).encode()
    ).hexdigest()
    prior = ctx.db.execute(
        "SELECT * FROM retries WHERE sender=? AND retry_key=?", (ctx.session, ctx.key)
    ).fetchone()
    if prior and prior["expires"] > ctx.now:
        if signature != prior["signature"]:
            raise ChatError("key_conflict", "Retry key already used for different input.")
        return dict(json.loads(prior["response"]))
    data = {**_dispatch(ctx), "key": ctx.key}
    ctx.db.execute(
        "INSERT OR REPLACE INTO retries VALUES(?,?,?,?,?)",
        (ctx.session, ctx.key, signature, json.dumps(data), ctx.now + RETENTION),
    )
    return data


@dataclass
class LocalChat:
    state_home: Path

    def call(
        self, operation: str, *, session: str | None, fields: Fields, cwd: Path, now: int | None
    ) -> Fields:
        validate(operation, session, fields)
        if not self.state_home.is_absolute():
            raise ChatError("storage", "Chat requires an absolute state directory.")
        sid = session or ""
        if operation == "wait":
            return self._wait(sid, fields, cwd, now)
        scope = rooms.scope(cwd, fields) if operation == "join" else ""
        with transaction(self.state_home) as db:
            # Measure deadlines after acquiring the write lock. Tests supply
            # explicit integer seconds, CLI requests use the current clock.
            if now is None:
                now = int(time.time())
            room = rooms.check_session(db, sid, now) if sid else ""
            ctx = Context(
                db, sid, room, operation, fields, now, cwd, fields.get("key") or new_id("key")
            )
            if scope:
                return rooms.join(ctx, scope)
            return _once(ctx) if operation in MUTATIONS else _dispatch(ctx)

    def _wait(self, sid: str, fields: Fields, cwd: Path, now: int | None) -> Fields:
        seconds = fields.get("timeout", 30)
        listening = seconds and not ({"thread", "request"} & fields.keys())
        until = (now if now is not None else int(time.time())) + seconds

        def poll(elapsed: int, close: bool) -> Fields:
            if close and not listening:
                return {}
            with transaction(self.state_home) as db:
                if close:
                    db.execute(
                        "UPDATE members SET listening=0 WHERE id=? AND listening=?", (sid, until)
                    )
                    return {}
                current = int(time.time()) if now is None else now + elapsed
                room = rooms.check_session(db, sid, current)
                if listening:
                    db.execute(
                        "UPDATE members SET listening=? WHERE id=? AND listening<?",
                        (until, sid, until),
                    )
                return wait.read(Context(db, sid, room, "wait", fields, current, cwd, ""))

        return wait.wait_for(poll, seconds)
