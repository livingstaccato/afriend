"""Render the Markdown a code-review host posts for a finished run.

`render_finding_body` turns one export finding into the comment every friend's
finding shares; `render_summary` turns the whole export into the summary
comment; `render_export` builds the export and fills both. Nothing here
touches git, the network or the run directory beyond reading it.

Every string a model wrote (title, evidence, failure scenario, location) goes
through `reviewmarkdown.safe_text` first, so the only live Markdown or HTML in
the output is this module's own template. `safe_text` leaves block-level
Markdown alive in multi-line text, so evidence and failure scenario are
additionally rendered as a block quote below their label: a model line such as
an unclosed ``~~~`` fence stays inside the quote and cannot swallow the rest of
the template.
"""

from collections.abc import Collection, Mapping, Sequence
import html
from pathlib import Path
import re
from typing import cast

from .commands import status
from .reviewexport import (
    REPORTED,
    UNASSESSED,
    build_export,
)
from .reviewmarkdown import code_span, safe_text
from .reviewstate import ReviewState
from .verdicts import (
    CONTESTED,
    DEADLOCKED,
    INCOMPLETE,
    SETTLED_REFUTED,
    SETTLED_UPHELD,
    UNPROVEN,
)

FIELD_LIMIT = 4_000
TITLE_LIMIT = 500
CELL_TITLE_LIMIT = 150
LOCATION_LIMIT = 300
FRIEND_LABEL_LIMIT = 100
FAILURE_LISTING_LIMIT = 10
ROUNDS_LIMIT = 10
STATE_LIMIT = 10
NAMES_LIMIT = 20
SUMMARY_LIMIT = 60_000
FRIEND_LINE_LIMIT = 50
DOWNGRADE_LIMIT = 20
DOWNGRADE_CHARS = 300
TRUNCATION_NOTE = " … (truncated; full text in report.md)"
HOST_FAMILY_MARK = "†"
_NOT_PROVIDED = "not provided"

_LINE_BREAKS = re.compile(r"\r\n|\r|\n")
# `safe_text` already escapes backticks, so only a `~~~` fence can still open.
_LEADING_TILDE = re.compile(r"^([ \t]*)~")
_ESCAPE_TILDE = "\\1\\~"
_SEVERITY_ICONS = {"high": "🔴", "medium": "🟠", "low": "🟡"}
_STATE_LABELS = {
    SETTLED_UPHELD: "upheld",
    SETTLED_REFUTED: "refuted",
    REPORTED: "reported",
    UNASSESSED: "not assessed",
}
_TABLE_HEAD = (
    "| Severity | Finding | Location | Raised by | Verdict |",
    "|---|---|---|---|---|",
)


def _text(value: object, default: str = "") -> str:
    return value if isinstance(value, str) else default


def _count(value: object) -> int:
    return value if type(value) is int else 0


def _mapping(value: object) -> Mapping[str, object] | None:
    return value if isinstance(value, Mapping) else None


def _mappings(value: object) -> list[Mapping[str, object]]:
    items = value if isinstance(value, list) else []
    return [item for item in items if isinstance(item, Mapping)]


# One indivisible piece of `safe_text` output: a backslash escape, an `&lt;` or
# `&gt;` entity, a mention/reference character with its zero-width joiner, a
# complete code span, or any other single character.
_TOKEN = re.compile(
    r"\\.|&lt;|&gt;|[@#!&~%]\u200d|`[^`]*`|.",
    re.DOTALL,
)
SUMMARY_TRUNCATION_NOTE = "… (summary truncated; see report.md)"


def _clip(escaped: str, limit: int) -> str:
    """Cut already-escaped text to at most `limit` characters.

    The cut falls between tokens, so it never splits an entity, a backslash
    escape, a mention character from its joiner or a code span.
    """
    if len(escaped) <= limit:
        return escaped
    end = 0
    for token in _TOKEN.finditer(escaped):
        if token.end() > limit:
            break
        end = token.end()
    return escaped[:end]


def _cut(raw: str, limit: int) -> tuple[str, bool]:
    """Sanitised text of at most `limit` escaped characters, and whether it was cut.

    The limit is measured on the escaped text, which can be several times
    longer than the raw text (`<` becomes `&lt;`).
    """
    escaped = safe_text(raw[:limit])
    clipped = _clip(escaped, limit)
    return clipped, len(raw) > limit or len(clipped) < len(escaped)


