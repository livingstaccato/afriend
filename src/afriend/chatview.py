"""Truecolor conversation frames. All gestures and playback stay in this viewer."""

from dataclasses import dataclass, field
from datetime import datetime
import math
import re
import textwrap
import unicodedata

from .chat.common import EFFECTS, PAGE, Fields
from .chat.watch import Batch
from .chatdisplay import _count, _name, _safe, _speakers, _voice

_BG = 0x0B1020
_BAR = 0x151E35
_TEXT = 0xF1F6FF
_MUTED = 0xA6B7D6
_BLUE = 0x6CB9FF
_MINT = 0x5BE6BD
_PINK = 0xFF81AB
_PALETTE = (_BLUE, 0xFFB084, _MINT, 0xC0AAFF, _PINK, 0xFFDC76)
_LANES = {
    "handoff": ("↗ Handoff", 0xFFB084),
    "peer_review": ("◇ Peer review", _MINT),
    "run": ("◆ Review", 0xC0AAFF),
}
_CLAIM_BADGES: dict[str, tuple[str, int]] = {
    "high": ("▲ High", _PINK),
    "medium": ("◆ Medium", 0xFFB084),
    "low": ("◇ Low", _BLUE),
}
_VERDICT_LABELS: dict[str, str] = {
    "upheld": "Upheld",
    "refuted": "Refuted",
    "amended": "Amended",
    "unproven": "Unproven",
    "out-of-scope": "Out of scope",
}
_DURATION = 1.35
_SGR = re.compile(r"\033\[[0-9;]*m")
_MOUSE = re.compile(r"\033\[<0;(\d+);(\d+)([Mm])")


def _ink(rgb: int, *, bg: bool = False) -> str:
    return f"\033[{48 if bg else 38};2;{rgb >> 16};{rgb >> 8 & 255};{rgb & 255}m"


def _mix(a: int, b: int, t: float) -> int:
    return sum(round((a >> i & 255) * (1 - t) + (b >> i & 255) * t) << i for i in (0, 8, 16))


def _width(text: str) -> int:
    return sum(
        0
        if unicodedata.category(c) in {"Mn", "Me"}
        else 2
        if unicodedata.east_asian_width(c) in "WF"
        else 1
        for c in _SGR.sub("", text)
    )


def _prefix(text: str, width: int) -> str:
    out = []
    for c in text:
        width -= _width(c)
        if width < 0:
            break
        out.append(c)
    return "".join(out)


def _clip(text: str, width: int) -> str:
    return text if _width(text) <= width else _prefix(text, width - 1) + "…"


def _wrap(body: str, width: int, limit: int) -> list[str]:
    lines = []
    for paragraph in body[:4096].split("\n"):
        for part in textwrap.wrap(_safe(paragraph), width, break_on_hyphens=False) or [""]:
            while _width(part) > width:
                head = _prefix(part, width)
                lines.append(head)
                part = part[len(head) :]
            lines.append(part)
        if len(lines) > limit:
            break
    if len(lines) > limit or len(body) > 4096:
        return [*lines[: limit - 1], "…"]
    return lines


def _run_effect(item: Fields) -> str:
    kind = item.get("kind")
    if kind == "claim":
        if item.get("advisory"):
            return "gentle"
        severity = item.get("severity")
        if severity == "high":
            return "slam"
        if severity == "medium":
            return "spotlight"
        if severity == "low":
            return "gentle"
        return "none"
    if kind == "verdict":
        if item.get("alignment") == "split":
            return "slam"
        verdict = item.get("verdict")
        if verdict == "upheld":
            return "slam" if item.get("severity") == "high" else "spotlight"
        if verdict == "refuted":
            return "confetti" if item.get("alignment") == "agree" else "gentle"
        if verdict == "amended":
            return "spotlight"
        if verdict in {"unproven", "out-of-scope"}:
            return "gentle"
        return "none"
    if kind == "run_finished":
        status = item.get("status")
        if status == "completed" and item.get("next_action") in {"done", "inspect_report"}:
            return "confetti"
        if status in {"failed", "halted", "error"}:
            return "slam"
        return "none"
    if kind == "interrupted":
        return "slam"
    return "none"


