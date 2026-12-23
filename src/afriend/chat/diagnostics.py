"""Opt-in local checks. Never join, dispatch or print identities or messages."""

from datetime import UTC, datetime
import json
from pathlib import Path
import time
from uuid import uuid4

from .. import __version__
from ..secureio import (
    secure_create_bytes,
    secure_init_root,
    secure_read_bytes,
    secure_replace,
    secure_unlink,
)
from .common import NOTICE_HOSTS, ChatError, Fields
from .setup import setup


def record(home: Path, host: str, passed: bool) -> None:
    """Save only the most recent explicit idle check, separate from the test inbox."""
    if host not in NOTICE_HOSTS:
        raise ValueError("unknown chat host")
    root = home / "afriend/chat-checks"
    secure_init_root(root)
    body = json.dumps(dict(version=__version__, time=int(time.time()), passed=passed)).encode()
    tmp = root / uuid4().hex
    anchor = Path(root.anchor)
    secure_create_bytes(tmp, body, root=anchor)
    try:
        secure_replace(tmp, root / (host + ".json"), root=anchor)
    finally:
        secure_unlink(tmp, root=anchor, missing_ok=True)


def _last(home: Path, host: str) -> Fields | None:
    path = home / "afriend/chat-checks" / (host + ".json")
    try:
        data = json.loads(secure_read_bytes(path, root=Path(home.anchor), max_bytes=1024))
        if (
            data["version"] == __version__
            and isinstance(data["passed"], bool)
            and type(data["time"]) is int
        ):
            return dict(
                passed=data["passed"], at=datetime.fromtimestamp(data["time"], UTC).isoformat()
            )
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        pass
    return None


def _counts(home: Path) -> dict[str, int] | None:
    try:
        from .store import snapshot

        with snapshot(home) as db:
            if db is None:
                return {}
            return dict(
                db.execute(
                    """SELECT harness,count(*) FROM members
             WHERE closed IS NULL AND listener IS NOT NULL AND lease>? GROUP BY harness""",
                    (int(time.time()),),
                )
            )
    except (ImportError, ChatError):
        return None


def inspect(home: Path, hosts: list[str]) -> list[Fields]:
    counts = _counts(home)
    try:
        rows = setup(hosts, False)["receivers"]
    except ChatError:
        rows = []
    result = []
    for host in hosts:
        states = sorted({r["status"] for r in rows if r["host"] == host})
        result.append(
            dict(
                host=host,
                installed=True,
                configured=bool(states) and set(states) <= {"ready", "external", "plugin"},
                statuses=states,
                connected=None if counts is None else counts.get(host, 0),
                last_check=_last(home, host),
            )
        )
    return result


def display(rows: list[Fields]) -> None:
    print("  Host on PATH   Setup                 Connected   Last live test for this version")
    for row in rows:
        last = row["last_check"]
        proof = (
            "untested"
            if not last
            else ("passed" if last["passed"] else "failed")
            + " "
            + last["at"][:16].replace("T", " ")
            + " UTC"
        )
        count = row["connected"]
        states = [s for s in row["statuses"] if s not in ("ready", "external", "plugin")]
        label = "ready" if row["configured"] else ", ".join(states) or "unknown"
        print(
            f"  {row['host']:<15}{label:<22}{str(count) if count is not None else 'unknown':<12}{proof}"
        )
