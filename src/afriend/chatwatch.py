"""Follow chat changes from an unregistered, read-only client."""

import argparse
import json
import os
from pathlib import Path
import sys
import time

from .chat.common import ChatError, Fields
from .chat.watch import Watch
from .chatdisplay import _count, _name, _safe, _Screen, _speakers, _time


def _stream(args: argparse.Namespace, source: Watch, schema: str, screen: _Screen) -> None:
    def emit(data: Fields) -> None:
        print(json.dumps({"schema": schema, "ok": True, "data": data}))

    prior = None
    outage = None
    mode = "session" if source.session else "broadcasts"
    while True:
        try:
            batch = source.poll()
        except ChatError as exc:
            if not exc.retryable or args.once:
                raise
            if outage != exc.code:
                outage = exc.code
                if args.json:
                    emit(dict(connection="stale", code=exc.code, detail=str(exc)))
                else:
                    screen.title("Reconnecting", str(exc))
                sys.stdout.flush()
            time.sleep(0.3)
            continue
        if outage:
            if args.json:
                emit(dict(connection="recovered"))
            else:
                screen.title("Reconnected")
            outage = None
        if prior != batch.peers:
            if args.json:
                emit(dict(scope=batch.scope, view=mode, peers=batch.peers))
            else:
                screen.title(batch.scope, mode)
                screen.note(
                    "  ·  ".join(_name(p) + " (" + p["availability"] + ")" for p in batch.peers)
                    or "Waiting for peers…"
                )
            prior = batch.peers
        for item in batch.items:
            if args.json:
                emit(item)
            else:
                screen.line()
                _, sender, audience = _speakers(item)
                screen.line(
                    _safe(f"{_time(item['created'])}  {sender} → {audience}  ·  {item['kind']}")
                )
                screen.quote(item["body"])
        if args.once:
            if not args.json:
                screen.note(_count(len(batch.items), "message"))
            return
        sys.stdout.flush()
        if not batch.more:
            time.sleep(0.3)


def follow(args: argparse.Namespace, home: Path, schema: str) -> None:
    fields = {
        key: vars(args)[key]
        for key in ("room", "peer", "thread", "tail")
        if vars(args)[key] is not None
    }
    source = Watch(home, Path.cwd(), args.session, fields)
    screen = _Screen(sys.stdout)
    try:
        if (
            args.once
            or args.json
            or args.plain
            or not screen.color
            or not sys.stdin.isatty()
            or os.name != "posix"
            or (sys.stdout.encoding or "").lower() != "utf-8"
        ):
            _stream(args, source, schema, screen)
        else:
            from .chatterm import interactive

            interactive(source, motion=not args.no_motion)
    except KeyboardInterrupt:
        return