def _run_badge(item: Fields, default: tuple[str, int]) -> tuple[str, int]:
    kind = item.get("kind")
    if kind == "claim":
        severity = item.get("severity")
        if isinstance(severity, str) and severity in _CLAIM_BADGES:
            return _CLAIM_BADGES[severity]
        return ("◆ Claim", 0xFFB084)
    if kind == "verdict":
        verdict = item.get("verdict")
        if not isinstance(verdict, str) or verdict not in _VERDICT_LABELS:
            return ("✓ Verdict", _MINT)
        label = _VERDICT_LABELS[verdict]
        alignment = item.get("alignment")
        if alignment == "split":
            return (f"⚡ Split · {label}", _PINK)
        agreed = alignment == "agree"
        if verdict == "upheld":
            color = _PINK if item.get("severity") == "high" else 0xFFB084
            return ("▲ Agreed · Upheld" if agreed else "▲ Upheld", color)
        if verdict == "refuted":
            return ("✓ Agreed · Refuted" if agreed else "✓ Refuted", _MINT)
        if verdict == "amended":
            return ("✎ Agreed · Amended" if agreed else "✎ Amended", 0xFFDC76)
        if verdict == "unproven":
            return ("? Unproven", _MUTED)
        return ("○ Out of scope", _MUTED)
    return default


def effect(item: Fields) -> str:
    chosen = item.get("effect", "auto")
    if chosen != "auto":
        return str(chosen)
    if item.get("category") == "run":
        return _run_effect(item)
    text = item["body"]
    for name, tokens in (
        ("confetti", ("🎉", "🥳", "🎊")),
        ("heart", ("♥", "❤", "💙", "💜", "💕", "💚", "😍", "<3")),
        ("slam", ("!!", "‼", "💥")),
        ("spotlight", ("**", "❗", "🔦")),
        ("gentle", ("✨", "🌙", "…")),
    ):
        if any(t in text for t in tokens):
            return name
    return "none"


