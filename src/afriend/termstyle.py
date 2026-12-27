"""Shared TTY-only color and visual hierarchy helpers for interactive CLI output.

Palette mirrors `chatview.py` so `afriend`, `afriend run`, `afriend status`,
`afriend init -i`, `afriend resolve -i`, and `afriend chat watch` feel like
one cohesive tool. Every helper degrades to plain text automatically when the
target stream is not a TTY, `NO_COLOR` is set, or `TERM=dumb`.
"""

from __future__ import annotations

import os
from typing import TextIO

# Palette aligned with chatview.py (truecolor RGB + ANSI-16 fallbacks)
BLUE = (0x6C, 0xB9, 0xFF, "36")
MINT = (0x5B, 0xE6, 0xBD, "32")
AMBER = (0xFF, 0xB0, 0x84, "33")
PINK = (0xFF, 0x81, 0xAB, "31")
GOLD = (0xFF, 0xDC, 0x76, "33")
LAVENDER = (0xC0, 0xAA, 0xFF, "35")
MUTED = (0x8B, 0x9B, 0xB8, "90")

Color = tuple[int, int, int, str]


def wants_color(stream: TextIO | None) -> bool:
    """Return True only when *stream* is a color-capable interactive terminal."""
    if stream is None:
        return False
    if "NO_COLOR" in os.environ or os.getenv("TERM") == "dumb":
        return False
    isatty = getattr(stream, "isatty", None)
    return bool(callable(isatty) and isatty())


def _truecolor() -> bool:
    return os.getenv("COLORTERM", "").lower() in {"truecolor", "24bit"}


def paint(text: str, color: Color, *, enabled: bool, bold: bool = False) -> str:
    """Wrap *text* in ANSI/truecolor escape codes when *enabled* is True."""
    if not enabled:
        return text
    prefix = "1;" if bold else ""
    if _truecolor():
        r, g, b, _ = color
        return f"\033[{prefix}38;2;{r};{g};{b}m{text}\033[0m"
    return f"\033[{prefix}{color[3]}m{text}\033[0m"


def bold(text: str, *, enabled: bool) -> str:
    return f"\033[1m{text}\033[0m" if enabled else text


def dim(text: str, *, enabled: bool) -> str:
    return paint(text, MUTED, enabled=enabled)


def heading(text: str, *, enabled: bool) -> str:
    return paint(text, LAVENDER, enabled=enabled, bold=True)


def rule(width: int = 52, *, enabled: bool) -> str:
    return paint("─" * width, MUTED, enabled=enabled)


def severity_badge(severity: str, *, enabled: bool) -> str:
    """Colored pill for high/medium/low severity on TTYs; plain `[sev]` otherwise."""
    if not enabled:
        return f"[{severity}]"
    if severity == "high":
        return paint("▲ high", PINK, enabled=True, bold=True)
    if severity == "medium":
        return paint("◆ medium", AMBER, enabled=True, bold=True)
    if severity == "low":
        return paint("◇ low", BLUE, enabled=True)
    return paint(severity, MUTED, enabled=True)


def status_badge(status: str, *, enabled: bool) -> str:
    """Color a run, friend, provider, or finding status label."""
    if not enabled:
        return status
    lowered = status.lower()
    if lowered in {"ready", "available", "succeeded", "completed", "settled-upheld", "fixed", "ok"}:
        return paint(status, MINT, enabled=True, bold=lowered in {"completed", "fixed"})
    if lowered in {"incomplete", "not-probed", "amended", "settled-amended", "accepted-risk"}:
        return paint(status, AMBER, enabled=True)
    if lowered in {
        "failed",
        "halted",
        "error",
        "deadlocked",
        "blocked",
        "missing",
        "unavailable",
        "rejected",
    }:
        return paint(status, PINK, enabled=True, bold=lowered in {"deadlocked", "failed", "halted"})
    if lowered in {"disabled", "unproven", "skipped", "host"}:
        return paint(status, MUTED, enabled=True)
    return paint(status, BLUE, enabled=True)