def _one_line(value: str, limit: int) -> str:
    """Untrusted text as one sanitised line of at most `limit` characters (plus `…`)."""
    folded = " ".join(_LINE_BREAKS.split(value)).strip()
    clipped, cut = _cut(folded, limit)
    return clipped + ("…" if cut else "")


def _cell(value: str) -> str:
    """Already-safe text as one table cell."""
    return _LINE_BREAKS.sub(" ", value).replace("|", "\\|")


def _field(label: str, value: str) -> str:
    """`**label:** text`, the text's later lines held inside a block quote."""
    stripped = value.strip()
    clipped, cut = _cut(stripped, FIELD_LIMIT)
    rendered = clipped.strip()
    if cut:
        rendered += TRUNCATION_NOTE
    first, *rest = _LINE_BREAKS.split(rendered or _NOT_PROVIDED)
    quoted = [("> " + _LEADING_TILDE.sub(_ESCAPE_TILDE, line)).rstrip() for line in rest]
    return "\n".join([f"**{label}:** {first}", *quoted])


def _severity_icon(finding: Mapping[str, object]) -> str:
    return _SEVERITY_ICONS.get(_text(finding.get("severity")), "⚪")


def _names(finding: Mapping[str, object], host_family: Collection[str]) -> str:
    labels = _text_list(finding.get("friends"))
    reported = _mapping(finding.get("friend_models")) or {}
    shown = [
        _one_line(label, FRIEND_LABEL_LIMIT)
        + _reported_suffix(reported.get(label))
        + (f" {HOST_FAMILY_MARK}" if label in host_family else "")
        for label in labels[:NAMES_LIMIT]
    ]
    if len(labels) > NAMES_LIMIT:
        shown.append(f"… and {len(labels) - NAMES_LIMIT} more")
    return ", ".join(shown) or "unknown"


def _reported_suffix(value: object) -> str:
    """` (model)`: what the friend's CLI reported, never a claim of more."""
    names = _text_list(value)[:3]
    return f" ({_one_line(', '.join(names), FRIEND_LABEL_LIMIT)})" if names else ""


def _reported_text(friend: Mapping[str, object]) -> str:
    value = friend.get("reported_models")
    if not isinstance(value, list):
        return "reported model not recorded"
    names = _text_list(value)[:3]
    return f"reported {code_span(', '.join(names)[:60])}" if names else "no model reported"


def _text_list(value: object) -> list[str]:
    items = value if isinstance(value, list) else []
    return [item for item in items if isinstance(item, str)]


def _badge(finding: Mapping[str, object]) -> str:
    """The verdict badge: the recorded state, then advisory and resolution notes."""
    state = _text(finding.get("state"))
    judges = _mapping(finding.get("judges"))
    if state == SETTLED_UPHELD:
        if judges is None:
            badge = "✅ upheld"
        else:
            cast_votes = [_count(judges.get(key)) for key in ("upheld", "refuted", "unproven")]
            badge = f"✅ upheld by {cast_votes[0]}/{sum(cast_votes)} judges"
    elif state == UNPROVEN:
        badge = "❔ unproven"
    elif state == DEADLOCKED:
        badge = "⚖️ deadlocked"
    elif state == SETTLED_REFUTED:
        badge = "❌ refuted"
    elif state == REPORTED:
        badge = "📝 reported"
    elif state in (CONTESTED, INCOMPLETE):
        badge = f"❔ {state}"
    else:
        badge = "❔ not assessed"
    parts = [badge]
    if finding.get("advisory") is True:
        parts.append("*(advisory)*")
    resolution = _mapping(finding.get("resolution"))
    if resolution is not None:
        parts.append(f"resolved: {_one_line(_text(resolution.get('disposition')), 80)}")
    return " · ".join(parts)