@dataclass
class View:
    mode: str
    motion: bool
    scope: str = ""
    outage: str | None = None
    peers: list[Fields] = field(default_factory=list)
    items: list[Fields] = field(default_factory=list)
    hits: dict[int, tuple[int, int, int]] = field(default_factory=dict)
    selected: int = -1
    menu: bool = False
    press: tuple[str, float] | None = None
    playing: str = "none"
    start: float = 0
    activity: dict[str, str] = field(default_factory=dict)
    colors: dict[str, int] = field(
        default_factory=lambda: {"codex": _BLUE, "claude": _PALETTE[1], "omp": _MINT}
    )

    def _color(self, name: str) -> int:
        return self.colors.setdefault(name, _PALETTE[len(self.colors) % len(_PALETTE)])

    def receive(self, batch: Batch, now: float) -> bool:
        first = not self.scope
        changed = first or self.peers != batch.peers or self.outage is not None
        self.outage = None
        self.scope = batch.scope
        self.peers = batch.peers
        if not batch.items:
            return changed
        for item in batch.items:
            if item.get("category") == "run":
                run = item["run_id"]
                if item["kind"] in {"run_finished", "interrupted"}:
                    self.activity.pop(run, None)
                elif item["kind"] not in {"claim", "verdict"}:
                    self.activity[run] = _safe(item["body"])
        follow = self.selected == len(self.items) - 1 and not self.menu and not self.press
        self.items.extend(batch.items)
        dropped = max(0, len(self.items) - PAGE)
        del self.items[:dropped]
        self.selected = max(0, self.selected - dropped)
        for msg in self.items:
            self._color(_speakers(msg)[0])
        if follow:
            self.selected = len(self.items) - 1
            if not first:
                self._play(effect(self.items[-1]), now)
        return True

    def _play(self, name: str, now: float) -> None:
        self.menu = False
        self.start = now
        self.playing = name if self.motion else "none"

    def key(self, key: str, now: float) -> None:
        if not self.items:
            return
        mouse = _MOUSE.fullmatch(key)
        if mouse:
            x, y = int(mouse[1]), int(mouse[2])
            left, right, index = self.hits.get(y, (1, 0, 0))
            msg = self.items[index]["message"] if left <= x <= right else None
            if mouse[3] == "M":
                self.press = (msg, now) if msg else None
            else:
                if self.press and self.press[0] == msg:
                    self.selected = index
                    self.menu = self.motion and now - self.press[1] >= 0.45
                    self.playing = "none"
                self.press = None
        elif key in ("k", "\033[A", "j", "\033[B", "G"):
            step = -1 if key in ("k", "\033[A") else 1
            self.selected = (
                len(self.items) - 1
                if key == "G"
                else min(len(self.items) - 1, max(0, self.selected + step))
            )
            self._play("none", now)
        elif key == "e" and self.motion:
            self.menu = not self.menu
        elif self.menu and key in "12345":
            self._play(EFFECTS[int(key) - 1], now)
        elif key in ("r", "\r", "\n"):
            self._play(effect(self.items[self.selected]), now)

    def _header(self, w: int) -> list[str]:
        name = _clip(_safe(self.scope.partition(":")[2]), max(3, w - 34))
        title = (
            "  ✧ "
            + _ink(_TEXT)
            + "\033[1mafriend\033[22m"
            + _ink(_MUTED)
            + "  /  "
            + _ink(_TEXT)
            + name
        )
        indicator = _ink(_PINK) + "● STALE  " if self.outage else _ink(_MINT) + "● LIVE  "
        status = _ink(_MUTED) + self.mode + "   " + indicator
        if _width(title + status) > w:
            status = indicator
        roster = self._roster(w)
        if not self.peers:
            roster += _ink(_MUTED) + "Waiting for peers…"
        if self.outage:
            hint = "Reconnecting to chat…"
            if self.outage == "recovery_required":
                hint = "Recovery needs a participant checkin · afriend chat checkin --session ID"
            roster = _ink(_PINK) + _clip("  " + hint, w)
        return [_ink(_BLUE) + title + " " * (w - _width(title + status)) + status, roster]

    def _roster(self, w: int) -> str:
        # Drop model, then harness, then role before hiding a speaker.
        for omit in ((), ("model",), ("model", "harness"), ("model", "harness", "role")):
            line = "  "
            for peer in self.peers:
                dot = {"listening": "●", "manual": "○", "away": "◌"}[peer["availability"]]
                label = _name({k: v for k, v in peer.items() if k not in omit})
                token = _ink(self._color(_voice(peer))) + dot + " " + label + "   "
                if _width(line + token) > w - 1:
                    line += "…"
                    break
                line += token
            else:
                return line
        return line

    def _bubble(self, index: int, w: int, h: int, t: float) -> tuple[int, list[str]]:
        item = self.items[index]
        voice, sender, audience = _speakers(item)
        selected = index == self.selected
        color = self._color(voice)
        action = self.playing if selected else "none"
        # Anchor the initiator on the right, with other voices on the left.
        lead = next((msg for msg in self.items if msg.get("category") != "run"), self.items[0])
        right = voice == _speakers(lead)[0]
        wave = math.sin(math.pi * t)
        fade = (1 - t) ** 2 if action == "gentle" else 0
        power = wave if action == "spotlight" else 0
        bounce = round(math.sin(4 * math.pi * t) * 5 * (1 - t) ** 2) if action == "slam" else 0
        inset = max(0, 3 + round(fade * 5) + bounce)
        maximum = min(w - 10, max(32, w * 3 // 4))
        lines = _wrap(item["body"], maximum - 6, min(10, h - 3))
        stamp = datetime.fromtimestamp(item["created"]).strftime("%H:%M:%S")
        route = " → " + audience
        if item["kind"] not in ("message", "reply"):
            route += " · " + item["kind"]
        if item.get("visibility") == "room" and _width(sender + route) > maximum - 16:
            route = " → room" if _width(sender) + 7 <= maximum - 16 else ""
        if _width(sender) > maximum - 16:
            info = item.get("sender_info", {})
            if info.get("role"):
                role = _clip(_safe(info["role"]), max(4, maximum - 19 - _width(voice)))
                sender = f"{role} · {voice}"
        label = _clip(_safe(sender + route), maximum - 16)
        lane = item.get("category", "chat")
        if lane in _LANES:
            badge_text, color = _LANES[lane]
            if lane == "run":
                right = False
                badge_text, color = _run_badge(item, (badge_text, color))
                suffix = _safe(item["run_id"][-8:])
                label = _clip(f"{badge_text} · {suffix} · {sender}", maximum - 16)
            else:
                label = _clip(
                    f"{badge_text} · {_safe(item['kind'])} · {sender} → {audience}", maximum - 16
                )
        width = max(_width(label) + 16, max(map(_width, lines)) + 6)
        left = w - inset - width if right else inset
        if action == "heart":
            color = _mix(color, _PINK, wave)
        border = _mix(_BG, color, 1 if selected else 0.62)
        tint = _mix(_BG, color, 0.19 + 0.22 * power if selected else 0.11)
        text = _mix(_TEXT, tint, fade * 0.85)
        edge = _ink(border)
        top = (
            edge
            + "╭─ "
            + _ink(color)
            + label
            + " "
            + edge
            + "─" * (width - 15 - _width(label))
            + " "
            + _ink(_MUTED)
            + stamp
            + edge
            + " ╮"
        )
        rows = [top]
        for line in lines:
            rows.append(
                edge
                + "│"
                + _ink(tint, bg=True)
                + _ink(text)
                + "  "
                + line
                + " " * (width - 4 - _width(line))
                + _ink(_BG, bg=True)
                + edge
                + "│"
            )
        badge = " ◆ " if selected else "   "
        rows.append(
            edge + "╰" + ("─" * (width - 5) + badge if right else badge + "─" * (width - 5)) + "╯"
        )
        return left, rows

    def _particles(self, w: int, h: int, t: float) -> str:
        if self.playing not in ("heart", "confetti"):
            return ""
        hearts = self.playing == "heart"
        out = []
        for i in range(32):
            u = t * 1.6 - (i % 7) * 0.09
            if not 0 < u < 1:
                continue
            y = 4 + int((1 - u if hearts else u) * (h - 6))
            x = 1 + (i * 37 + int(4 * math.sin(6 * u + i))) % (w - 1)
            left, right, _ = self.hits.get(y, (1, 0, 0))
            if left <= x <= right:
                continue
            rgb = _PINK if hearts else _PALETTE[i % len(_PALETTE)]
            glyph = "♥" if hearts else "✦•◆✧"[i % 4]
            out.append(
                f"\033[{y};{x}H"
                + _ink(_BG, bg=True)
                + _ink(_mix(_BG, rgb, math.sin(math.pi * u)))
                + glyph
            )
        return "".join(out)

    def render(self, columns: int, rows: int, now: float) -> str:
        self.hits.clear()
        if columns < 40 or rows < 12:
            return "\033[H\033[J" + "Resize to 40 x 12"[: max(0, columns - 1)]
        w = columns - 1
        height = rows - 5
        t = min(1.0, (now - self.start) / _DURATION)
        if t >= 1:
            self.playing = "none"
        body = [""] * height
        end = height
        for index in range(self.selected, -1, -1):
            left, bubble = self._bubble(index, w, height, t)
            end -= len(bubble)
            if end < 0:
                break
            for y, line in enumerate(bubble, end):
                body[y] = " " * left + line
                self.hits[y + 4] = (left + 1, left + _width(line), index)
            end -= 1
        if not self.items:
            hint = "Waiting for " + self.mode.lower() + "…"
            body[height // 2] = _ink(_MUTED) + hint.center(w)
        threads = len({item["thread"] for item in self.items if item.get("category") != "run"})
        reviews = {item["run_id"] for item in self.items if item.get("category") == "run"}
        counts = "  " + "   ·   ".join(
            (
                _count(len(self.peers), "peer"),
                _count(len(self.items), "event" if reviews else "message"),
                _count(threads, "thread"),
            )
        )
        if reviews:
            counts += "   ·   " + _count(len(reviews), "run")
        pending = len(self.items) - 1 - self.selected
        if pending:
            counts += f"    ↓ {pending} newer   G latest"
        keys = (
            "  ↑↓ select   " + ("hold / e effects   r replay   " if self.motion else "") + "q quit"
        )
        footer = [_ink(_MUTED) + _clip(counts, w), _ink(_TEXT) + _clip(keys, w)]
        if self.menu:
            choices = [f"{i} {name}" for i, name in enumerate(EFFECTS, 1)]
            footer = [
                _ink(_BLUE) + "  " + "   ".join(choices[:3]),
                _ink(_MINT) + "  " + "   ".join(choices[3:]) + "   e back",
            ]
        activity = ""
        if self.activity:
            run = next(reversed(self.activity))
            activity = _ink(0xC0AAFF) + _clip(f"  ◆ {run[-8:]}   {self.activity[run]}", w)
        lines = [*self._header(w), activity, *body, *footer]
        out = []
        for n, line in enumerate(lines, 1):
            bg = _BAR if n <= 2 or n > rows - 2 else _BG
            out.append(f"\033[{n};1H" + _ink(bg, bg=True) + "\033[K" + line)
        return "".join(out) + self._particles(w, rows, t) + "\033[0m"
