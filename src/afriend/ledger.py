"""Append-only claim ledger.

The ledger is the durable record of what was claimed, who judged it, which
claims were merged, and how anything was resolved. It is append-only so a run
can be replayed and audited; nothing is ever rewritten in place.

The one exception is a torn tail. An append that dies part-way (a crash, a
kill, ENOSPC) can leave an unterminated fragment of its record at the end of
the file. A failed append in this process truncates back to where it began;
a fragment a dead process left behind is skipped by readers and, before the
next append, moved aside to `<ledger>.torn` so the complete prefix stays
readable. Only the FINAL, unterminated line gets that treatment: a malformed
line anywhere else is still corruption and still an error.
"""

from collections.abc import Iterator
import contextlib
from dataclasses import asdict, dataclass, fields
import json
import os
from pathlib import Path
from typing import Any, cast

from . import filelock
from .errors import UsageError
from .outcomes import json_node_count
from .secureio import secure_mkdir, secure_open_append, secure_open_read, secure_sync_directory


@dataclass(frozen=True)
class Claim:
    id: str
    supersedes: str | None
    origin: list[str]
    lens: str
    round: int
    advisory: bool
    severity: str
    claim: str
    location: str | None
    evidence: str
    failure_scenario: str
    suggested_fix: str


@dataclass(frozen=True)
class Verdict:
    claim_id: str
    judge: str
    round: int
    verdict: str
    confidence: str
    evidence_assessment: str
    reasoning: str
    counter_evidence: str | None
    amended_claim: str | None


@dataclass(frozen=True)
class Alias:
    canonical: str
    duplicate: str
    round: int
    source: str
    rationale: str


@dataclass(frozen=True)
class Resolution:
    claim_id: str
    disposition: str
    author: str
    evidence: str
    round: int
    verified: str


Record = Claim | Verdict | Alias | Resolution

_TYPE_NAMES: dict[type, str] = {
    Claim: "claim",
    Verdict: "verdict",
    Alias: "alias",
    Resolution: "resolution",
}
_BY_NAME = {name: cls for cls, name in _TYPE_NAMES.items()}

_FIELD_TYPES: dict[str, dict[str, tuple[type, ...]]] = {
    "claim": {
        "id": (str,),
        "supersedes": (str, type(None)),
        "origin": (list,),
        "lens": (str,),
        "round": (int,),
        "advisory": (bool,),
        "severity": (str,),
        "claim": (str,),
        "location": (str, type(None)),
        "evidence": (str,),
        "failure_scenario": (str,),
        "suggested_fix": (str,),
    },
    "verdict": {
        "claim_id": (str,),
        "judge": (str,),
        "round": (int,),
        "verdict": (str,),
        "confidence": (str,),
        "evidence_assessment": (str,),
        "reasoning": (str,),
        "counter_evidence": (str, type(None)),
        "amended_claim": (str, type(None)),
    },
    "alias": {
        "canonical": (str,),
        "duplicate": (str,),
        "round": (int,),
        "source": (str,),
        "rationale": (str,),
    },
    "resolution": {
        "claim_id": (str,),
        "disposition": (str,),
        "author": (str,),
        "evidence": (str,),
        "round": (int,),
        "verified": (str,),
    },
}

MAX_LEDGER_BYTES = 128 * 1024 * 1024
MAX_LEDGER_LINE_BYTES = 8 * 1024 * 1024
_READ_CHUNK = 64 * 1024


def record_to_dict(record: Record) -> dict[str, Any]:
    payload = asdict(record)
    payload["type"] = _TYPE_NAMES[type(record)]
    return payload


def record_from_dict(payload: dict[str, Any]) -> Record:
    if not isinstance(payload, dict):
        raise UsageError(f"ledger record must be a dict, got {type(payload).__name__}")

    kind = payload.get("type")
    if not isinstance(kind, str):
        raise UsageError(f"ledger record has a missing or non-string 'type': {kind!r}")
    cls = _BY_NAME.get(kind)
    if cls is None:
        raise UsageError(f"unknown ledger record type: {kind!r}")

    known = {f.name for f in fields(cls)}
    expected = known | {"type"}
    unexpected = set(payload) - expected
    if unexpected:
        raise UsageError(f"malformed {kind!r} record: unexpected keys {sorted(unexpected)}")
    missing = known - set(payload)
    if missing:
        raise UsageError(f"malformed {kind!r} record: missing keys {sorted(missing)}")
    filtered = {k: payload[k] for k in known}
    for field, expected_types in _FIELD_TYPES[kind].items():
        value = filtered[field]
        if type(value) not in expected_types:
            names = " or ".join(item.__name__ for item in expected_types)
            raise UsageError(
                f"malformed {kind!r} record: {field} must be {names}, got {type(value).__name__}"
            )
    if kind == "claim" and not all(type(value) is str for value in filtered["origin"]):
        raise UsageError("malformed 'claim' record: origin must contain only strings")

    try:
        return cast(Record, cls(**filtered))
    except TypeError as e:
        raise UsageError(f"malformed {kind!r} record: {e}") from e


