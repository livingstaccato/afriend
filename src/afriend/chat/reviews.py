"""Private peer critiques over a common frozen input. No run or gate state."""

import hashlib
import json
from typing import Any

from afriend import prompt
from afriend.claimschema import REQUIRED_FIELDS, is_successful_payload, validate_payload

from . import tasks
from .common import ChatError, Context, Fields, new_id
from .rooms import resolve

SCHEMA = (
    """CREATE TABLE review_groups(
        id TEXT PRIMARY KEY, sender TEXT NOT NULL REFERENCES members(id),
        artifact BLOB NOT NULL, digest TEXT NOT NULL, created INTEGER NOT NULL)""",
    """CREATE TABLE reviews(
        request_id TEXT PRIMARY KEY REFERENCES requests(id),
        group_id TEXT NOT NULL REFERENCES review_groups(id),
        reviewer TEXT NOT NULL REFERENCES members(id),
        lens TEXT NOT NULL, lens_text TEXT NOT NULL, revision TEXT,
        answer TEXT, late_answer TEXT, UNIQUE(group_id,reviewer))""",
)


def _critics(ctx: Context) -> dict[str, str]:
    peers = ctx.fields["peer"]
    tasks.check_capacity(ctx, len(peers))
    available = prompt.available_lenses()
    critics: dict[str, str] = {}
    for pair in peers:
        name, _, lens = pair.rpartition(":")
        if not name or lens not in available:
            raise ChatError("invalid_lens", "Specify a peer and a known lens as NAME:LENS.")
        reviewer = resolve(ctx, name)
        if reviewer in critics:
            raise ChatError("duplicate_reviewer", "Each reviewer can be selected only once.")
        critics[reviewer] = lens
    return critics


def _review(ctx: Context) -> Fields:
    critics = _critics(ctx)
    raw = ctx.fields["body"].encode("utf-8")
    digest = "sha256:" + hashlib.sha256(raw).hexdigest()
    group = new_id("grp")
    ctx.db.execute(
        "INSERT INTO review_groups(id,sender,artifact,digest,created) VALUES(?,?,?,?,?)",
        (group, ctx.session, raw, digest, ctx.now),
    )
    requests = []
    for reviewer, lens in critics.items():
        loaded = prompt._load_lens(lens)
        if not loaded:
            raise ChatError("invalid_lens", "The requested lens is unavailable.")
        _, text = loaded
        body = (
            f"Peer review requested with lens {lens}. Fetch the frozen artifact and "
            f"instructions with status --include-artifact. Digest {digest}."
        )
        request = tasks.create(ctx, reviewer, "review", body)
        requests.append(request["request"])
        ctx.db.execute(
            """INSERT INTO reviews(request_id,group_id,reviewer,lens,lens_text,revision)
               VALUES(?,?,?,?,?,?)""",
            (request["request"], group, reviewer, lens, text, ctx.fields.get("revision")),
        )
    return {
        "group": group,
        "requests": requests,
        "digest": digest,
        "deadline": ctx.now + ctx.fields.get("deadline", 86400),
    }


def metadata(ctx: Context, rid: str) -> Fields:
    """Only for a single request whose participant has already been checked."""
    row = ctx.db.execute(
        """SELECT r.lens,r.lens_text,r.revision,g.digest,
                  CASE WHEN ? THEN g.artifact END AS artifact
           FROM reviews r JOIN review_groups g ON r.group_id=g.id WHERE r.request_id=?""",
        (ctx.fields.get("include_artifact", False), rid),
    ).fetchone()
    result = dict(row)
    result["instructions"] = prompt.PROMPT_HEADER
    raw = result.pop("artifact")
    if raw is not None:
        result["artifact"] = raw.decode("utf-8")
    return result


def _unique(pairs: list[tuple[str, Any]]) -> Fields:
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError
    return value


def _answer(body: str) -> str:
    try:
        value = json.loads(body, object_pairs_hook=_unique)
        if (
            not isinstance(value, dict)
            or validate_payload(value)
            or not is_successful_payload(value)
            or value.keys() != {"findings", "no_findings"}
            or (value["findings"] is not None and value["no_findings"] is not None)
            or any(f.keys() != {*REQUIRED_FIELDS, "location"} for f in value["findings"] or [])
        ):
            raise ValueError
        # The schema permits no numbers or nested containers beyond findings.
        # Reject unpaired surrogates even when escaped on input.
        answer = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        answer.encode("utf-8")
        return answer
    except (ValueError, RecursionError):
        raise ChatError(
            "invalid_payload", "Submit valid findings or explicit no_findings."
        ) from None


def _submit(ctx: Context) -> Fields:
    rid = ctx.fields["request"]
    row = tasks.lookup(ctx, rid)
    if row["kind"] != "review" or row["recipient"] != ctx.session:
        raise ChatError("unavailable", "No such review assigned to this session.")
    if metadata(ctx, rid)["digest"] != ctx.fields["digest"]:
        raise ChatError("digest_mismatch", "The submission does not match the frozen input.")
    answer = _answer(ctx.fields["body"])
    result = tasks.transition(ctx, row)
    late = result["state"] == "expired"
    changed = ctx.db.execute(
        """UPDATE reviews SET answer=?,late_answer=?
           WHERE request_id=? AND reviewer=? AND answer IS NULL AND late_answer IS NULL""",
        (None if late else answer, answer if late else None, rid, ctx.session),
    )
    if changed.rowcount != 1:
        raise ChatError("conflict", "This reviewer has already submitted.")
    return result


def _result(ctx: Context) -> Fields:
    group = ctx.fields["group"]
    rows = ctx.db.execute(
        """SELECT g.digest,r.request_id,r.reviewer,m.name,m.harness,r.lens,r.revision,
                  r.answer,r.late_answer FROM review_groups g
           JOIN reviews r ON g.id=r.group_id JOIN members m ON r.reviewer=m.id
           WHERE g.id=? AND g.sender=? AND m.room=? ORDER BY r.rowid""",
        (group, ctx.session, ctx.room),
    ).fetchall()
    if not rows:
        raise ChatError("unavailable", "No such review group for this requester.")
    reviews = []
    answered = 0
    outstanding = 0
    for row in rows:
        request = tasks.lookup(ctx, row["request_id"])
        item = dict(row)
        item["request"] = item.pop("request_id")
        item.update(
            state=request["state"],
            deadline=request["deadline"],
            detail=request["detail"],
            late=request["late"],
        )
        for key in ("answer", "late_answer"):
            if item[key] is not None:
                item[key] = json.loads(item[key])
        answered += int(item["answer"] is not None)
        outstanding += int(request["state"] in tasks.OPEN)
        reviews.append(item)
    state = (
        "complete"
        if answered == len(rows)
        else "pending"
        if outstanding == len(rows)
        else "partial"
    )
    return {
        "group": group,
        "digest": rows[0]["digest"],
        "advisory": True,
        "state": state,
        "answered": answered,
        "outstanding": outstanding,
        "finished": outstanding == 0,
        "requested": len(rows),
        "reviews": reviews,
    }


def handle(ctx: Context) -> Fields:
    if ctx.op == "review":
        return _review(ctx)
    if ctx.op == "submit":
        return _submit(ctx)
    return _result(ctx)
