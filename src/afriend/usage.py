"""Token usage a friend's CLI reported, read declaratively from its raw output.

Each adapter's `[usage]` table says where its own output carries token
counts, the same way `[envelope]` says where the answer lives -- data, not a
per-CLI branch. Every path was read off a captured fixture; an adapter whose
output has never been seen carrying usage says so in `unavailable` instead
of guessing at field names.

The normalized record means the same thing for every CLI:

* ``input_tokens``      -- every prompt token, cached or not;
* ``cache_read_tokens`` -- the cached part of ``input_tokens``. A subset,
  never added on top of it;
* ``output_tokens``     -- everything generated, reasoning included;
* ``total_tokens``      -- ``input_tokens + output_tokens``.

Two more fields are recorded only where the CLI reports them (#8), and are
left out of the record, never zero, where it does not -- they explain the
other numbers rather than add to them:

* ``reasoning_tokens``  -- the part of ``output_tokens`` spent thinking, a
  subset like ``cache_read_tokens``. A figure above ``output_tokens`` is
  not believed and is dropped;
* ``turns``             -- model calls behind the run: a CLI's own count
  (claude's ``num_turns``) or one per matching event (pi's ``turn_end``).

CLIs disagree about which of these their own fields include (claude's and
pi's ``input`` exclude cache, codex's includes it, opencode's ``output``
excludes reasoning), which is why each normalized field is a SUM of paths.
A CLI that reports per step or per turn has every matching event summed.

`None` always means unknown and always travels with a reason; a CLI that
reported zero is recorded as zero.
"""

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any

from .envelopes import _dotted_get, strip_ansi
from .errors import UsageError

TOKEN_FIELDS = ("input_tokens", "cache_read_tokens", "output_tokens", "total_tokens")
# Present only when the CLI reported them; a record without them is complete.
OPTIONAL_FIELDS = ("reasoning_tokens", "turns")
NOT_REPORTED = "no token usage reported in this output"
NO_SOURCE = "afriend declares no token usage source for this CLI"
NOT_RECORDED = "not recorded (run predates token usage recording)"
MAX_REASON_CHARS = 300


def missing_event_reason(event: str, source: str = "stdout") -> str:
    """Why usage is unknown when the event that carries it never appeared.

    Distinct from `NOT_REPORTED` (an event with no counts in it) and from an
    adapter's `unavailable` (a CLI that reports none at all): this one means
    the CLI reports usage but this run never printed it -- killed or timed
    out first, failed early, or exited ahead of its final event. opencode
    2.1.4 did the last in 75 of 88 captured runs, exiting 0 right after its
    answer.
    """
    if source == SESSION_LOG:
        return (
            f"no '{event}' event in this run's session log: the CLI recorded no "
            "model call, or the log could not be found or read"
        )
    return f"no '{event}' event in this output: the CLI exited or was cut off before printing its usage"


# Where the counts are: the CLI's stdout, or a session log the CLI's provider
# runtime collects (kimi; see sessionusage).
SESSION_LOG = "session-log"
_SOURCES = ("stdout", SESSION_LOG)


# The largest integer JSON consumers read exactly (outcomes.MAX_JSON_SAFE_INTEGER).
_MAX_TOKENS = 2**53 - 1
_KEYS = frozenset(
    {
        "match_field",
        "match",
        "input",
        "output",
        "cache_read",
        "reasoning",
        "turns",
        "count_turns",
        "unavailable",
        "source",
        "scope_field",
        "scope",
    }
)


@dataclass(frozen=True)
class UsageSpec:
    """Where one CLI's token counts live. See the module docstring."""

    match_field: str = ""
    match: str = ""
    input: tuple[str, ...] = ()
    output: tuple[str, ...] = ()
    cache_read: tuple[str, ...] = ()
    reasoning: tuple[str, ...] = ()
    turns: tuple[str, ...] = ()
    # Count every matching event as one turn, for a CLI that reports one
    # usage-bearing event per model call and no total of its own.
    count_turns: bool = False
    unavailable: str = ""
    source: str = "stdout"
    # A matching event whose `scope_field` is present and differs from
    # `scope` is skipped: a CLI that also logs a cumulative or per-session
    # figure beside its per-call one must not have both summed. An event
    # without the field is counted, so an older CLI that never wrote it is
    # read as before.
    scope_field: str = ""
    scope: str = ""


# The test-only "fake" cli has no adapter, so its shape is declared here,
# beside dispatch's _FAKE_CAPABILITY, rather than in a TOML nothing loads.
FAKE_USAGE = UsageSpec(
    match_field="type",
    match="fake.usage",
    input=("usage.input_tokens",),
    output=("usage.output_tokens",),
    cache_read=("usage.cache_read_tokens",),
    reasoning=("usage.reasoning_tokens",),
    count_turns=True,
)


def _paths(source: Path | str, key: str, value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(p, str) and p for p in value):
        raise UsageError(f"{source}: usage.{key} must be a list of nonempty dotted paths")
    return tuple(value)


