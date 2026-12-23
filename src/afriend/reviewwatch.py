"""Scrolling terminal view of published review events and optional ledger excerpts."""

from collections import Counter
from datetime import datetime
import os
from pathlib import Path
import shutil
import sys
import time

from .chatdisplay import _safe, _Screen
from .commands.checkpoint import interrupted_next_step
from .commands.status import (
    WatchInterrupted,
    _latest_invocation,
    _read_events,
    _writer_alive,
    read_ledger_records,
    summarize,
    watch_events,
)
from .dispatch import sanitize_display
from .errors import UsageError
from .events import EventRecord
from .ledger import Claim, Record, Verdict
from .progress import format_duration
from .secureio import secure_open_read, secure_regular_exists

_SKY = "1;38;2;122;190;255"
_MINT = "38;2;94;224;184"
_PEACH = "38;2;255;178;128"
_MUTED = "38;2;157;174;203"


class ReviewWatch:
    """Keep the scrollback intact. Only the elapsed-time line is overwritten."""

    def __init__(self, run_dir: Path, *, root: Path, details: bool) -> None:
        self.screen = _Screen(sys.stderr)
        self.root = root
        self.path = run_dir / "claims.jsonl"
        self.details = details
        self.started = time.time()
        self.last_event = self.started
        self.last_size = -1
        self.records: list[Record] = []
        self.shown = 0
        self.ticking = False
        self.active: dict[str, str] = {}
        self.roles: dict[str, str] = {}
        self.last_notice = time.monotonic()

    def clear(self) -> None:
        if self.ticking:
            print("\r\033[K", end="", file=self.screen.stream, flush=True)
            self.ticking = False

    def _line(self, color: str, text: str) -> None:
        self.clear()
        self.screen.line(self.screen.paint(color, "  " + _safe(text)))
        self.screen.stream.flush()

    def _record(self, record: Record) -> None:
        if isinstance(record, Claim):
            origin = ", ".join(record.origin)[:160]
            tag = " · advisory" if record.advisory else ""
            self._line(_PEACH, f"╭─ {record.id[:80]}  ·  {record.severity[:20]}  ·  {origin}{tag}")
            self.screen.quote(record.claim, full_text="See claims.jsonl for the full text.")
            if record.location:
                self._line(_MUTED, "╰─ " + record.location[:240])
        elif isinstance(record, Verdict):
            self._line(
                _MINT, f"↳  {record.judge[:160]} → {record.claim_id[:80]}  ·  {record.verdict[:40]}"
            )
            self.screen.quote(record.reasoning, full_text="See claims.jsonl for the full text.")

    def _ledger(self, *, through: int | None = None, final: bool = False) -> None:
        if not self.details:
            return
        # The round event can precede the ledger append. Check its size on
        # idle polls too, without parsing a large unchanged ledger every tick.
        try:
            fd = secure_open_read(self.path, root=self.root)
            try:
                size = os.fstat(fd).st_size
            finally:
                os.close(fd)
        except FileNotFoundError:
            return
        except OSError as exc:
            raise UsageError(f"cannot inspect ledger {self.path}: {exc}") from exc
        if size != self.last_size or final:
            self.records = read_ledger_records(self.path, root=self.root, live=not final)
            self.last_size = size
        while self.shown < len(self.records):
            record = self.records[self.shown]
            if through is not None and record.round > through:
                break
            self._record(record)
            self.shown += 1
        self.screen.stream.flush()

    def event(self, event: EventRecord) -> None:
        data = event.payload
        self.last_notice = time.monotonic()
        self.last_event = datetime.fromisoformat(event.timestamp).timestamp()
        stamp = event.timestamp[11:19] + "Z"
        status = data["status"]
        if event.type == "run_started":
            self.started = self.last_event
            self._line(_SKY, f"{stamp}   ◆  {data['mode']}  ·  {data['profile']}")
        elif event.type == "friend_activity":
            name = str(data["friend"])
            if "lens" in data:
                self.roles[name] = str(data["lens"])
            self.active[name] = str(status)
            shade = {"waiting": _MUTED, "judging": _PEACH, "reviewing": _SKY}[str(status)]
            self._line(shade, f"{stamp}   R{data['round']}  ·  {self._label(name)}  {status}")
        elif event.type == "run_finished":
            self._ledger(final=True)
            self._line(_SKY, f"{stamp}   ◆  {status}  ·  {data['next_action']}")
        elif event.type == "round_finished":
            self.active.clear()
            number = data["round"]
            assert isinstance(number, int)
            self._line(_SKY, f"{stamp}   ── Round {number}  ·  {status}")
            self._ledger(through=number)
        else:
            self.active.pop(str(data["friend"]), None)
            duration = data["duration_s"]
            assert isinstance(duration, (int, float))
            self._line(
                _MINT if status == "succeeded" else _PEACH,
                f"{stamp}   R{data['round']}  ·  {self._label(str(data['friend']))}  {status}  ·  {format_duration(duration)}",
            )

    def _label(self, name: str) -> str:
        role = self.roles.get(name)
        return f"{role}  ·  {name}" if role else name

    def _activity(self, elapsed: str, quiet: str) -> str:
        prefix = f"LIVE  {elapsed}   ·   "
        if not self.active:
            return prefix + f"last event {quiet} ago"
        groups: dict[str, list[str]] = {}
        for name, phase in self.active.items():
            groups.setdefault(phase, []).append(self._label(name))
        return prefix + "  ·  ".join(
            f"{phase}  {', '.join(names)}" for phase, names in groups.items()
        )

    def tick(self) -> None:
        self._ledger()
        now = time.time()
        elapsed = format_duration(max(0, now - self.started))
        quiet = format_duration(max(0, now - self.last_event))
        label = self._activity(elapsed, quiet)
        if time.monotonic() - self.last_notice >= 15:
            self._line(_MUTED, label)
            self.last_notice = time.monotonic()
        if self.screen.color:
            frames = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏" if self.screen.stream.encoding == "utf-8" else "|/-\\"
            frame = frames[int(time.monotonic() * 4) % len(frames)]
            width = max(0, shutil.get_terminal_size().columns - 1)
            if self.active and len(label) + 5 > width:
                phases = Counter(self.active.values())
                counts = [f"{count} {phase}" for phase, count in phases.items()]
                label = f"LIVE  {elapsed}   ·   " + "  ·  ".join(counts)
            line = self.screen.paint(_SKY, f"  {frame}  {label}"[:width])
            print("\r\033[K" + line, end="", file=self.screen.stream, flush=True)
            self.ticking = True


