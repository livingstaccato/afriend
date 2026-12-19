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
# bracket. Trailing sentence punctuation and closing brackets are not part of it.
_URL = re.compile(r"(?<![\w/])(?:(?:https?|ftp)://|www\.)[^\s<>]+", re.IGNORECASE)
_URL_TRAILING = ".,;:!?'\")]}"
_MENTION = re.compile(r"@(?=\w)|[#!](?=\d)")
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
    spans. Backslashes and backticks are escaped so model text cannot undo the
    escaping or open a code span across afriend's own template.
    """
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
