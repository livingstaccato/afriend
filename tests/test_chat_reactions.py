"""Structured finding- and alignment-driven reactions in `afriend chat watch`."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from afriend.chat.timeline import RunFeed, _card
from afriend.chat.watch import Batch
from afriend.chatview import _BLUE, _MINT, _MUTED, _PINK, View, _ink, effect
from afriend.events import EventRecord
from afriend.ledger import Claim, Verdict, record_to_dict


def _event_line(event_type: str, payload: dict[str, object], *, run_id: str = "run-react") -> str:
    return json.dumps(
        EventRecord.create(
            event_type, payload, run_id=run_id, timestamp="2026-09-03T12:00:00Z"
        ).to_dict()
    )


def _claim(
    claim_id: str = "c-0001@1",
    *,
    severity: str = "high",
    advisory: bool = False,
    origin: list[str] | None = None,
    round_no: int = 1,
    text: str = "Missing bounds check",
) -> Claim:
    return Claim(
        id=claim_id,
        supersedes=None,
        origin=origin if origin is not None else ["claude"],
        lens="security",
        round=round_no,
        advisory=advisory,
        severity=severity,
        claim=text,
        location="src/app.py:10",
        evidence="no guard",
        failure_scenario="crash",
        suggested_fix="add guard",
    )


def _verdict(
    claim_id: str = "c-0001@1",
    *,
    judge: str = "codex",
    round_no: int = 2,
    verdict: str = "upheld",
    reasoning: str = "Confirmed by inspection",
    amended_claim: str | None = None,
) -> Verdict:
    return Verdict(
        claim_id=claim_id,
        judge=judge,
        round=round_no,
        verdict=verdict,
        confidence="high",
        evidence_assessment="verified",
        reasoning=reasoning,
        counter_evidence=None,
        amended_claim=amended_claim,
    )


def _write_run(
    root: Path,
    events: list[str],
    records: list[Claim | Verdict],
    *,
    run_id: str = "run-react",
) -> Path:
    run = root / run_id
    run.mkdir(parents=True, exist_ok=True)
    (run / "events.jsonl").write_text("\n".join(events) + "\n", encoding="utf-8")
    (run / "claims.jsonl").write_text(
        "".join(json.dumps(record_to_dict(r)) + "\n" for r in records),
        encoding="utf-8",
    )
    return run


def _run_item(kind: str, **extra: object) -> dict[str, object]:
    base: dict[str, object] = {
        "category": "run",
        "run_id": "run-12345678",
        "kind": kind,
        "sender_name": "codex",
        "recipient_names": [],
        "thread": "run-12345678",
        "message": "run-12345678/item/0",
        "created": 1_700_000_000,
        "body": "Sample body",
        "effect": "auto",
        "visibility": "observer",
    }
    base.update(extra)
    return base


def _bubble_top(item: dict[str, object]) -> str:
    view = View("Session + reviews", motion=True)
    view.receive(Batch("named:demo", [], [item]), 0)
    _, rows = view._bubble(0, 120, 30, 0.0)
    return rows[0]


def test_card_defaults_effect_to_auto_and_attaches_metadata():
    plain = _card("run-1", "k", 100, "run_started", "afriend", "report · quick")
    assert plain["effect"] == "auto"

    with_meta = _card(
        "run-1",
        "k",
        100,
        "claim",
        "claude",
        "high · c-0001@1",
        meta={"severity": "high", "advisory": False, "corroborated": True},
    )
    assert with_meta["effect"] == "auto"
    assert with_meta["severity"] == "high"
    assert with_meta["advisory"] is False
    assert with_meta["corroborated"] is True


def test_timeline_claim_and_run_finished_metadata(tmp_path, monkeypatch):
    monkeypatch.setattr("afriend.chat.timeline._writer_alive", lambda *a, **kw: True)
    root = tmp_path / "runs"
    events = [
        _event_line("run_started", {"mode": "crossexam", "profile": "quick", "status": "started"}),
        _event_line("round_finished", {"round": 1, "status": "completed"}),
        _event_line("run_finished", {"status": "completed", "next_action": "inspect_report"}),
    ]
    records: list[Claim | Verdict] = [
        _claim("c-0001@1", severity="high", advisory=False, origin=["claude", "omp"]),
        _claim("c-0002@1", severity="medium", advisory=True, origin=["codex"]),
        _claim("c-0003@1", severity="low", advisory=False, origin=["omp"]),
    ]
    run = _write_run(root, events, records)
    feed = RunFeed(run, root, details=True)
    items = feed.poll()

    assert all(item["effect"] == "auto" for item in items)

    claims = [item for item in items if item["kind"] == "claim"]
    assert [(c["severity"], c["advisory"], c["corroborated"]) for c in claims] == [
        ("high", False, True),
        ("medium", True, False),
        ("low", False, False),
    ]

    finished = [item for item in items if item["kind"] == "run_finished"]
    assert len(finished) == 1
    assert finished[0]["status"] == "completed"
    assert finished[0]["next_action"] == "inspect_report"


def test_timeline_verdict_alignment_and_severity_across_polls(tmp_path, monkeypatch):
    monkeypatch.setattr("afriend.chat.timeline._writer_alive", lambda *a, **kw: True)
    root = tmp_path / "runs"
    events = [
        _event_line("run_started", {"mode": "crossexam", "profile": "quick", "status": "started"}),
        _event_line("round_finished", {"round": 1, "status": "completed"}),
    ]
    c1 = _claim("c-0001@1", severity="high", round_no=1)
    v1 = _verdict("c-0001@1", judge="codex", round_no=2, verdict="upheld")
    v2 = _verdict("c-0001@1", judge="omp", round_no=2, verdict="upheld")
    v3 = _verdict("c-0001@1", judge="kimi", round_no=2, verdict="refuted")
    v_orphan = _verdict("c-9999@1", judge="codex", round_no=2, verdict="refuted")

    run = _write_run(root, events, [c1])
    feed = RunFeed(run, root, details=True)
    first_batch = feed.poll()
    assert [item["kind"] for item in first_batch] == ["run_started", "round_finished", "claim"]

    # Poll 2: first judge ruling on (c-0001@1, 2) -> alignment None, severity "high"
    (run / "claims.jsonl").write_text(
        "".join(json.dumps(record_to_dict(r)) + "\n" for r in (c1, v1)),
        encoding="utf-8",
    )
    second_batch = feed.poll()
    assert len(second_batch) == 1
    assert second_batch[0]["verdict"] == "upheld"
    assert second_batch[0]["severity"] == "high"
    assert second_batch[0]["alignment"] is None

    # Poll 3: second judge agrees, third judge splits, plus orphan verdict without prior claim
    (run / "claims.jsonl").write_text(
        "".join(json.dumps(record_to_dict(r)) + "\n" for r in (c1, v1, v2, v3, v_orphan)),
        encoding="utf-8",
    )
    third_batch = feed.poll()
    assert [(v["verdict"], v["severity"], v["alignment"]) for v in third_batch] == [
        ("upheld", "high", "agree"),
        ("refuted", "high", "split"),
        ("refuted", None, None),
    ]


def test_timeline_verdict_alignment_amendments_and_rounds(tmp_path, monkeypatch):
    monkeypatch.setattr("afriend.chat.timeline._writer_alive", lambda *a, **kw: True)
    root = tmp_path / "runs"
    events = [
        _event_line("run_started", {"mode": "crossexam", "profile": "quick", "status": "started"}),
        _event_line("run_finished", {"status": "completed", "next_action": "inspect_report"}),
    ]
    records: list[Claim | Verdict] = [
        _claim("c-0001@1", severity="medium", round_no=1),
        # Matching normalized amended wording -> agree
        _verdict(
            "c-0001@1",
            judge="codex",
            round_no=2,
            verdict="amended",
            amended_claim="Validate input\r\n",
        ),
        _verdict(
            "c-0001@1",
            judge="omp",
            round_no=2,
            verdict="amended",
            amended_claim="  Validate input  ",
        ),
        # New round resets per-(claim_id, round) alignment
        _verdict(
            "c-0001@1",
            judge="codex",
            round_no=3,
            verdict="amended",
            amended_claim="Fix A",
        ),
        _verdict(
            "c-0001@1",
            judge="omp",
            round_no=3,
            verdict="amended",
            amended_claim="Fix B",
        ),
        # Empty amendments must count as split, matching verdicts._amendments_agree
        _claim("c-0002@1", severity="low", round_no=1),
        _verdict("c-0002@1", judge="codex", round_no=2, verdict="amended", amended_claim="   "),
        _verdict("c-0002@1", judge="omp", round_no=2, verdict="amended", amended_claim=""),
    ]
    run = _write_run(root, events, records)
    items = RunFeed(run, root, details=True).poll()
    verdicts = [item for item in items if item["kind"] == "verdict"]
    assert [v["alignment"] for v in verdicts] == [
        None,
        "agree",
        None,
        "split",
        None,
        "split",
    ]


@pytest.mark.parametrize(
    ("item", "expected"),
    [
        # Explicit overrides always win
        (_run_item("claim", severity="high", advisory=False, effect="none"), "none"),
        (_run_item("claim", severity="low", advisory=False, effect="heart"), "heart"),
        (_run_item("verdict", verdict="refuted", alignment="agree", effect="slam"), "slam"),
        # Claims
        (_run_item("claim", severity="high", advisory=False), "slam"),
        (_run_item("claim", severity="medium", advisory=False), "spotlight"),
        (_run_item("claim", severity="low", advisory=False), "gentle"),
        (_run_item("claim", severity="high", advisory=True), "gentle"),
        (_run_item("claim", severity="medium", advisory=True), "gentle"),
        (_run_item("claim", severity="low", advisory=True), "gentle"),
        # Run claim body punctuation/emoji never triggers chat fallback
        (_run_item("claim", body="Celebrate!! 🎉"), "none"),
        # Verdicts
        (_run_item("verdict", verdict="refuted", severity="low", alignment="split"), "slam"),
        (_run_item("verdict", verdict="upheld", severity="low", alignment="split"), "slam"),
        (_run_item("verdict", verdict="amended", severity="medium", alignment="split"), "slam"),
        (_run_item("verdict", verdict="upheld", severity="high", alignment=None), "slam"),
        (_run_item("verdict", verdict="upheld", severity="high", alignment="agree"), "slam"),
        (_run_item("verdict", verdict="upheld", severity="medium", alignment=None), "spotlight"),
        (_run_item("verdict", verdict="upheld", severity="low", alignment="agree"), "spotlight"),
        (_run_item("verdict", verdict="upheld", severity=None, alignment=None), "spotlight"),
        (_run_item("verdict", verdict="refuted", severity="high", alignment="agree"), "confetti"),
        (_run_item("verdict", verdict="refuted", severity="high", alignment=None), "gentle"),
        (_run_item("verdict", verdict="amended", severity="high", alignment=None), "spotlight"),
        (_run_item("verdict", verdict="amended", severity="low", alignment="agree"), "spotlight"),
        (_run_item("verdict", verdict="unproven", severity="high", alignment=None), "gentle"),
        (
            _run_item("verdict", verdict="out-of-scope", severity="medium", alignment="agree"),
            "gentle",
        ),
        # Run lifecycle events
        (_run_item("run_finished", status="completed", next_action="done"), "confetti"),
        (_run_item("run_finished", status="completed", next_action="inspect_report"), "confetti"),
        (_run_item("run_finished", status="completed", next_action="resolve"), "none"),
        (_run_item("run_finished", status="failed", next_action="retry"), "slam"),
        (_run_item("run_finished", status="halted", next_action="resume"), "slam"),
        (_run_item("run_finished", status="error", next_action="inspect_report"), "slam"),
        (_run_item("run_finished", status="incomplete", next_action="retry"), "none"),
        (_run_item("interrupted"), "slam"),
        (_run_item("run_started"), "none"),
        (_run_item("round_finished"), "none"),
        (_run_item("friend_activity"), "none"),
    ],
)
def test_effect_mapping_for_run_cards(item, expected):
    assert effect(item) == expected


def test_chat_messages_keep_fallback_and_never_guess_alignment():
    assert effect({"category": "chat", "body": "Shipped 🎉", "effect": "auto"}) == "confetti"
    assert effect({"category": "chat", "body": "Shipped 🎉", "effect": "gentle"}) == "gentle"
    for prose in (
        "I agree with your high severity claim",
        "We are split on this verdict",
        "Upheld and refuted in the same message",
        "run_finished completed done",
    ):
        assert effect({"category": "chat", "body": prose, "effect": "auto"}) == "none"


@pytest.mark.parametrize(
    ("item", "expected_badge", "expected_color"),
    [
        (_run_item("claim", severity="high"), "▲ High", _PINK),
        (_run_item("claim", severity="medium"), "◆ Medium", 0xFFB084),
        (_run_item("claim", severity="low"), "◇ Low", _BLUE),
        (_run_item("claim"), "◆ Claim", 0xFFB084),
        (_run_item("verdict", verdict="upheld", alignment="split"), "⚡ Split · Upheld", _PINK),
        (_run_item("verdict", verdict="refuted", alignment="split"), "⚡ Split · Refuted", _PINK),
        (_run_item("verdict", verdict="amended", alignment="split"), "⚡ Split · Amended", _PINK),
        (
            _run_item("verdict", verdict="out-of-scope", alignment="split"),
            "⚡ Split · Out of scope",
            _PINK,
        ),
        (
            _run_item("verdict", verdict="upheld", severity="high", alignment=None),
            "▲ Upheld",
            _PINK,
        ),
        (
            _run_item("verdict", verdict="upheld", severity="high", alignment="agree"),
            "▲ Agreed · Upheld",
            _PINK,
        ),
        (
            _run_item("verdict", verdict="upheld", severity="medium", alignment=None),
            "▲ Upheld",
            0xFFB084,
        ),
        (
            _run_item("verdict", verdict="upheld", severity="low", alignment="agree"),
            "▲ Agreed · Upheld",
            0xFFB084,
        ),
        (_run_item("verdict", verdict="refuted", alignment=None), "✓ Refuted", _MINT),
        (_run_item("verdict", verdict="refuted", alignment="agree"), "✓ Agreed · Refuted", _MINT),
        (_run_item("verdict", verdict="amended", alignment=None), "✎ Amended", 0xFFDC76),
        (
            _run_item("verdict", verdict="amended", alignment="agree"),
            "✎ Agreed · Amended",
            0xFFDC76,
        ),
        (_run_item("verdict", verdict="unproven", alignment=None), "? Unproven", _MUTED),
        (_run_item("verdict", verdict="out-of-scope", alignment=None), "○ Out of scope", _MUTED),
        # Older verdict card without structured verdict field falls back cleanly
        (_run_item("verdict"), "✓ Verdict", _MINT),
    ],
)
def test_run_bubble_badges_and_colors(item, expected_badge, expected_color):
    top = _bubble_top(item)
    assert expected_badge in top
    assert _ink(expected_color) + expected_badge in top


def test_view_plays_reaction_when_live_verdict_arrives():
    view = View("Session + reviews", motion=True)
    initial = _run_item("run_started", body="crossexam · quick")
    view.receive(Batch("named:demo", [], [initial]), 0.0)
    assert view.playing == "none"

    split_verdict = _run_item("verdict", verdict="refuted", severity="high", alignment="split")
    view.receive(Batch("named:demo", [], [split_verdict]), 1.0)
    assert view.playing == "slam"

    agreed_refute = _run_item("verdict", verdict="refuted", severity="high", alignment="agree")
    view.receive(Batch("named:demo", [], [agreed_refute]), 3.0)
    assert view.playing == "confetti"
