"""Chat operations for the CLI and future host integrations."""

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import time
from time import monotonic as _monotonic
from typing import Protocol

from .. import telemetry
from . import ambient, attention, claims, messages, parked, rooms, wait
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
    if ctx.op in {"peers", "who", "leave", "checkin", "unlisten"}:
        return rooms.handle(ctx)
    if ctx.op in {"send", "reply", "retract", "ack", "thread", "inbox"}:
        return messages.handle(ctx)
    if ctx.op in {"claim", "claims", "release"}:
        return claims.handle(ctx)
    if ctx.op == "updates":
        return attention.updates(ctx)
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
        host: str | None = None,
    ) -> Fields:
        """Run one operation.

        `binding` is the hash of the host's own conversation ID and `host`
        the harness afriend detected. Both come from the caller's process
        environment. With a binding a conversation needs no session ID and
        no join: its first operation joins with the detected identity.
        """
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
                    host=host,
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
        binding: str | None,
        host: str | None,
    ) -> Fields:
        validate(operation, session, fields, bound=binding is not None)
        if not self.state_home.is_absolute():
            raise ChatError("storage", "Chat requires an absolute state directory.")
        if operation == "notice":
            return self._notice(binding, host, cwd, now, fields.get("event", "prompt"))
        if operation == "join":
            result = self._join(fields, cwd, now, binding, host)
            if "expect" in fields:
                roster = self._await_peers(
                    result["session"], fields["expect"], fields.get("timeout", 60), cwd, now
                )
                result["expected"] = {
                    key: roster[key] for key in ("match", "matched", "wait_state")
                }
            return self._with_ambient(result, result["session"], now)
        joined = False
        if session is None and operation != "prune":
            session, joined = self._enter(operation, cwd, now, binding, host)
        if operation == "wait":
            result = self._wait(session or "", fields, cwd, now)
        elif operation == "peers" and "wait" in fields:
            result = self._await_peers(session or "", fields.get("match"), fields["wait"], cwd, now)
        else:
            place = rooms.place(cwd) if operation == "checkin" else None
            with transaction(self.state_home) as db:
                # Measure deadlines after acquiring the write lock. Tests supply
                # explicit integer seconds, CLI requests use the current clock.
                current = int(time.time()) if now is None else now
                # The private ID stops here. Operations only see the public one.
                sid, room = rooms.check_session(db, session, current) if session else ("", "")
                if room:
                    parked.settle(db, room, current)
                ctx = Context(
                    db,
                    sid,
                    room,
                    operation,
                    fields,
                    current,
                    cwd,
                    fields.get("key") or new_id("key"),
                    binding,
                    host,
                    place,
                )
                result = _once(ctx) if operation in MUTATIONS else _dispatch(ctx)
                if operation in ("send", "reply"):
                    # After the receipt, so a retry reports how things stand now.
                    standing = rooms.standing(ctx, result["recipients"])
                    result = {**result, "recipient_status": standing}
                if room and operation != "leave":
                    result = {**result, "ambient": ambient.report(db, sid, room, current)}
                return self._mark(result, joined)
        return self._mark(self._with_ambient(result, session or "", now), joined)

    @staticmethod
    def _mark(result: Fields, joined: bool) -> Fields:
        if joined and "ambient" in result:
            # This operation was the conversation's first, and joined for it.
            result["ambient"]["auto_joined"] = True
        return result

    def _with_ambient(self, result: Fields, handle: str, now: int | None) -> Fields:
        with transaction(self.state_home) as db:
            current = int(time.time()) if now is None else now
            sid, room = rooms.check_session(db, handle, current)
            parked.settle(db, room, current)
            return {**result, "ambient": ambient.report(db, sid, room, current)}

    def _join(
        self, fields: Fields, cwd: Path, now: int | None, binding: str | None, host: str | None
    ) -> Fields:
        # Git runs before the store is locked. However slow it is, it must
        # not keep other sessions from their mail.
        bound = self._bound(binding, now) is not None
        # A conversation that is already here restates its membership
        # wherever it is, unless it names a room.
        scope = "" if bound and "room" not in fields else rooms.scope(cwd, fields)
        place = rooms.place(cwd)
        with transaction(self.state_home) as db:
            current = int(time.time()) if now is None else now
            if not scope and not (binding and rooms.bound_session(db, binding, current)):
                raise ChatError("busy", "This membership just closed. Join again.", retryable=True)
            ctx = Context(
                db,
                "",
                scope,
                "join",
                fields,
                current,
                cwd,
                fields.get("key") or new_id("key"),
                binding,
                host,
                place,
            )
            if bound or "key" not in fields:
                return rooms.join(ctx, scope)
            return _once(ctx)

    def _bound(self, binding: str | None, now: int | None) -> str | None:
        """The session a host's conversation already acts with, if any."""
        if binding is None:
            return None
        with transaction(self.state_home) as db:
            return rooms.bound_session(db, binding, int(time.time()) if now is None else now)

    def _enter(
        self, operation: str, cwd: Path, now: int | None, binding: str | None, host: str | None
    ) -> tuple[str, bool]:
        """The session this conversation acts with, joining when it has none."""
        if binding is None:
            raise ChatError("join_required", "Join first and pass the session ID with --session.")
        existing = self._bound(binding, now)
        if existing:
            return existing, False
        if operation in ("leave", "unlisten"):
            raise ChatError("unavailable", "This conversation is not in a room.")
        scope, place = rooms.scope(cwd, {}), rooms.place(cwd)
        with transaction(self.state_home) as db:
            current = int(time.time()) if now is None else now
            # Joining again finds the membership if another command made it first.
            ctx = Context(
                db, "", scope, "join", {}, current, cwd, new_id("key"), binding, host, place
            )
            return str(rooms.join(ctx, scope)["session"]), True

    def _notice(
        self, binding: str | None, host: str | None, cwd: Path, now: int | None, event: str
    ) -> Fields:
        """One line for a host to show. Most of the time there is none."""
        if binding is None:
            return {"line": ""}
        if self._bound(binding, now) is None:
            return {"line": self._greeting(binding, host, cwd, now) if event == "prompt" else ""}
        with transaction(self.state_home) as db:
            current = int(time.time()) if now is None else now
            handle = rooms.bound_session(db, binding, current)
            if not handle:
                return {"line": ""}
            sid, room = rooms.check_session(db, handle, current)
            parked.settle(db, room, current)
            return {"line": attention.notice(db, sid, room, current, event)}

    def _greeting(self, binding: str, host: str | None, cwd: Path, now: int | None) -> str:
        """What a conversation that never joined may know of the room it is next to."""
        from . import lobby

        if host is None:
            return ""
        try:
            scope = rooms.scope(cwd, {})
        except ChatError:
            return ""
        with transaction(self.state_home) as db:
            current = int(time.time()) if now is None else now
            return lobby.greet(db, scope, binding, host, current)

    def _await_peers(
        self, handle: str, selector: str | None, seconds: int, cwd: Path, now: int | None
    ) -> Fields:
        """Return as soon as a matching peer is here, or the roster at the deadline.

        Without a selector, any peer that was not here when the wait began.
        """
        fields = {"match": selector} if selector else {}
        present: set[str] | None = None

        def poll(elapsed: int, close: bool) -> Fields:
            nonlocal present
            if close:
                return {}
            with transaction(self.state_home, nonblocking=True) as db:
                current = int(time.time()) if now is None else now + elapsed
                sid, room = rooms.check_session(db, handle, current)
                parked.settle(db, room, current)
                roster = rooms.handle(Context(db, sid, room, "peers", fields, current, cwd, ""))
            if selector:
                ready = bool(roster["matched"])
            else:
                here = {peer["id"] for peer in roster["peers"]}
                if present is None:
                    present = here
                ready = bool(here - present)
            return {**roster, "wait_state": "ready" if ready else "waiting"}

        return wait.wait_for(poll, seconds)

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
                parked.settle(db, room, current)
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