class Ledger:
    """A JSONL file of ledger records, read and written in append order."""

    def __init__(self, path: Path, *, root: Path | None = None) -> None:
        self.path = Path(path)
        if root is None:
            secure_mkdir(self.path.parent, parents=True, exist_ok=True)
            self.root = self.path.parent
        else:
            self.root = Path(root)
            secure_mkdir(self.path.parent, parents=True, exist_ok=True, root=self.root)

    def _encode_checked(self, record: Record) -> tuple[bytes | None, str | None]:
        payload = record_to_dict(record)
        encoded = (json.dumps(payload, sort_keys=True) + "\n").encode("utf-8")
        if len(encoded) > MAX_LEDGER_LINE_BYTES:
            return None, (
                f"a {len(encoded)}-byte ledger record exceeds the {MAX_LEDGER_LINE_BYTES}-byte "
                "line limit, and a longer line would make the whole ledger unreadable "
                "rather than just this record"
            )
        try:
            json_node_count(payload, "ledger record")
        except (RecursionError, TypeError, ValueError) as exc:
            return None, (
                f"the reader would reject this ledger record: {exc}. Appending it would "
                "make the whole ledger unreadable, not just this record."
            )
        return encoded, None

    def rejection_reason(self, record: Record) -> str | None:
        """Why `append` would refuse `record`, or None if it would accept it."""
        _encoded, reason = self._encode_checked(record)
        return reason

    def append(self, record: Record) -> None:
        encoded, reason = self._encode_checked(record)
        if reason is not None or encoded is None:
            raise UsageError(f"refusing to append a ledger record: {reason}")
        # A sidecar lock rather than the ledger itself: on Windows the lock
        # is a mandatory byte-range lock, which would fail a concurrent
        # reader of the ledger's first byte.
        lock_fd = secure_open_append(self._lock_path(), root=self.root)
        try:
            filelock.lock_exclusive(lock_fd)
            fd = secure_open_append(self.path, root=self.root)
            try:
                # secure_open_append already applies FILE_MODE (0o600) itself
                # on POSIX; this used to redo it here too, which is what
                # crashed on Windows (no os.fchmod there) for a call that was
                # always redundant.
                prefix = self._settle_torn_tail(fd)
                start = os.fstat(fd).st_size
                try:
                    _write_all(fd, prefix + encoded)
                    os.fsync(fd)
                except BaseException:
                    # Never leave this append's partial record behind: the
                    # next reader would otherwise see a torn tail.
                    with contextlib.suppress(OSError):
                        os.ftruncate(fd, start)
                        os.fsync(fd)
                    raise
            finally:
                os.close(fd)
        finally:
            with contextlib.suppress(OSError):
                filelock.unlock(lock_fd)
            os.close(lock_fd)
        with contextlib.suppress(OSError):
            secure_sync_directory(self.path.parent, root=self.root)

    def _lock_path(self) -> Path:
        return self.path.with_name(self.path.name + ".lock")

    def quarantine_path(self) -> Path:
        """Where a torn final fragment is moved before the next append."""
        return self.path.with_name(self.path.name + ".torn")

    def _settle_torn_tail(self, append_fd: int) -> bytes:
        """Make the ledger end on a record boundary; call with the lock held.

        Returns bytes to write ahead of the next record: a newline when the
        unterminated final line is a complete record (or blank) that only
        lost its terminator. A fragment that does not parse is a torn tail:
        it is copied to `quarantine_path()` and truncated away.
        """
        read_fd = secure_open_read(self.path, root=self.root)
        try:
            offset, fragment = _unterminated_tail(read_fd, self.path)
        finally:
            os.close(read_fd)
        if not fragment:
            return b""
        if not fragment.strip():
            return b"\n"
        try:
            self._parse_line(fragment, 0)
        except UsageError:
            pass
        else:
            return b"\n"
        quarantine_fd = secure_open_append(self.quarantine_path(), root=self.root)
        try:
            _write_all(quarantine_fd, fragment + b"\n")
            os.fsync(quarantine_fd)
        finally:
            os.close(quarantine_fd)
        os.ftruncate(append_fd, offset)
        os.fsync(append_fd)
        return b""

    def _parse_line(self, raw: bytes, line_no: int) -> Record:
        try:
            line = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise UsageError(f"{self.path}:{line_no}: ledger must be valid UTF-8") from exc
        try:
            payload = json.loads(line)
        except (json.JSONDecodeError, RecursionError, ValueError) as exc:
            detail = exc.msg if isinstance(exc, json.JSONDecodeError) else str(exc)
            raise UsageError(f"{self.path}:{line_no}: malformed JSON: {detail}") from exc
        try:
            json_node_count(payload, f"ledger record {line_no}")
        except (RecursionError, TypeError, ValueError) as exc:
            raise UsageError(f"{self.path}:{line_no}: JSON bounds exceeded: {exc}") from exc
        try:
            return record_from_dict(payload)
        except UsageError as exc:
            raise UsageError(f"{self.path}:{line_no}: {exc}") from exc

    def records(self) -> Iterator[Record]:
        try:
            descriptor = secure_open_read(self.path, root=self.root)
        except FileNotFoundError:
            return
        except OSError as exc:
            raise UsageError(f"cannot read ledger {self.path}: {exc}") from exc
        try:
            info = os.fstat(descriptor)
            if info.st_size > MAX_LEDGER_BYTES:
                raise UsageError(
                    f"ledger {self.path} file exceeds the {MAX_LEDGER_BYTES}-byte limit"
                )
            lines = _bounded_lines(descriptor, self.path)
            for line_no, (raw, terminated) in enumerate(lines, start=1):
                if not raw.strip():
                    continue
                try:
                    record = self._parse_line(raw, line_no)
                except UsageError:
                    if terminated:
                        raise
                    # An unterminated final line that does not parse is the
                    # torn tail of an append that died part-way: the prefix
                    # is intact, and the next append quarantines it.
                    return
                yield record
        except OSError as exc:
            raise UsageError(f"cannot read ledger {self.path}: {exc}") from exc
        finally:
            os.close(descriptor)

    def claims(self) -> list[Claim]:
        return [r for r in self.records() if isinstance(r, Claim)]

    def aliases(self) -> list[Alias]:
        return [r for r in self.records() if isinstance(r, Alias)]

    def verdicts_for(self, claim_id: str) -> list[Verdict]:
        # Exact match on the versioned id: a verdict on c-0001@1 says nothing
        # about c-0001@2, whose wording a judge may never have seen.
        return [r for r in self.records() if isinstance(r, Verdict) and r.claim_id == claim_id]


