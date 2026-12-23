"""Follow chat changes from an unregistered, read-only client."""

import argparse
import json
import os
from pathlib import Path
import sys
import time

from .chat.common import ChatError, Fields
from .chat.watch import Feed, Watch
from .chatdisplay import _count, _name, _safe, _Screen, _speakers, _time


def _stream(args: argparse.Namespace, source: Feed, schema: str, screen: _Screen) -> None:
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
                lane = item.get("category", "chat")
                tag = {
                    "run": "◆ Review",
                    "handoff": "↗ Handoff",
                    "peer_review": "◇ Peer review",
                }.get(lane, "")
                if tag:
                    screen.line(screen.paint("1;36", tag + "  " + _safe(item.get("run_id", ""))))
                route = sender if lane == "run" else f"{sender} → {audience}"
                screen.line(_safe(f"{_time(item['created'])}  {route}  ·  {item['kind']}"))
                screen.quote(item["body"])
        if args.once:
            if not args.json:
                screen.note(_count(len(batch.items), "event" if args.run else "message"))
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
    chat = Watch(home, Path.cwd(), args.session, fields)
    source: Feed = chat
    if args.run:
        from .chat.timeline import Timeline

        source = Timeline(chat, args.run, args.out, args.details)
    elif args.details or args.out:
        raise ChatError("invalid_fields", "--details and --out require --run.")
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
