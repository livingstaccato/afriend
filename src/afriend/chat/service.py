"""Chat operations for the CLI and future host integrations."""

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import time
from time import monotonic as _monotonic
from typing import Protocol

from .. import telemetry
from . import messages, rooms, wait
from .common import RETENTION, ChatError, Context, Fields, new_id
from .store import transaction
from .validation import MUTATIONS, validate


class ChatService(Protocol):
    def call(
        self, operation: str, *, session: str | None, fields: Fields, cwd: Path, now: int | None
    ) -> Fields: ...


def _dispatch(ctx: Context) -> Fields:
    if ctx.op == "join":
        return rooms.join(ctx, ctx.room)
    if ctx.op in {"peers", "leave", "checkin", "unlisten"}:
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
    owner = ctx.session or "join:" + ctx.room
    prior = ctx.db.execute(
        "SELECT * FROM retries WHERE sender=? AND retry_key=?", (owner, ctx.key)
    ).fetchone()
    if prior and prior["expires"] > ctx.now:
        if signature != prior["signature"]:
            raise ChatError("key_conflict", "Retry key already used for different input.")
        receipt: Fields = json.loads(prior["response"])
        if ctx.op == "join":
            sid, _ = rooms.check_session(ctx.db, receipt["session"], ctx.now)
            return {**rooms.member(ctx, sid, ctx.room), "key": ctx.key}
        if "state" in receipt and "request" in receipt:
            from . import tasks

            # The mutation happened once. A stop, expiry or completion may
            # have superseded the receipt while the caller was retrying.
            receipt.update(tasks.request_view(tasks.lookup(ctx, receipt["request"])))
        return receipt
    data = {**_dispatch(ctx), "key": ctx.key}
    ctx.db.execute(
        "INSERT OR REPLACE INTO retries VALUES(?,?,?,?,?)",
        (owner, ctx.key, signature, json.dumps(data), ctx.now + RETENTION),
    )
    return data


@dataclass
class LocalChat:
    state_home: Path

    def call(
        self,
        operation: str,
        *,
        session: str | None,
        fields: Fields,
        cwd: Path,
        now: int | None,
        binding: str | None = None,
    ) -> Fields:
        started = _monotonic()
        succeeded = False
        try:
            with telemetry.trace_span("afriend.chat.operation", operation=operation):
                result = self._call_inner(
                    operation,
                    session=session,
                    fields=fields,
                    cwd=cwd,
                    now=now,
                    binding=binding,
                )
                succeeded = True
                return result
        finally:
            telemetry.record_chat_operation(
                operation=operation,
                duration_s=_monotonic() - started,
                succeeded=succeeded,
            )

    def _call_inner(
        self,
        operation: str,
        *,
        session: str | None,
        fields: Fields,
        cwd: Path,
        now: int | None,
        binding: str | None = None,
    ) -> Fields:
        validate(operation, session, fields)
        if not self.state_home.is_absolute():
            raise ChatError("storage", "Chat requires an absolute state directory.")
        if operation == "wait":
            return self._wait(session or "", fields, cwd, now)
        scope = rooms.scope(cwd, fields) if operation == "join" else ""
        with transaction(self.state_home) as db:
            # Measure deadlines after acquiring the write lock. Tests supply
            # explicit integer seconds, CLI requests use the current clock.
            if now is None:
                now = int(time.time())
            # The private ID stops here. Operations only see the public one.
            sid, room = rooms.check_session(db, session, now) if session else ("", scope)
            ctx = Context(
                db, sid, room, operation, fields, now, cwd, fields.get("key") or new_id("key")
            )
            if scope and "key" not in fields:
                return rooms.join(ctx, scope, binding)
            return _once(ctx) if operation in MUTATIONS else _dispatch(ctx)

    def _wait(self, handle: str, fields: Fields, cwd: Path, now: int | None) -> Fields:
        seconds = fields.get("timeout", 30)
        listening = seconds and not ({"thread", "request"} & fields.keys())
        deadline = (now if now is not None else int(time.time())) + seconds
        until = 0

        def poll(elapsed: int, close: bool) -> Fields:
            nonlocal until
            if close and not listening:
                return {}
            with transaction(self.state_home, nonblocking=True) as db:
                if close:
                    db.execute(
                        "UPDATE members SET listening=0 WHERE handle=? AND listening=?",
                        (handle, until),
                    )
                    return {}
                current = int(time.time()) if now is None else now + elapsed
                sid, room = rooms.check_session(db, handle, current)
                if listening:
                    # Renew on each poll so even a crash or a busy store at
                    # cleanup leaves at most two seconds of stale presence.
                    until = min(deadline, current + 2)
                    db.execute(
                        "UPDATE members SET listening=? WHERE id=? AND listening<?",
                        (until, sid, until),
                    )
                return wait.read(Context(db, sid, room, "wait", fields, current, cwd, ""))

        return wait.wait_for(poll, seconds)