def follow(
    run_dir: Path, *, root: Path, summary: dict[str, object], details: bool, machine: bool
) -> int:
    events_path = run_dir / "events.jsonl"
    if not secure_regular_exists(events_path, root=root):
        print("afriend: live events unavailable; status cannot watch this run.", file=sys.stderr)
        return 0
    rich = details or (not machine and sys.stderr.isatty() and sys.stdout.isatty())
    view = ReviewWatch(run_dir, root=root, details=details) if rich else None
    try:
        if view is not None:
            if summary["state"] != "live":
                for event in _latest_invocation(_read_events(events_path, root=root)):
                    view.event(event)
                if summary["state"] == "interrupted":
                    raise WatchInterrupted
                return 0
            try:
                for event in watch_events(
                    events_path,
                    root=root,
                    writer_alive=lambda: _writer_alive(run_dir, root=root),
                    on_idle=view.tick,
                ):
                    view.event(event)
            finally:
                view.clear()
        elif summary["state"] == "interrupted":
            raise WatchInterrupted
        elif summary["state"] == "live":
            for event in watch_events(
                events_path,
                root=root,
                start_at_end=True,
                writer_alive=lambda: _writer_alive(run_dir, root=root),
            ):
                safe_type = sanitize_display(event.type)
                safe_payload = sanitize_display(str(dict(event.payload)))
                print(f"afriend: {safe_type} {safe_payload}", file=sys.stderr)
    except KeyboardInterrupt:
        return 130
    except WatchInterrupted:
        if view is not None:
            # Recover complete records appended after the last event. A
            # killed writer may also have left a partial final line.
            view._ledger()
        print(_interrupted_note(run_dir.name, summarize(run_dir, root=root)), file=sys.stderr)
        return 1
    return 0


def _interrupted_note(run_id: str, summary: dict[str, object]) -> str:
    step = interrupted_next_step(run_id, summary["next_action"] == "resume")
    return f"afriend: {run_id} interrupted: its writer exited without run_finished; {step}"
