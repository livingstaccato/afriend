"""Combine explicitly selected run files with a read-only chat feed in memory."""

from dataclasses import dataclass
from datetime import datetime
import os
from pathlib import Path

from ..commands.status import _read_events, _writer_alive, find_run, read_ledger_records
from ..errors import UsageError
from ..events import EventRecord
from ..ledger import Claim, Record, Verdict
from ..secureio import secure_open_read
from .common import ChatError, Fields
from .watch import Batch, Watch


def _size(path: Path, root: Path) -> int:
    try:
        fd = secure_open_read(path, root=root)
        try:
            return os.fstat(fd).st_size
        finally:
            os.close(fd)
    except FileNotFoundError:
        return -1
    except OSError as exc:
        raise UsageError(f"Cannot inspect {path.name}: {exc}") from exc


def _card(run: str, key: str, when: int, kind: str, who: str, body: str) -> Fields:
    return dict(
        category="run",
        run_id=run,
        kind=kind,
        sender_name=who[:160],
        recipient_names=[],
        thread=run,
        message=f"{run}/{key}",
        created=when,
        body=body[:4096],
        effect="none",
        visibility="observer",
    )


def _event(event: EventRecord, index: int, when: int) -> Fields:
    data = event.payload
    status = str(data["status"])
    who = str(data.get("friend", "afriend"))
    if event.type == "run_started":
        label = f"{data['mode']} · {data['profile']}"
    elif event.type == "run_finished":
        label = f"{status} · {data['next_action']}"
    elif event.type == "round_finished":
        label = f"Round {data['round']} · {status}"
    else:
        prefix = f"{data['lens']} · " if event.type == "friend_activity" and "lens" in data else ""
        label = f"R{data['round']} · {prefix}{status}"
    return _card(event.run_id, f"event/{index}", when, event.type, who, label)


def _record(run: str, record: Record, index: int, when: int) -> Fields | None:
    if isinstance(record, Claim):
        label = f"{record.severity} · {record.id}" + (" · advisory" if record.advisory else "")
        return _card(
            run,
            f"record/{index}",
            when,
            "claim",
            ", ".join(record.origin),
            f"{label}\n{record.claim}",
        )
    if isinstance(record, Verdict):
        label = f"{record.verdict} → {record.claim_id}"
        return _card(
            run, f"record/{index}", when, "verdict", record.judge, f"{label}\n{record.reasoning}"
        )
    return None


@dataclass
class RunFeed:
    directory: Path
    root: Path
    details: bool
    sizes: tuple[int, int] | None = None
    seen: int = 0
    shown: int = 0
    active: bool = True

    def poll(self) -> list[Fields]:
        path = self.directory / "events.jsonl"
        ledger = self.directory / "claims.jsonl"
        # Probe before reading so a normally exiting writer gets its last event.
        alive = _writer_alive(self.directory, root=self.root) if self.active else None
        sizes = (_size(path, self.root), _size(ledger, self.root) if self.details else -1)
        if sizes == self.sizes and alive is not False:
            return []
        if alive is None:
            alive = _writer_alive(self.directory, root=self.root)
        if sizes[0] < 0:
            raise ChatError("unavailable", "Review lifecycle events unavailable for this run.")
        events = _read_events(path, root=self.root)
        if not events:
            return []
        run = events[0].run_id
        if any(event.run_id != run for event in events) or run != self.directory.name:
            raise ChatError("unavailable", "Review event IDs do not match the selected run.")
        finished = events[-1].type == "run_finished"
        records = (
            read_ledger_records(ledger, root=self.root, live=not finished) if self.details else []
        )
        if len(events) < self.seen or len(records) < self.shown:
            raise ChatError("unavailable", "Review history changed. Restart the watcher.")
        items: list[Fields] = []

        def flush(through: int | None, when: int) -> None:
            while self.shown < len(records):
                record = records[self.shown]
                if through is not None and record.round > through:
                    break
                card = _record(run, record, self.shown, when)
                if card:
                    items.append(card)
                self.shown += 1

        # Ledger records have no timestamp. Use the publishing round boundary.
        for index in range(self.seen, len(events)):
            event = events[index]
            when = int(datetime.fromisoformat(event.timestamp).timestamp())
            if event.type == "run_finished" and index == len(events) - 1:
                flush(None, when)
            items.append(_event(event, index, when))
            if event.type == "round_finished":
                number = event.payload["round"]
                assert isinstance(number, int)
                flush(number, when)
        when = int(datetime.fromisoformat(events[-1].timestamp).timestamp())
        flush(None, when)
        # A resumed run can append a fresh run_started after a terminal event.
        self.active = not finished
        if not finished and not alive:
            items.append(
                _card(
                    run, f"stop/{len(events)}", when, "interrupted", "afriend", "Review interrupted"
                )
            )
            self.active = False
        self.sizes = sizes
        self.seen = len(events)
        return items


class Timeline:
    """Preserve each source's cursor. Review events are never sent to any peer."""

    def __init__(self, chat: Watch, runs: list[str], out: str | None, details: bool) -> None:
        self.chat = chat
        self.session = chat.session
        selected = dict.fromkeys(find_run(run, out) for run in runs)
        self.runs = [RunFeed(directory, root, details) for directory, root in selected]

    def poll(self) -> Batch:
        batch = self.chat.poll()
        items = list(batch.items)
        for run in self.runs:
            items.extend(run.poll())
        items.sort(key=lambda item: item["created"])
        return Batch(batch.scope, batch.peers, items, batch.more)