def render_finding_body(
    finding: Mapping[str, object],
    *,
    evidence: str,
    failure_scenario: str,
    host_family: Collection[str] = (),
) -> str:
    """The comment for one finding; the same template for every friend.

    `evidence` and `failure_scenario` come from the claim, not the export
    schema. `host_family` names the friend labels to mark as fresh host-family
    workers.
    """
    severity = _one_line(_text(finding.get("severity"), "unknown"), 40)
    lens = _one_line(_text(finding.get("lens"), "unknown"), 80)
    header = (
        f"**{_severity_icon(finding)} {severity} · {lens}** · "
        f"raised by **{_names(finding, host_family)}** · {_badge(finding)}"
    )
    location = _one_line(_text(finding.get("location_raw")), LOCATION_LIMIT) or "no location"
    footer = f"<sub>afriend {code_span(_text(finding.get('id')))} · {location}</sub>"
    return "\n\n".join(
        [
            header,
            f"**{_one_line(_text(finding.get('title')), TITLE_LIMIT)}**",
            _field("Evidence", evidence),
            _field("What goes wrong", failure_scenario),
            footer,
        ]
    )


def _place(finding: Mapping[str, object]) -> str:
    path, line = finding.get("path"), finding.get("line")
    if isinstance(path, str) and path:
        return _cell(code_span(f"{path}:{line}" if type(line) is int else path))
    raw = _text(finding.get("location_raw")).strip()
    return _cell(code_span(raw[:80])) if raw else "—"


def _row(finding: Mapping[str, object], host_family: Collection[str]) -> str:
    title = _cell(_one_line(_text(finding.get("title")), CELL_TITLE_LIMIT))
    cells = (
        f"{_severity_icon(finding)} {_one_line(_text(finding.get('severity')), 40)}",
        title,
        _place(finding),
        _cell(_names(finding, host_family)),
        _cell(_badge(finding)),
    )
    return "| " + " | ".join(cells) + " |"


def _details(finding: Mapping[str, object]) -> str:
    """A collapsible block holding a finding's body (afriend's own HTML)."""
    label = html.escape(
        f"{_severity_icon(finding)} {_text(finding.get('severity'))[:40]}"
        f" · {_text(finding.get('lens'))[:80]} · {_text(finding.get('id'))[:100]}",
        quote=False,
    )
    body = _text(finding.get("body_markdown"))
    return f"<details>\n<summary>{label}</summary>\n\n{body}\n\n</details>"


def _failed_rounds(friend: Mapping[str, object]) -> str:
    raw = friend.get("failed_rounds")
    if not isinstance(raw, list):
        return ""
    rounds = [str(n) for n in raw if type(n) is int]
    return ", ".join(rounds[:ROUNDS_LIMIT]) + (", …" if len(rounds) > ROUNDS_LIMIT else "")


def _failure_note(friends: Sequence[Mapping[str, object]]) -> str:
    """Count the friends that failed or did not run and name the first few.

    Empty when every friend ran. The counts are always stated; only the
    listing of names is capped, so the line stays small at any roster size.
    """
    problems: list[str] = []
    failed = skipped = 0
    for friend in friends:
        state = _text(friend.get("status"))
        if state not in ("failed", "skipped"):
            continue
        failed += state == "failed"
        skipped += state == "skipped"
        if len(problems) < FAILURE_LISTING_LIMIT:
            label = _one_line(_text(friend.get("label"), "unnamed friend"), FRIEND_LABEL_LIMIT)
            if state == "failed":
                rounds = _failed_rounds(friend)
                problems.append(f"{label} failed" + (f" (round {rounds})" if rounds else ""))
            else:
                problems.append(f"{label} did not run")
    if not failed and not skipped:
        return ""
    counts = []
    if failed:
        counts.append(f"{failed} of {len(friends)} friends failed")
    if skipped:
        counts.append(f"{skipped} of {len(friends)} did not run")
    more = failed + skipped - len(problems)
    tail = f"; … and {more} more (see report.md)" if more else ""
    return f"⚠️ **Incomplete review:** {', '.join(counts)}: " + "; ".join(problems) + tail + "."


def _counts_line(export: Mapping[str, object]) -> str:
    counts = _mapping(export.get("counts")) or {}
    by_state = _mapping(counts.get("by_state")) or {}
    parts = []
    for state, number in list(by_state.items())[:STATE_LIMIT]:
        label = _STATE_LABELS.get(state, state)
        suffix = " (not listed)" if state == "discarded" else ""
        parts.append(f"{_count(number)} {_one_line(label, 40)}{suffix}")
    return "**Findings by state:** " + " · ".join(parts) if parts else ""


