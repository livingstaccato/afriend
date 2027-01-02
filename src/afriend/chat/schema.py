"""The chat store's one schema. The caller holds a write transaction."""

import sqlite3

from .common import ChatError

# A store with any other version is refused, never rewritten.
VERSION = 11

ROOMS = (
    "CREATE TABLE rooms(id TEXT PRIMARY KEY, scope TEXT NOT NULL UNIQUE)",
    # `id` is the public address. `handle` is the private session ID a
    # conversation acts with, and `binding` the hash of the host's own
    # conversation ID, when the host exposes one.
    # `seq` orders arrivals and is never reused, even after a prune.
    """CREATE TABLE members(
        seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE, handle TEXT NOT NULL UNIQUE,
        room TEXT NOT NULL REFERENCES rooms(id),
        name TEXT NOT NULL, nickname TEXT,
        harness TEXT NOT NULL, harness_source TEXT NOT NULL, detected TEXT,
        role TEXT, model TEXT, task TEXT, place TEXT,
        delivery TEXT NOT NULL, delivery_error TEXT,
        joined INTEGER NOT NULL, seen INTEGER NOT NULL, last_read INTEGER, closed INTEGER,
        listening INTEGER NOT NULL DEFAULT 0,
        listener TEXT, lease INTEGER NOT NULL DEFAULT 0,
        binding TEXT,
        noticed INTEGER NOT NULL DEFAULT 0)""",
    "CREATE INDEX member_lookup ON members(room, name, closed)",
    "CREATE UNIQUE INDEX host_binding ON members(binding) WHERE binding IS NOT NULL",
)
MESSAGES = (
    """CREATE TABLE events(
        seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL,
        room TEXT NOT NULL REFERENCES rooms(id), sender TEXT NOT NULL REFERENCES members(id),
        thread TEXT NOT NULL,
        parent TEXT, request_id TEXT, kind TEXT NOT NULL, envelope TEXT NOT NULL,
        created INTEGER NOT NULL, expires INTEGER NOT NULL,
        room_post INTEGER NOT NULL DEFAULT 0)""",
    "CREATE INDEX thread_order ON events(room,thread,seq)",
    "CREATE INDEX room_feed ON events(room,room_post,seq)",
    """CREATE TABLE inbox(
        recipient TEXT REFERENCES members(id), event INTEGER REFERENCES events(seq) ON DELETE CASCADE,
        acked INTEGER, notified INTEGER, told INTEGER, PRIMARY KEY(recipient,event))""",
    "CREATE INDEX unread ON inbox(recipient,acked,event)",
    "CREATE INDEX pending_notice ON inbox(recipient,acked,notified,event)",
    # A recipient named by a selector that matched nobody when the message
    # was sent. `state` is parked, ambiguous, bound or cancelled.
    """CREATE TABLE parked(
        event INTEGER NOT NULL REFERENCES events(seq) ON DELETE CASCADE,
        selector TEXT NOT NULL, room TEXT NOT NULL REFERENCES rooms(id),
        sender TEXT NOT NULL REFERENCES members(id),
        state TEXT NOT NULL, peer TEXT REFERENCES members(id), at INTEGER,
        PRIMARY KEY(event,selector))""",
    "CREATE INDEX parked_open ON parked(room,state)",
    """CREATE TABLE retries(
        sender TEXT, retry_key TEXT, signature TEXT, response TEXT, expires INTEGER,
        PRIMARY KEY(sender,retry_key))""",
)


def ensure(db: sqlite3.Connection) -> None:
    from . import reviews, tasks

    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version == VERSION:
        return
    if version != 0:
        raise ChatError(
            "unsupported_schema",
            "This chat store was written by a different version of afriend. "
            "Remove the afriend/chat directory in your state home to start a new one.",
        )
    for statement in (*ROOMS, *MESSAGES, *tasks.SCHEMA, *reviews.SCHEMA):
        db.execute(statement)
    db.execute(f"PRAGMA user_version={VERSION}")
