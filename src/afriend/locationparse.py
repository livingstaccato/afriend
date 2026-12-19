"""Turn a claim's free-text `location` into a repository path and line.

Claim locations are model-written prose such as `src/a.py:34-45,178` or
`src/a.py:34 (in foo())`. Only the first token, delimited by commas, semicolons
or whitespace, is read; surrounding backticks and trailing `:`, `.` or `)` are
trimmed from it first. A location that is absolute, climbs out with `..`, uses
backslashes or looks like a URL is rejected whole: the result is
`Location(None, None, None)` so the path is never trusted for placing a comment
on a diff line.
"""

from dataclasses import dataclass
import re

_TOKEN_SPLIT_RE = re.compile(r"[\s,;]+")
_TRAILING_PUNCTUATION = ":.)"
# A path token uses only path characters. It must also look like a file (see
# `_file_shaped`), which keeps prose such as `Section 4`, `Overall`, `and/or`
# or `**src/a.py**` from being read as a path.
_LOCATION_RE = re.compile(
    r"(?P<path>[A-Za-z0-9._@+~/-]+)"
    r"(?:(?::L?|#L)(?P<start>[0-9]{1,9})(?:-L?(?P<end>[0-9]{1,9}))?)?"
)
# `name.ext` with a letter-led extension, or a dotfile such as `.gitignore`.
_FILE_NAME_RE = re.compile(
    r"[A-Za-z0-9_@+~-][A-Za-z0-9._@+~-]*\.[A-Za-z][A-Za-z0-9]*|\.[A-Za-z][A-Za-z0-9._@+~-]*"
)


@dataclass(frozen=True)
class Location:
    path: str | None
    line: int | None
    end_line: int | None


_NONE = Location(None, None, None)


def _file_shaped(path: str, has_line: bool) -> bool:
    if _FILE_NAME_RE.fullmatch(path.rsplit("/", 1)[-1]):
        return True
    return "/" in path and has_line


def _safe_path(path: str) -> str | None:
    if path.startswith("/") or "\\" in path or any(ord(c) < 32 or ord(c) == 127 for c in path):
        return None
    parts = [p for p in path.split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        return None
    return "/".join(parts)


def _trim(token: str) -> tuple[str, bool]:
    """Drop wrapping backticks and trailing `:`/`.`/`)`; say if a `.` went."""
    dot_dropped = False
    while True:
        if token and token[-1] in _TRAILING_PUNCTUATION:
            dot_dropped = dot_dropped or token[-1] == "."
            token = token[:-1]
        elif len(token) > 1 and token[0] == token[-1] == "`":
            token = token[1:-1]
        else:
            return token, dot_dropped


def parse_location(raw: str | None) -> Location:
    if raw is None:
        return _NONE
    token, dot_dropped = _trim(_TOKEN_SPLIT_RE.split(raw.strip(), maxsplit=1)[0])
    match = _LOCATION_RE.fullmatch(token)
    if match is None:
        return _NONE
    path = _safe_path(match.group("path"))
    if path is None:
        return _NONE
    start = int(match.group("start")) if match.group("start") else None
    if not _file_shaped(path, start is not None):
        return _NONE
    # A bare `e.g.` or `a.py.` is a sentence ending, not a place: a dropped
    # full stop is only trusted when a directory or a line number backs it up.
    if dot_dropped and start is None and "/" not in path:
        return _NONE
    end = int(match.group("end")) if match.group("end") else None
    if start == 0 or (start is not None and end is not None and end < start):
        return _NONE
    return Location(path, start, end)