def _head(
    export: Mapping[str, object],
    findings: Sequence[Mapping[str, object]],
    friends: Sequence[Mapping[str, object]],
) -> str:
    mode = _one_line(_text(export.get("mode"), "review"), 40)
    friend_word = "friend" if len(friends) == 1 else "friends"
    finding_word = "finding" if len(findings) == 1 else "findings"
    blocks = [
        f"### 🔍 afriend review: {mode} · {len(friends)} {friend_word} · "
        f"{len(findings)} {finding_word}"
    ]
    failures = _failure_note(friends)
    if not findings:
        blocks.append(
            f"No findings from {len(friends)} {friend_word}."
            + (" This is not a clean review: see below." if failures else "")
        )
    if failures:
        blocks.append(failures)
    counts = _counts_line(export)
    if counts:
        blocks.append(counts)
    return "\n\n".join(blocks)


def _friend_line(friend: Mapping[str, object]) -> str:
    label = _one_line(_text(friend.get("label"), "unnamed friend"), FRIEND_LABEL_LIMIT)
    mark = f" {HOST_FAMILY_MARK}" if friend.get("host_family") is True else ""
    provider = code_span(_text(friend.get("provider"), "unknown")[:60])
    model = code_span(_text(friend.get("model"), "unknown")[:60])
    line = f"- {label}{mark}: provider {provider}, model {model}, {_reported_text(friend)}"
    state = _text(friend.get("status"))
    if state == "failed":
        rounds = _failed_rounds(friend)
        line += f", **failed**{' in round ' + rounds if rounds else ''}"
    elif state == "skipped":
        line += ", **did not run**"
    if friend.get("independent") is False:
        line += ", not independent (advisory)"
    return line


def _snapshot_line(export: Mapping[str, object]) -> str:
    snapshot = _mapping(export.get("snapshot"))
    if snapshot is None or not isinstance(snapshot.get("commit"), str):
        return ""
    line = f"- Snapshot commit {code_span(_text(snapshot.get('commit'))[:64])}"
    base = snapshot.get("base_commit")
    if isinstance(base, str):
        dirty = snapshot.get("base_dirty")
        note = ", with uncommitted changes" if dirty is True else ""
        line += f", built on {code_span(base[:64])}{note}"
    count = len(_mappings(export.get("snapshots")))
    return line + (f" (latest of {count} reviewed)" if count > 1 else "")


def _footer(
    export: Mapping[str, object],
    friends: Sequence[Mapping[str, object]],
    downgrades: Sequence[str],
) -> str:
    version = code_span(_text(export.get("afriend_version"), "unknown")[:40])
    run = code_span(_text(export.get("run"), "unknown")[:100])
    lines = ["---", "**Run details**", f"- afriend {version}, run {run}"]
    snapshot = _snapshot_line(export)
    if snapshot:
        lines.append(snapshot)
    lines.extend(_friend_line(friend) for friend in friends[:FRIEND_LINE_LIMIT])
    if len(friends) > FRIEND_LINE_LIMIT:
        rest = friends[FRIEND_LINE_LIMIT:]
        trouble = sum(1 for f in rest if f.get("status") in ("failed", "skipped"))
        lines.append(f"- … and {len(rest)} more friends ({trouble} failed or did not run)")
    if any(friend.get("host_family") is True for friend in friends):
        lines.append(
            f"- {HOST_FAMILY_MARK} host-family worker: a fresh worker of the same provider "
            "as the agent that ran this review"
        )
    for note in downgrades[:DOWNGRADE_LIMIT]:
        lines.append(f"- Downgrade: {_one_line(note, DOWNGRADE_CHARS)}")
    # A blank line after the rule keeps it from reading as a setext underline.
    return lines[0] + "\n\n" + "\n".join(lines[1:])


def _table(rows: Sequence[str], omitted: int) -> str:
    if not rows:
        return ""
    lines = [*_TABLE_HEAD, *rows]
    text = "\n".join(lines)
    if omitted:
        text += f"\n\n… and {omitted} more findings (see report.md)"
    return text


def _unplaced(count: int, details: Sequence[str] | None) -> str:
    if not count:
        return ""
    head = f"**Not placed on a line:** {count} finding{'s' if count != 1 else ''}"
    if details is None:
        return f"{head}; their details are omitted here for length (see report.md)."
    return "\n\n".join([f"{head}, shown below.", *details])


