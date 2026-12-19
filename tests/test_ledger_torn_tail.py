"""A crash mid-append must not make the whole ledger unreadable."""

import json
import os

import pytest
from test_ledger import make_claim

from afriend.errors import UsageError
from afriend.ledger import Ledger, record_to_dict


def _quarantine(path):
    return path.with_name(path.name + ".torn")


def test_torn_final_line_is_ignored_and_quarantined_before_next_append(tmp_path):
    path = tmp_path / "claims.jsonl"
    ledger = Ledger(path)
    first = make_claim()
    ledger.append(first)
    torn = json.dumps(record_to_dict(make_claim(id="c-0002@1"))).encode()[:40]
    with path.open("ab") as handle:
        handle.write(torn)

    assert list(ledger.records()) == [first]

    second = make_claim(id="c-0003@1")
    ledger.append(second)

    assert list(ledger.records()) == [first, second]
    assert _quarantine(path).read_bytes() == torn + b"\n"
    assert path.read_bytes().endswith(b"\n")
    assert torn not in path.read_bytes()


def test_torn_line_split_mid_utf8_sequence_is_a_torn_tail(tmp_path):
    path = tmp_path / "claims.jsonl"
    ledger = Ledger(path)
    first = make_claim()
    ledger.append(first)
    encoded = json.dumps(record_to_dict(make_claim(claim="caf\u00e9")), ensure_ascii=False)
    raw = encoded.encode("utf-8")
    cut = raw.index("\u00e9".encode()) + 1
    with path.open("ab") as handle:
        handle.write(raw[:cut])

    assert list(ledger.records()) == [first]


def test_complete_final_record_missing_only_its_newline_is_kept(tmp_path):
    path = tmp_path / "claims.jsonl"
    ledger = Ledger(path)
    first = make_claim()
    ledger.append(first)
    second = make_claim(id="c-0002@1")
    with path.open("ab") as handle:
        handle.write(json.dumps(record_to_dict(second)).encode())

    assert list(ledger.records()) == [first, second]
    third = make_claim(id="c-0003@1")
    ledger.append(third)
    assert list(ledger.records()) == [first, second, third]
    assert not _quarantine(path).exists()


def test_torn_line_that_is_not_last_is_still_an_error(tmp_path):
    path = tmp_path / "claims.jsonl"
    valid = json.dumps(record_to_dict(make_claim()))
    path.write_text(f"{valid}\n{valid[:30]}{valid}\n")
    with pytest.raises(UsageError, match=r"claims\.jsonl:2: malformed JSON"):
        list(Ledger(path).records())


def test_terminated_malformed_final_line_is_still_an_error(tmp_path):
    path = tmp_path / "claims.jsonl"
    valid = json.dumps(record_to_dict(make_claim()))
    path.write_text(f"{valid}\n{valid[:30]}\n")
    with pytest.raises(UsageError, match=r"claims\.jsonl:2: malformed JSON"):
        list(Ledger(path).records())


def test_failed_write_mid_append_is_rolled_back(monkeypatch, tmp_path):
    path = tmp_path / "claims.jsonl"
    ledger = Ledger(path)
    first = make_claim()
    ledger.append(first)
    before = path.read_bytes()
    real_write = os.write
    calls = []

    def write_then_fail(fd, data):
        calls.append(len(data))
        if len(calls) == 1:
            return real_write(fd, bytes(data[:25]))
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(os, "write", write_then_fail)
    with pytest.raises(OSError, match="No space left"):
        ledger.append(make_claim(id="c-0002@1"))
    monkeypatch.setattr(os, "write", real_write)

    assert calls[0] > 25
    assert path.read_bytes() == before
    assert list(ledger.records()) == [first]
    third = make_claim(id="c-0003@1")
    ledger.append(third)
    assert list(ledger.records()) == [first, third]
    assert not _quarantine(path).exists()


def test_failed_fsync_after_append_is_rolled_back(monkeypatch, tmp_path):
    path = tmp_path / "claims.jsonl"
    ledger = Ledger(path)
    first = make_claim()
    ledger.append(first)
    before = path.read_bytes()
    real_fsync = os.fsync
    state = {"failed": False}

    def fail_once(fd):
        if not state["failed"]:
            state["failed"] = True
            raise OSError("disk refused sync")
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", fail_once)
    with pytest.raises(OSError, match="disk refused sync"):
        ledger.append(make_claim(id="c-0002@1"))
    assert path.read_bytes() == before


def test_resolve_discovery_reader_also_skips_only_a_torn_final_line(tmp_path):
    from afriend.commands.resolve import _read_discovery_records

    path = tmp_path / "claims.jsonl"
    first = make_claim()
    Ledger(path).append(first)
    valid = json.dumps(record_to_dict(make_claim(id="c-0002@1")))
    with path.open("a") as handle:
        handle.write(valid[:30])
    assert _read_discovery_records(path, run_dir=tmp_path) == [first]

    path.write_text(f"{valid[:30]}\n{valid}\n")
    with pytest.raises(UsageError, match=r"claims\.jsonl:1: invalid ledger record"):
        _read_discovery_records(path, run_dir=tmp_path)
