"""POSIX interactive driver. Stream output works without a terminal on every platform."""

import os
import re
import select
import shutil
import signal
import sys
import time
from types import FrameType

from .chat.common import ChatError
from .chat.watch import Feed
from .chatview import View

_ENTER = "\033[?1049h\033[?25l\033[?1000h\033[?1006h"
_LEAVE = "\033[0m\033[?1006l\033[?1000l\033[?25h\033[?1049l"
_KEY = re.compile(r"\033\[<\d+;\d+;\d+[mM]|\033\[[AB]|[^\033]", re.DOTALL)


def _stop(signum: int, frame: FrameType | None) -> None:
    raise KeyboardInterrupt


def _loop(source: Feed, view: View, fd: int) -> None:
    poll_at = 0.0
    dirty = True
    size = None
    pending = ""
    while True:
        now = time.monotonic()
        if now >= poll_at:
            poll_at = now + 0.3
            try:
                batch = source.poll()
            except ChatError as exc:
                if not exc.retryable:
                    raise
                dirty = dirty or view.outage != exc.code
                view.outage = exc.code
            else:
                dirty = view.receive(batch, now) or dirty
                if batch.more:
                    poll_at = now
        current = shutil.get_terminal_size()
        if dirty or current != size or view.playing != "none":
            size = current
            sys.stdout.write(view.render(*size, now))
            sys.stdout.flush()
            dirty = False
        delay = 0.04 if view.playing != "none" else 0.3
        if not select.select([fd], [], [], max(0.0, min(delay, poll_at - time.monotonic())))[0]:
            continue
        chunk = os.read(fd, 256)
        if not chunk:
            return
        pending += chunk.decode("ascii", errors="ignore")
        while pending:
            match = _KEY.match(pending)
            if not match:
                if len(pending) < 32 and re.fullmatch(r"\033(?:\[(?:<[0-9;]*)?)?", pending):
                    break
                pending = pending[1:]
                continue
            key = match[0]
            pending = pending[match.end() :]
            if key in ("q", "\x03", "\x04"):
                return
            view.key(key, time.monotonic())
            dirty = True


def interactive(source: Feed, *, motion: bool) -> None:
    import termios
    import tty

    mode = "Session" if source.session else "Broadcasts"
    view = View(mode + (" + reviews" if getattr(source, "runs", None) else ""), motion)
    fd = sys.stdin.fileno()
    saved = termios.tcgetattr(fd)
    previous = signal.signal(signal.SIGTERM, _stop)
    try:
        tty.setcbreak(fd)
        sys.stdout.write(_ENTER)
        _loop(source, view, fd)
    finally:
        signal.signal(signal.SIGTERM, previous)
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)
        sys.stdout.write(_LEAVE)
        sys.stdout.flush()