def parse_usage(data: object, *, source: Path | str = "adapter") -> UsageSpec | None:
    """Build a UsageSpec from an adapter TOML's `[usage]` table."""
    if data is None:
        return None
    if not isinstance(data, dict):
        raise UsageError(f"{source}: usage must be a table")
    unknown = set(data) - _KEYS
    if unknown:
        raise UsageError(f"{source}: unknown usage keys {sorted(unknown)}")
    match_field = data.get("match_field", "")
    match = data.get("match", "")
    unavailable = data.get("unavailable", "")
    count_turns = data.get("count_turns", False)
    if not isinstance(count_turns, bool):
        raise UsageError(f"{source}: usage.count_turns must be true or false")
    scope_field = data.get("scope_field", "")
    scope = data.get("scope", "")
    for key, value in (
        ("match_field", match_field),
        ("match", match),
        ("unavailable", unavailable),
        ("scope_field", scope_field),
        ("scope", scope),
    ):
        if not isinstance(value, str):
            raise UsageError(f"{source}: usage.{key} must be a string")
    source_value = data.get("source", "stdout")
    if source_value not in _SOURCES:
        raise UsageError(f"{source}: usage.source must be one of {list(_SOURCES)}")
    if bool(match_field) != bool(match):
        raise UsageError(f"{source}: usage.match_field and usage.match go together")
    if bool(scope_field) != bool(scope):
        raise UsageError(f"{source}: usage.scope_field and usage.scope go together")
    spec = UsageSpec(
        match_field=match_field,
        match=match,
        input=_paths(source, "input", data.get("input")),
        output=_paths(source, "output", data.get("output")),
        cache_read=_paths(source, "cache_read", data.get("cache_read")),
        reasoning=_paths(source, "reasoning", data.get("reasoning")),
        turns=_paths(source, "turns", data.get("turns")),
        count_turns=count_turns,
        unavailable=unavailable,
        source=source_value,
        scope_field=scope_field,
        scope=scope,
    )
    declared = bool(
        spec.input
        or spec.output
        or spec.cache_read
        or spec.reasoning
        or spec.turns
        or spec.count_turns
    )
    if spec.unavailable and (declared or match_field or scope_field):
        raise UsageError(f"{source}: usage.unavailable excludes every other usage key")
    if not spec.unavailable and not (spec.input and spec.output):
        raise UsageError(
            f"{source}: usage needs input and output paths, or an `unavailable` reason"
        )
    return spec


def spec_for(cli: str, registry: Mapping[str, Any]) -> UsageSpec | None:
    """The usage declaration for a friend's cli, the test-only fake included."""
    if cli == "fake":
        return FAKE_USAGE
    adapter = registry.get(cli)
    found = getattr(adapter, "usage", None)
    return found if isinstance(found, UsageSpec) else None


def json_events(raw: str, match: str = "") -> Iterator[dict[str, Any]]:
    """Every JSON object the output holds: the whole text when it is one
    object (claude), otherwise one per line (NDJSON). A line that cannot
    contain the match value is skipped unparsed -- pi writes megabytes of
    stream events, and only its turn_end lines carry usage worth reading."""
    text = strip_ansi(raw).strip()
    try:
        whole = json.loads(text)
    except (ValueError, RecursionError):
        whole = None
    if isinstance(whole, dict):
        yield whole
        return
    for line in text.splitlines():
        if match and match not in line:
            continue
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(event, dict):
            yield event


def _out_of_scope(event: Mapping[str, Any], spec: UsageSpec) -> bool:
    value = _dotted_get(event, spec.scope_field)
    return value is not None and value != spec.scope


def _count(value: object) -> int | None:
    if type(value) is int and 0 <= value <= _MAX_TOKENS:
        return value
    return None


def _sum_paths(event: Mapping[str, Any], paths: Iterable[str]) -> int | None:
    found = [_count(_dotted_get(event, path)) for path in paths]
    present = [value for value in found if value is not None]
    return sum(present) if present else None


def _add(left: int | None, right: int | None) -> int | None:
    if left is None:
        return right
    if right is None:
        return left
    return min(left + right, _MAX_TOKENS)


def extract(raw: str, spec: UsageSpec | None) -> tuple[dict[str, int | None] | None, str | None]:
    """Return (usage, None) when the output reported usage, else (None, why).

    Never raises: usage is observational, and a malformed count must not
    cost a friend's answer.
    """
    if spec is None:
        return None, NO_SOURCE
    if spec.unavailable:
        return None, spec.unavailable
    sums: dict[str, int | None] = dict.fromkeys(
        ("input", "output", "cache_read", "reasoning", "turns")
    )
    matched = False
    for event in json_events(raw, spec.match):
        if spec.match_field and _dotted_get(event, spec.match_field) != spec.match:
            continue
        if spec.scope_field and _out_of_scope(event, spec):
            continue
        matched = True
        for name, paths in (
            ("input", spec.input),
            ("output", spec.output),
            ("cache_read", spec.cache_read),
            ("reasoning", spec.reasoning),
            ("turns", spec.turns),
        ):
            sums[name] = _add(sums[name], _sum_paths(event, paths))
        if spec.count_turns:
            sums["turns"] = _add(sums["turns"], 1)
    if sums["input"] is None or sums["output"] is None:
        if matched or not spec.match:
            return None, NOT_REPORTED
        return None, missing_event_reason(spec.match, spec.source)
    found: dict[str, int | None] = {
        "input_tokens": sums["input"],
        "cache_read_tokens": sums["cache_read"],
        "output_tokens": sums["output"],
        "total_tokens": _add(sums["input"], sums["output"]),
    }
    reasoning = sums["reasoning"]
    if reasoning is not None and reasoning <= sums["output"]:
        found["reasoning_tokens"] = reasoning
    if sums["turns"] is not None:
        found["turns"] = sums["turns"]
    return found, None