def _join(*blocks: str) -> str:
    return "\n\n".join(block for block in blocks if block)


def render_summary(export: Mapping[str, object], *, downgrades: Sequence[str] = ()) -> str:
    """The summary comment, at most 60,000 characters.

    When the table and the collapsible details together exceed the limit the
    details go first; if the table alone is still too long its trailing rows are
    cut. `downgrades` are the run's downgrade notes, listed in the footer.
    """
    findings = _mappings(export.get("findings"))
    friends = _mappings(export.get("friends"))
    family = {_text(f.get("label")) for f in friends if f.get("host_family") is True}
    head = _head(export, findings, friends)
    footer = _footer(export, friends, downgrades)
    rows = [_row(finding, family) for finding in findings]
    details = [_details(f) for f in findings if f.get("placement") == "summary"]
    count = len(details)

    full = _join(head, _table(rows, 0), _unplaced(count, details), footer)
    if len(full) <= SUMMARY_LIMIT:
        return full
    stripped = _join(head, _table(rows, 0), _unplaced(count, None), footer)
    if len(stripped) <= SUMMARY_LIMIT:
        return stripped
    # Budget the rows against the widest possible "and N more" note.
    fixed = _join(head, _table(["x"], len(rows)), _unplaced(count, None), footer)
    budget = SUMMARY_LIMIT - len(fixed)
    shown = 0
    for row in rows:
        if len(row) + 1 > budget:
            break
        budget -= len(row) + 1
        shown += 1
    return _guard(head, _table(rows[:shown], len(rows) - shown), _unplaced(count, None), footer)


_FOOTER_KEPT_LINES = 4
_FOOTER_CUT_NOTE = "- … (more run details omitted; see report.md)"


def _guard(head: str, table: str, unplaced: str, footer: str) -> str:
    """Hold the summary to the limit when the budgeted rows still do not fit.

    Every field is capped, so the head and footer stay far below the limit and
    this does not fire in practice. If it does, footer lines are dropped from
    the end (the rule, the heading and the version/run line stay), then the
    table and unplaced note go; the head with its counts is never cut unless it
    alone is over, in which case whole trailing lines of it are dropped.
    """
    text = _join(head, table, unplaced, footer)
    if len(text) <= SUMMARY_LIMIT:
        return text
    lines = footer.split("\n")
    while len(lines) > _FOOTER_KEPT_LINES and len(_join(head, "\n".join(lines))) > SUMMARY_LIMIT:
        lines.pop()
    cut_footer = "\n".join([*lines[:_FOOTER_KEPT_LINES], _FOOTER_CUT_NOTE])
    text = _join(head, cut_footer)
    if len(text) <= SUMMARY_LIMIT:
        return text
    room = SUMMARY_LIMIT - len(SUMMARY_TRUNCATION_NOTE) - 2
    kept = text[: max(room, 0)].rsplit("\n", 1)[0].rstrip()
    return f"{kept}\n\n{SUMMARY_TRUNCATION_NOTE}"


def render_export(run_dir: Path, *, root: Path) -> dict[str, object]:
    """`build_export` with `summary_markdown` and every `body_markdown` filled."""
    export = build_export(run_dir, root=root)
    state = ReviewState.replay(status.read_ledger_records(run_dir / "claims.jsonl", root=root))
    claims = {
        claim.id: claim for claim in status.final_claims(state.claims_by_id, state.aliased_ids)
    }
    friends = _mappings(export.get("friends"))
    family = {_text(f.get("label")) for f in friends if f.get("host_family") is True}
    for finding in cast("list[dict[str, object]]", export["findings"]):
        claim = claims.get(_text(finding.get("id")))
        finding["body_markdown"] = render_finding_body(
            finding,
            evidence=claim.evidence if claim else "",
            failure_scenario=claim.failure_scenario if claim else "",
            host_family=family,
        )
    meta = status._read_json(run_dir / "run.json", root=root, label="saved run metadata")
    raw = meta.get("downgrades")
    notes = [note for note in raw if isinstance(note, str)] if isinstance(raw, list) else []
    export["summary_markdown"] = render_summary(export, downgrades=notes)
    return export
