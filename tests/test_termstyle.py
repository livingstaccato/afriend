"""Tests for TTY-only color and spacing helpers and compatibility with non-TTY output."""

from __future__ import annotations

import io
import re

import pytest

from afriend import termstyle
from afriend.commands import status as status_cmd
from afriend.progress import Progress

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


class _FakeTTY(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_wants_color_respects_tty_no_color_and_dumb_term(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")

    assert termstyle.wants_color(_FakeTTY()) is True
    assert termstyle.wants_color(io.StringIO()) is False
    assert termstyle.wants_color(None) is False

    monkeypatch.setenv("NO_COLOR", "1")
    assert termstyle.wants_color(_FakeTTY()) is False

    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "dumb")
    assert termstyle.wants_color(_FakeTTY()) is False


def test_paint_and_badges_degrade_to_plain_text_when_disabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COLORTERM", "truecolor")
    assert termstyle.paint("ready", termstyle.MINT, enabled=False) == "ready"
    assert termstyle.severity_badge("high", enabled=False) == "[high]"
    assert termstyle.status_badge("deadlocked", enabled=False) == "deadlocked"

    colored_high = termstyle.severity_badge("high", enabled=True)
    assert "\033[" in colored_high
    assert "high" in _ANSI_RE.sub("", colored_high)

    colored_deadlocked = termstyle.status_badge("deadlocked", enabled=True)
    assert "\033[" in colored_deadlocked
    assert _ANSI_RE.sub("", colored_deadlocked) == "deadlocked"


def test_status_pretty_render_adds_color_and_spacing_without_losing_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COLORTERM", "truecolor")
    summary: dict[str, object] = {
        "run_id": "run-demo",
        "state": "terminal",
        "outcome": "incomplete",
        "mode": "crossexam",
        "profile": "quick",
        "scope": "repo",
        "claims": {"total": 2, "by_status": {"pending": 2}},
        "triage": {
            "final_findings": [
                {"id": "c-0001@1", "severity": "high", "status": "settled-upheld"},
                {"id": "c-0002@1", "severity": "medium", "status": "deadlocked"},
            ],
            "unresolved_count": 2,
        },
        "next_action": "inspect_report",
        "rounds": {"current": 2, "final": 2},
        "qualification": {"policy": "cross-provider", "qualified": True},
        "friends": {
            "total": 2,
            "finished": 2,
            "rows": [
                {"name": "codex-security-0", "status": "succeeded", "scope": "repo", "round": 2}
            ],
        },
        "review_completeness": None,
        "downgrades": [],
    }
    plain = status_cmd._render(summary, color=False)
    pretty = status_cmd._render(summary, color=True)

    assert "\033[" not in plain
    assert "\033[" in pretty
    stripped = _ANSI_RE.sub("", pretty)
    assert "run-demo" in stripped
    assert "c-0001@1" in stripped
    assert "deadlocked" in stripped
    assert "codex-security-0" in stripped
    assert "\n\n" in stripped


def test_progress_uses_spaced_colored_output_on_tty_and_plain_on_pipe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("COLORTERM", "truecolor")

    pipe = io.StringIO()
    p_plain = Progress(stream=pipe)
    p_plain.round_started(1, "critique", ["codex-security-0"])
    p_plain.friend_dispatched("codex-security-0", 60)
    p_plain.friend_finished("codex-security-0", "answered with 3 claims", succeeded=True)
    p_plain.round_finished(1, "1/1 friends answered, 3 claims")
    p_plain.close()
    assert "\033[" not in pipe.getvalue()
    assert "afriend: round 1 (critique):" in pipe.getvalue()

    tty = _FakeTTY()
    p_tty = Progress(stream=tty)
    p_tty.round_started(1, "critique", ["codex-security-0"])
    p_tty.friend_dispatched("codex-security-0", 60)
    p_tty.friend_finished("codex-security-0", "answered with 3 claims", succeeded=True)
    p_tty.round_finished(1, "1/1 friends answered, 3 claims")
    p_tty.close()
    assert "\033[" in tty.getvalue()
    clean = _ANSI_RE.sub("", tty.getvalue())
    assert "Round 1 (critique)" in clean
    assert "✓ codex-security-0 answered with 3 claims" in clean
