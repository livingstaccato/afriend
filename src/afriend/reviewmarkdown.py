"""Markdown safety helpers for text that models wrote and humans will read.

Claim titles, evidence, failure scenarios and locations are untrusted. Before
they enter Markdown posted on GitHub or GitLab they pass through `safe_text`
(or `safe_cell` inside a table), so the only raw Markdown or HTML in a posted
comment is afriend's own template.
"""

from __future__ import annotations

import re

_ZWJ = "\u200d"

# A bare URL: a scheme (or a leading www.) up to the next whitespace or angle
# bracket. Trailing punctuation, closing brackets and emphasis markers are not
# part of it. Only alphanumerics and `/` block a match when they come right
# before it: GFM also autolinks after `_`, `*`, `~` and `(`.
_URL = re.compile(r"(?<![A-Za-z0-9/])(?:(?:https?|ftp)://|www\.)[^\s<>]+", re.IGNORECASE)
_URL_TRAILING = ".,;:!?'\")]}*_~"
# Mentions (@user), GitHub/GitLab references (#12, !34), and GitLab's &epic,
# ~label and %milestone references. `&` only before a digit, so the `&lt;` and
# `&gt;` entities written by `_escape_plain` stay intact.
_MENTION = re.compile(r"@(?=\w)|[#!&](?=\d)|[~%](?=[\w\"])")
# A GitLab quick action is a line starting with `/` (after optional spaces).
_QUICK_ACTION = re.compile(r"(\A|(?<=[\r\n]))([ \t]*)/")
_LINE_BREAKS = re.compile(r"\r\n|\r|\n")


def code_span(value: str) -> str:
    """Render a path or identifier as one conservative Markdown code span."""
    rendered = value.replace("`", "'").replace("\n", " ").replace("\r", " ")
    return f"`{rendered}`"


def truncate(value: str, limit: int, note: str) -> str:
    """Cut `value` to `limit` characters and append `note` when it was longer."""
    if len(value) <= limit:
        return value
    return value[:limit] + note


def _escape_plain(segment: str) -> str:
    """Neutralise Markdown, HTML, mentions and references in non-URL text."""
    escaped = (
        segment.replace("\\", "\\\\")
        .replace("`", "\\`")
        .replace("[", "\\[")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )
    return _MENTION.sub(lambda match: match.group(0) + _ZWJ, escaped)


def safe_text(value: str) -> str:
    """Make untrusted text inert when embedded in GitHub/GitLab Markdown.

    Mentions and issue/MR references get a zero-width joiner, HTML is escaped,
    `[` is escaped so no link or image can form, and bare URLs become code
    spans. A line starting with `/` and GitLab `~label`/`%milestone`/`&epic`
    references are neutralised so GitLab runs no quick action and links
    nothing. Backslashes and backticks are escaped so model text cannot undo the
    escaping or open a code span across afriend's own template.
    """
    value = _QUICK_ACTION.sub(lambda match: f"{match.group(2)}{_ZWJ}/", value)
    parts: list[str] = []
    position = 0
    for match in _URL.finditer(value):
        url = match.group(0)
        url = url[: len(url.rstrip(_URL_TRAILING))]
        if not url:
            continue
        end = match.start() + len(url)
        parts.append(_escape_plain(value[position : match.start()]))
        parts.append(code_span(url))
        position = end
    parts.append(_escape_plain(value[position:]))
    return "".join(parts)


def safe_cell(value: str) -> str:
    """`safe_text` for a table cell: also fold newlines and escape pipes."""
    folded = _LINE_BREAKS.sub(" ", safe_text(value))
    return folded.replace("|", "\\|")
