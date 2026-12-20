"""Re-read a judge's verdicts that were returned in the wrong container.

A judge asked for `{"verdicts": [...]}` sometimes returns the same verdict
objects under another shape. A real run store shows `{"verdict": [...]}` (one
kimi judge, so the round was discarded as "no 'verdicts' array"), and the
other two shapes below are the same mistake one step over. Re-running the
judge costs a full pass of tokens; re-reading output already in hand costs
nothing.

Salvage is deliberately narrow, because a judge's verdict decides what is
true about a claim:

* It only re-wraps. Every verdict object is passed through untouched, and the
  result goes through the unchanged `verdictschema.validate_payload`, so a
  missing, mistyped or out-of-vocabulary field still fails the round. Nothing
  is filled in, renamed or coerced.
* It accepts exactly three shapes, each a lone JSON document (the whole
  answer, or the only fenced block in it): a non-empty list of verdict
  objects, `{"verdict": [verdict objects]}` with no other key, and a single
  verdict object. Prose around an unfenced document, two competing
  documents, a map keyed by claim id, or any other wrapper key is ambiguous
  and fails as before.
"""

import json
from typing import Any

from .envelopes import strip_ansi
from .normalize import FENCE_RE

_JSON_ERRORS = (ValueError, RecursionError)
_MISSING = object()


def _loads(text: str) -> object:
    try:
        return json.loads(text)
    except _JSON_ERRORS:
        return _MISSING


def _documents(text: str) -> list[object]:
    """The JSON documents an answer consists of: all of it, else its fenced blocks."""
    cleaned = strip_ansi(text).strip()
    whole = _loads(cleaned)
    if whole is not _MISSING:
        return [whole]
    parsed = (_loads(match.group(1)) for match in FENCE_RE.finditer(cleaned))
    return [doc for doc in parsed if doc is not _MISSING]


def _is_verdict_object(value: object) -> bool:
    return isinstance(value, dict) and isinstance(value.get("claim_id"), str) and "verdict" in value


def _verdict_list(value: object) -> list[dict[str, Any]] | None:
    if isinstance(value, list) and value and all(_is_verdict_object(item) for item in value):
        return value
    return None


def reshape_verdicts(text: str) -> tuple[dict[str, Any], str] | None:
    """(`{"verdicts": [...]}`, note) when `text` holds exactly one recognised
    shape, else None. The payload is NOT validated here."""
    documents = _documents(text)
    if len(documents) != 1:
        return None
    document = documents[0]
    if (found := _verdict_list(document)) is not None:
        shape = "a bare list of verdict objects"
    elif isinstance(document, dict) and set(document) == {"verdict"}:
        found = _verdict_list(document["verdict"])
        shape = 'a list under the key "verdict"'
    elif _is_verdict_object(document):
        found = [document]  # type: ignore[list-item]
        shape = "a single verdict object"
    else:
        return None
    if found is None:
        return None
    return {"verdicts": found}, (
        f"returned its verdicts as {shape} instead of "
        '{"verdicts": [...]}; re-read unchanged and accepted after full validation.'
    )
