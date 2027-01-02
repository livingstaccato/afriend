"""Validate the operation boundary independently of argparse."""

import re

from . import emblems
from .common import (
    EFFECTS,
    MAX_ARTIFACT,
    MAX_BODY,
    PAGE,
    RETENTION,
    ChatError,
    Fields,
    new_id,
)

# Repeating a join key returns that member's private session ID, so a peer
# must not be able to guess it. Other keys only work with the sender's own ID.
MIN_JOIN_KEY = 16

# Required fields, optional fields. A sender is always taken from the binding.
_RULES = {
    "join": ("", "name room delivery harness key role model task emoji expect timeout"),
    "peers": ("", "match wait"),
    "who": ("", ""),
    "notice": ("", "event"),
    "retract": ("message", ""),
    "leave": ("", ""),
    "checkin": ("", ""),
    "updates": ("", "every"),
    "claim": ("work", "path take anyway key"),
    "claims": ("", ""),
    "release": ("target", "done"),
    "unlisten": ("", ""),
    "send": ("body", "to broadcast key effect fyi claim"),
    "reply": ("message body", "key effect fyi claim"),
    "inbox": ("", "cursor"),
    "ack": ("message", ""),
    "thread": ("thread", "cursor"),
    "watch": ("", "room peer thread tail"),
    "wait": ("", "request thread replies timeout sender_filter kind"),
    "offer": ("body to", "deadline key predecessor"),
    "status": ("request", "include_artifact"),
    "review": ("body peer", "revision deadline key"),
    "submit": ("request digest body", "key"),
    "result": ("group", ""),
    "prune": ("older_than", "confirm"),
    **{op: ("request", "key") for op in ("accept", "decline", "cancel")},
    **{op: ("request body", "key") for op in ("progress", "complete", "fail")},
}
MUTATIONS = {name for name, (_, optional) in _RULES.items() if "key" in optional.split()}
RANGES = {
    "tail": (0, PAGE),
    "deadline": (1, RETENTION),
    "timeout": (0, 120),
    "wait": (0, 120),
    "replies": (1, PAGE),
    "older_than": (0, 365000),
    # Minutes between reminders to post an update. Zero turns them off.
    "every": (0, 1440),
}


def _text(value: object, size: int) -> bool:
    return isinstance(value, str) and bool(value.strip()) and len(value.encode("utf-8")) <= size


def _check(name: str, value: object, op: str) -> bool:
    if name in RANGES:
        low, high = RANGES[name]
        if type(value) is not int or not low <= value <= high:
            raise ChatError("invalid_field", f"Choose {name} between {low} and {high}.")
        return True
    if name in ("broadcast", "confirm", "include_artifact", "fyi", "take", "anyway", "done"):
        return type(value) is bool
    if (op == "watch" and name == "peer") or name in ("match", "expect", "task"):
        return _text(value, 128) and str(value).isprintable()
    if name == "work":
        return _text(value, 200) and str(value).isprintable()
    if name in ("claim", "path"):
        return (
            isinstance(value, list)
            and 1 <= len(value) <= PAGE
            and all(_text(v, 200) and v.isprintable() for v in value)
        )
    if name in ("to", "peer"):
        return (
            isinstance(value, list)
            and 1 <= len(value) <= PAGE
            and all(_text(v, 128) for v in value)
        )
    if name == "emoji":
        if not emblems.allowed(value):
            raise ChatError(
                "invalid_field",
                "Choose one emoji of a thing, a plant or an animal. Faces, hands, people, "
                "hearts and flags are not allowed.",
            )
        return True
    if name == "effect":
        return value in ("auto", "none", *EFFECTS)
    if name == "event":
        return value in ("prompt", "step", "stop")
    if name == "kind":
        return value in ("message", "offer", "review")
    if name == "body":
        limit = MAX_ARTIFACT if op in ("review", "submit") else MAX_BODY
        if isinstance(value, str) and len(value.encode()) > limit:
            raise ChatError("too_large", f"Input exceeds {limit // 1024} KiB.")
        return _text(value, limit)
    if not isinstance(value, str):
        return False
    if name == "model":
        return bool(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.:/+-]{0,95}", value))
    if name in ("name", "room", "harness", "role"):
        return bool(re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}", value)) and not re.fullmatch(
            r"[ps]_[a-f0-9]{32}", value
        )
    if not _text(value, 256) or not value.isprintable():
        return False
    if op == "join" and name == "key" and len(value.strip()) < MIN_JOIN_KEY:
        raise ChatError(
            "weak_key",
            f"Use a random join key of at least {MIN_JOIN_KEY} characters, such as "
            f"{new_id('key')}. Anyone who repeats it can act as you, so keep it private.",
        )
    return True


def validate(
    op: str,
    session: str | None,
    fields: Fields,
    *,
    observer: bool = False,
    bound: bool = False,
) -> None:
    """Check one operation. `bound` says the host named this conversation itself."""
    if op not in _RULES or (op == "watch") != observer:
        raise ChatError("invalid_operation", "Unknown chat operation.")
    if op in ("join", "prune", "notice"):
        if session is not None:
            raise ChatError("invalid_session", "This operation does not take a session.")
    elif session is None and (op == "watch" or bound):
        pass
    elif session is None:
        raise ChatError(
            "join_required",
            "This host does not say which conversation is calling. Run afriend chat join "
            "and pass the session ID it returns with --session.",
        )
    elif not isinstance(session, str) or not re.fullmatch(r"s_[a-f0-9]{32}", session):
        raise ChatError("unavailable", "Supply a session ID from chat join.")
    required, optional = _RULES[op]
    if set(required.split()) - fields.keys() or fields.keys() - set(
        required.split() + optional.split()
    ):
        raise ChatError("invalid_fields", f"Check the arguments to chat {op}.")
    for name, value in fields.items():
        try:
            if not _check(name, value, op):
                raise ChatError("invalid_field", f"Invalid or empty {name}.")
        except UnicodeError as exc:
            raise ChatError("invalid_utf8", "Chat input must be UTF-8.") from exc
    if fields.get("delivery", "manual") not in ("manual", "live"):
        raise ChatError("unsupported_delivery", "Choose manual or live delivery.")
    if "timeout" in fields and op == "join" and "expect" not in fields:
        raise ChatError("invalid_fields", "Use --timeout with --expect.")
    if fields.get("take") and fields.get("anyway"):
        raise ChatError("invalid_fields", "Use --take or --anyway, not both.")
    if op == "send" and bool(fields.get("to")) == bool(fields.get("broadcast")):
        raise ChatError("invalid_target", "Choose recipients or a room broadcast.")
    if {"sender_filter", "kind"} & fields.keys() and {"request", "thread"} & fields.keys():
        raise ChatError("invalid_fields", "Use --from and --kind only when waiting for inbox mail.")
    if op == "wait" and (
        ("replies" in fields and "thread" not in fields)
        or ("request" in fields and "thread" in fields)
    ):
        raise ChatError(
            "invalid_fields", "Use --replies with --thread. Wait on one target at a time."
        )