def source_text(spec: UsageSpec | None, stdout: str, usage_log: str) -> str:
    """The text `spec`'s counts are read from: the session log alone for a
    session-log CLI -- stdout as well would count twice any record the CLI
    also printed there -- and stdout for every other."""
    if spec is not None and spec.source == SESSION_LOG:
        return usage_log
    return stdout


def row_fields(raw: str, spec: UsageSpec | None) -> dict[str, Any]:
    """The `usage` (and, when unknown, `usage_unavailable`) row fields."""
    found, reason = extract(raw, spec)
    if found is not None:
        return {"usage": found}
    return {"usage": None, "usage_unavailable": (reason or NOT_REPORTED)[:MAX_REASON_CHARS]}


def meta_lines(fields: Mapping[str, Any]) -> str:
    """The same fields as `.meta` lines: JSON, so null is not None-or-zero."""
    text = f"usage={json.dumps(fields['usage'], sort_keys=True)}\n"
    if "usage_unavailable" in fields:
        text += f"usage_unavailable={fields['usage_unavailable']}\n"
    return text


def row_usage_error(row: Mapping[str, Any]) -> str | None:
    """Why a persisted friend row's usage fields are invalid, if they are.

    Absent fields are valid: runs written before usage was recorded have
    none, and must keep loading.
    """
    if "usage" not in row:
        return None if "usage_unavailable" not in row else "usage_unavailable without usage"
    value = row["usage"]
    if value is None:
        reason = row.get("usage_unavailable")
        if type(reason) is not str or not reason or len(reason) > MAX_REASON_CHARS:
            return "usage is null without a bounded usage_unavailable reason"
        return None
    if "usage_unavailable" in row:
        return "usage_unavailable alongside reported usage"
    if (
        type(value) is not dict
        or not set(TOKEN_FIELDS) <= set(value)
        or not set(value) <= set(TOKEN_FIELDS) | set(OPTIONAL_FIELDS)
    ):
        return (
            f"usage must be null or an object with {list(TOKEN_FIELDS)} "
            f"and optionally {list(OPTIONAL_FIELDS)}"
        )
    for name in value:
        count = value[name]
        if count is not None and _count(count) is None:
            return f"usage.{name} must be a non-negative integer or null"
    if value["input_tokens"] is None or value["output_tokens"] is None:
        return "usage must report input_tokens and output_tokens"
    reasoning = value.get("reasoning_tokens")
    if reasoning is not None and reasoning > value["output_tokens"]:
        return "usage.reasoning_tokens exceeds usage.output_tokens"
    return None


def _empty_totals() -> dict[str, Any]:
    return {name: None for name in (*TOKEN_FIELDS, *OPTIONAL_FIELDS)} | {
        "reported": 0,
        "unreported": 0,
    }


def _accumulate(totals: dict[str, Any], row: Mapping[str, Any]) -> None:
    found = row.get("usage")
    if type(found) is dict and row_usage_error(row) is None:
        totals["reported"] += 1
        for name in (*TOKEN_FIELDS, *OPTIONAL_FIELDS):
            totals[name] = _add(totals[name], found.get(name))
    else:
        totals["unreported"] += 1


def summarize(rows: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """run.json's `token_usage`: per-friend and overall sums over rounds.

    A skipped friend never ran, so it is neither reported nor unreported.
    Every other row without usage -- unavailable, unreported, or written
    before usage existed -- makes the total a lower bound (`complete` false).
    """
    overall = _empty_totals()
    by_friend: dict[str, dict[str, Any]] = {}
    for row in rows:
        status = row.get("status")
        name = row.get("name")
        if not isinstance(name, str) or (
            isinstance(status, str) and status.startswith("skipped: ")
        ):
            continue
        _accumulate(overall, row)
        _accumulate(by_friend.setdefault(name, _empty_totals()), row)
    overall["complete"] = overall["unreported"] == 0 and overall["reported"] > 0
    overall["by_friend"] = by_friend
    return overall


def unavailable_reason(row: Mapping[str, Any]) -> str:
    """A row's reason for having no usage, for display."""
    if "usage" not in row:
        return NOT_RECORDED
    reason = row.get("usage_unavailable")
    return reason if isinstance(reason, str) and reason else NOT_REPORTED
