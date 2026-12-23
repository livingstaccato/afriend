"""Ordered migrations. The caller holds a write transaction through user_version."""

import sqlite3

from .common import ChatError

ROOMS = (
    "CREATE TABLE rooms(id TEXT PRIMARY KEY, scope TEXT NOT NULL UNIQUE)",
    """CREATE TABLE members(
        id TEXT PRIMARY KEY, room TEXT NOT NULL REFERENCES rooms(id),
        name TEXT NOT NULL, harness TEXT NOT NULL, delivery TEXT NOT NULL,
        joined INTEGER NOT NULL, seen INTEGER NOT NULL, closed INTEGER,
        listening INTEGER NOT NULL DEFAULT 0)""",
    "CREATE INDEX member_lookup ON members(room, name, closed)",
)
MESSAGES = (
    """CREATE TABLE events(
        seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL,
        room TEXT NOT NULL REFERENCES rooms(id), sender TEXT NOT NULL REFERENCES members(id),
        thread TEXT NOT NULL,
        parent TEXT, request_id TEXT, kind TEXT NOT NULL, envelope TEXT NOT NULL,
        created INTEGER NOT NULL, expires INTEGER NOT NULL)""",
    "CREATE INDEX thread_order ON events(room,thread,seq)",
    """CREATE TABLE inbox(
        recipient TEXT REFERENCES members(id), event INTEGER REFERENCES events(seq) ON DELETE CASCADE,
        acked INTEGER, PRIMARY KEY(recipient,event))""",
    "CREATE INDEX unread ON inbox(recipient,acked,event)",
    """CREATE TABLE retries(
        sender TEXT, retry_key TEXT, signature TEXT, response TEXT, expires INTEGER,
        PRIMARY KEY(sender,retry_key))""",
)


# Old events have no explicit public intent, including multi-target sends.
WATCH = (
    "ALTER TABLE events ADD COLUMN room_post INTEGER NOT NULL DEFAULT 0",
    "CREATE INDEX room_feed ON events(room,room_post,seq)",
)
IDENTITY = (
    "ALTER TABLE members ADD COLUMN role TEXT",
    "ALTER TABLE members ADD COLUMN model TEXT",
    "ALTER TABLE members ADD COLUMN nickname TEXT",
    # Give pre-existing duplicate names stable, public disambiguators.
    """WITH ranks AS (
           SELECT id, row_number() OVER (PARTITION BY room,name ORDER BY joined,id) AS pos
           FROM members)
       UPDATE members SET nickname=(SELECT '#' || pos FROM ranks WHERE ranks.id=members.id AND pos>1)""",
)
DELIVERY = (
    "ALTER TABLE members ADD COLUMN listener TEXT",
    "ALTER TABLE members ADD COLUMN lease INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE inbox ADD COLUMN notified INTEGER",
    "CREATE INDEX pending_notice ON inbox(recipient,acked,notified,event)",
)
BINDINGS = (
    "ALTER TABLE members ADD COLUMN binding TEXT",
    "ALTER TABLE members ADD COLUMN delivery_error TEXT",
    "CREATE UNIQUE INDEX host_binding ON members(binding) WHERE binding IS NOT NULL",
)
VERSION = 8


def migrate(db: sqlite3.Connection) -> None:
    from . import reviews, tasks

    migrations = (
        ROOMS,
        MESSAGES,
        tasks.SCHEMA,
        reviews.SCHEMA,
        WATCH,
        IDENTITY,
        DELIVERY,
        BINDINGS,
    )
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if not 0 <= version <= len(migrations):
        raise ChatError(
            "unsupported_schema", "This chat store requires a different version of afriend."
        )
    for i, statements in enumerate(migrations[version:], version + 1):
        for statement in statements:
            db.execute(statement)
        db.execute(f"PRAGMA user_version={i}")