def _write_all(descriptor: int, payload: bytes) -> None:
    view = memoryview(payload)
    while view:
        written = os.write(descriptor, view)
        if written <= 0:
            raise OSError("ledger append made no progress")
        view = view[written:]


def _unterminated_tail(descriptor: int, path: Path) -> tuple[int, bytes]:
    """Return the offset and bytes of an unterminated final line, if any."""
    end = os.fstat(descriptor).st_size
    fragment = b""
    while end > 0:
        start = max(0, end - _READ_CHUNK)
        os.lseek(descriptor, start, os.SEEK_SET)
        chunk = b""
        while len(chunk) < end - start:
            piece = os.read(descriptor, end - start - len(chunk))
            if not piece:
                raise OSError(f"ledger {path} shrank while its tail was read")
            chunk += piece
        newline = chunk.rfind(b"\n")
        if newline >= 0:
            return start + newline + 1, chunk[newline + 1 :] + fragment
        fragment = chunk + fragment
        if len(fragment) > MAX_LEDGER_LINE_BYTES:
            raise UsageError(
                f"ledger {path} ends in an unterminated line over the "
                f"{MAX_LEDGER_LINE_BYTES}-byte limit"
            )
        end = start
    return 0, fragment


def _bounded_lines(descriptor: int, path: Path) -> Iterator[tuple[bytes, bool]]:
    """Yield bounded JSONL records, each with whether a newline ended it."""
    pending = bytearray()
    total = 0
    line_no = 1
    while chunk := os.read(descriptor, _READ_CHUNK):
        total += len(chunk)
        if total > MAX_LEDGER_BYTES:
            raise UsageError(f"ledger {path} file exceeds the {MAX_LEDGER_BYTES}-byte limit")
        start = 0
        while True:
            newline = chunk.find(b"\n", start)
            segment = chunk[start:] if newline < 0 else chunk[start:newline]
            if len(pending) + len(segment) > MAX_LEDGER_LINE_BYTES:
                raise UsageError(
                    f"ledger {path} line {line_no} exceeds the {MAX_LEDGER_LINE_BYTES}-byte limit"
                )
            pending.extend(segment)
            if newline < 0:
                break
            yield bytes(pending), True
            pending.clear()
            line_no += 1
            start = newline + 1
    if pending:
        yield bytes(pending), False
