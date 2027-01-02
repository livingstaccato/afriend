"""Who has taken on which work, so two conversations never do the same thing.

A claim is made inside the store's write transaction, so of two conversations
that reach for the same work only one gets it. The other is refused and told
who has it, or that it was already done. Claims are only looked at when a
conversation is about to commit to work, and interrupt nobody until then.
"""

import json
from pathlib import PurePosixPath
import re
import sqlite3

from .common import PAGE, RETENTION, ChatError, Context, Fields, new_id, span
from .schema import PEOPLE

# Finished work is worth knowing about for as long as a day's session lasts.
_RECENT = 86400
_FILLER = frozenset(
    [
        "a",
        "an",
        "and",
        "for",
        "i",
        "in",
        "it",
        "ll",
        "me",
        "my",
        "of",
        "on",
        "take",
        "the",
        "this",
        "to",
        "up",
        "we",
        "will",
        "with",
    ]
)
_ALIKE = 0.6


def _words(text: str) -> frozenset[str]:
    return frozenset(re.findall(r"\w+", text.casefold())) - _FILLER


def _same_work(one: str, other: str) -> bool:
    """Whether two short descriptions probably name the same work."""
    a, b = _words(one), _words(other)
    if not a or not b:
        return one.casefold().strip() == other.casefold().strip()
    shared = len(a & b)
    return shared / len(a | b) >= _ALIKE or (shared >= 2 and shared == min(len(a), len(b)))


def _clean(path: str) -> str:
    return str(PurePosixPath(path.replace("\\", "/")))


def _touching(ours: list[str], theirs: list[str]) -> list[str]:
    """Paths of ours that are theirs, or lie inside or around one of theirs."""
    return [
        mine
        for mine in ours
        if any(
            PurePosixPath(mine).is_relative_to(other) or PurePosixPath(other).is_relative_to(mine)
            for other in theirs
        )
    ]


def _view(row: sqlite3.Row, now: int, me: str) -> Fields:
    from .rooms import display_name

    return dict(
        claim=row["claim"],
        work=row["work"],
        paths=json.loads(row["paths"]),
        state=row["state"],
        by=display_name(dict(row)),
        peer=row["id"],
        yours=row["id"] == me,
        since=row["at"],
        seen=span(now - row["seen"]) + " ago" if span(now - row["seen"]) else "just now",
    )


def held(db: sqlite3.Connection, member: str) -> list[str]:
    """The latest work a member still holds, to tell what it is doing."""
    rows = db.execute(
        "SELECT work FROM claims WHERE member=? AND state='open' ORDER BY rowid DESC LIMIT 3",
        (member,),
    )
    return [str(row["work"]) for row in rows]


def _rows(ctx: Context) -> list[sqlite3.Row]:
    """Claims still held by someone in the room, and work finished recently.

    One who has left holds nothing, but what they finished stays finished.
    """
    return ctx.db.execute(
        f"""SELECT c.id AS claim,c.work,c.paths,c.state,c.at,
                   m.id,m.name,m.harness,m.task,m.emoji,m.seen
            FROM claims c JOIN {PEOPLE} m ON m.id=c.member
            WHERE m.room=? AND ((c.state='open' AND m.closed IS NULL AND m.seen>?)
                                OR (c.state='done' AND c.at>?))
            ORDER BY c.rowid""",
        (ctx.room, ctx.now - RETENTION, ctx.now - _RECENT),
    ).fetchall()


def _refused(work: str, found: list[Fields]) -> ChatError:
    first = found[0]
    if first["state"] == "done":
        text = f"{first['by']} already finished “{first['work']}”. Check that before repeating it."
    else:
        text = (
            f"{first['by']} has taken on “{first['work']}” (last active {first['seen']}). "
            "Leave it to them, or agree on a split first."
        )
    return ChatError(
        "already_claimed",
        text + " If yours is different work, say so with --anyway.",
        details={"work": work, "claims": found},
    )


def _hand_over(ctx: Context, previous: list[sqlite3.Row], work: str) -> None:
    from .messages import emit

    for row in previous:
        ctx.db.execute("UPDATE claims SET state='taken',at=? WHERE id=?", (ctx.now, row["claim"]))
        emit(ctx, [row["id"]], "message", f"I took over “{row['work']}” from you, as “{work}”.")


def take(ctx: Context, work: str, paths: list[str], *, over: bool, anyway: bool) -> Fields:
    """Take on work, unless somebody has it. Repeating a claim returns it."""
    paths = list(dict.fromkeys(_clean(path) for path in paths))
    rows = _rows(ctx)
    for row in rows:
        if row["id"] == ctx.session and row["state"] == "open" and row["work"] == work:
            known = json.loads(row["paths"])
            if set(paths) <= set(known):
                return _view(row, ctx.now, ctx.session)
    clash = [
        row
        for row in rows
        if row["id"] != ctx.session
        and (_same_work(work, row["work"]) or _touching(paths, _held_paths(row)))
    ]
    if over:
        _hand_over(ctx, [row for row in clash if row["state"] == "open"], work)
    elif clash and not anyway:
        raise _refused(work, [_view(row, ctx.now, ctx.session) for row in clash])
    # The same work of ours, restated with more paths, replaces what we held.
    ctx.db.execute(
        "DELETE FROM claims WHERE member=? AND work=? AND state='open'", (ctx.session, work)
    )
    (held,) = ctx.db.execute(
        "SELECT COUNT(*) FROM claims WHERE member=? AND state='open'", (ctx.session,)
    ).fetchone()
    if held >= PAGE:
        raise ChatError("too_many", "Release work you no longer hold before claiming more.")
    claim = new_id("c")
    ctx.db.execute(
        "INSERT INTO claims VALUES(?,?,?,?,'open',?)",
        (claim, ctx.session, work, json.dumps(paths), ctx.now),
    )
    return next(_view(row, ctx.now, ctx.session) for row in _rows(ctx) if row["claim"] == claim)


def _held_paths(row: sqlite3.Row) -> list[str]:
    # A finished change does not reserve the files it touched.
    return list(json.loads(row["paths"])) if row["state"] == "open" else []


def announced(ctx: Context) -> list[Fields]:
    """Claims made by the message being sent. A refusal keeps it from being sent."""
    made = [take(ctx, work, [], over=False, anyway=False) for work in ctx.fields.get("claim", ())]
    return [dict(claim=item["claim"], work=item["work"]) for item in made]


def handle(ctx: Context) -> Fields:
    if ctx.op == "claim":
        mine = take(
            ctx,
            ctx.fields["work"],
            ctx.fields.get("path", []),
            over=ctx.fields.get("take", False),
            anyway=ctx.fields.get("anyway", False),
        )
        # Words only go so far. What else is taken lets the caller judge.
        others = [
            view
            for row in _rows(ctx)
            if row["id"] != ctx.session and row["state"] == "open"
            for view in [_view(row, ctx.now, ctx.session)]
        ]
        return {**mine, "others": others}
    if ctx.op == "release":
        state = "done" if ctx.fields.get("done") else "released"
        cur = ctx.db.execute(
            "UPDATE claims SET state=?,at=? WHERE id=? AND member=? AND state='open'",
            (state, ctx.now, ctx.fields["target"], ctx.session),
        )
        if not cur.rowcount:
            raise ChatError(
                "not_yours", "You do not hold that claim. It may have been taken over. Run claims."
            )
        return dict(claim=ctx.fields["target"], state=state)
    return {"claims": [_view(row, ctx.now, ctx.session) for row in _rows(ctx)]}
