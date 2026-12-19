"""Which output guarantees a friend actually had, stated per friend.

Friends differ in three things a reader of a review needs to weigh their
answer, and none of them is visible from the answer itself:

* **Output schema** -- `enforced` when the CLI or endpoint was handed the
  JSON schema and constrains the answer to it (claude, codex, omp, agy,
  ollama); `prompt-only` when the schema reached the friend only as prose in
  its prompt (pi, kimi and opencode have no option for it). A prompt-only
  friend's answer can be misshaped; an enforced one's cannot.
* **Effort** -- for a friend asked for a level: `native` when it went to the
  CLI's own control, which refuses a value it does not take; `verified` when
  the CLI accepts anything but reported the level it ran at and that matched
  (pi); `mismatch` when it reported a different one; `unconfirmed` when it
  reported none; `cli-default` when no level was asked for.
* **Token usage** -- `reported` or `unavailable`, with the reason beside it
  in the row's `usage_unavailable`.

Recorded on each friend row as `guarantees`, rendered in report.md, and
projected from the adapter declarations in `afriend doctor`.
"""

from collections.abc import Mapping
from typing import Any

from .adapters import Adapter, Capability
from .outputcontrols import EffortReport, observed_effort
from .reportescape import _escape_cell as escape_cell
from .usage import spec_for

ENFORCED = "enforced"
PROMPT_ONLY = "prompt-only"
CLI_DEFAULT = "cli-default"
EFFORT_STATES = ("cli-default", "native", "verified", "mismatch", "unconfirmed", "unverified")
USAGE_STATES = ("reported", "unavailable")


def effort_report_for(cli: str, registry: Mapping[str, Adapter]) -> EffortReport | None:
    adapter = registry.get(cli)
    return adapter.controls.effort_report if adapter is not None else None


def effort_state(requested: str | None, kind: str, observed: str | None) -> str:
    if not requested:
        return CLI_DEFAULT
    if kind == "reported":
        if observed is None:
            return "unconfirmed"
        return "verified" if observed == requested else "mismatch"
    if kind == "native":
        return "native"
    return "unverified"


def row_fields(
    capability: Capability,
    requested_effort: str | None,
    raw: str,
    effort_report: EffortReport | None,
    usage_fields: Mapping[str, Any],
) -> dict[str, Any]:
    """The `guarantees` row field for one friend's finished round."""
    observed = observed_effort(raw, effort_report)
    found: dict[str, Any] = {
        "output_schema": ENFORCED if capability.schema else PROMPT_ONLY,
        "effort": effort_state(requested_effort, capability.effort, observed),
        "usage": "reported" if isinstance(usage_fields.get("usage"), dict) else "unavailable",
    }
    if observed is not None:
        found["effort_observed"] = observed
    return {"guarantees": found}


def meta_line(fields: Mapping[str, Any]) -> str:
    found = fields["guarantees"]
    return f"guarantees={' '.join(f'{key}={value}' for key, value in sorted(found.items()))}\n"


def row_error(row: Mapping[str, Any]) -> str | None:
    """Why a persisted row's `guarantees` is invalid; absent is valid (older runs)."""
    if "guarantees" not in row:
        return None
    found = row["guarantees"]
    if type(found) is not dict or not {"output_schema", "effort", "usage"} <= set(found):
        return "guarantees must name output_schema, effort and usage"
    if set(found) - {"output_schema", "effort", "usage", "effort_observed"}:
        return "guarantees has unknown keys"
    if (
        found["output_schema"] not in (ENFORCED, PROMPT_ONLY)
        or found["effort"] not in EFFORT_STATES
        or found["usage"] not in USAGE_STATES
    ):
        return "guarantees holds an unknown state"
    observed = found.get("effort_observed")
    if observed is not None and (type(observed) is not str or not 0 < len(observed) <= 32):
        return "guarantees.effort_observed must be a short string"
    return None


def declared(adapter: Adapter) -> dict[str, str]:
    """What `afriend doctor` can say before any run: the declared guarantees.

    From the adapter, not a probe capability: doctor's capability for a
    friend it cannot probe is deliberately all-False, and that must not read
    as "this friend's schema is prompt-only"."""
    spec = spec_for(adapter.name, {adapter.name: adapter})
    enforced = bool(adapter.schema_flag or adapter.controls.request_schema_field)
    return {
        "output_schema": ENFORCED if enforced else PROMPT_ONLY,
        "effort_control": adapter.effort_kind,
        "usage": "unavailable" if spec is None or spec.unavailable else "reported",
    }


def _effort_cell(row: Mapping[str, Any], found: Mapping[str, Any]) -> str:
    state = str(found["effort"])
    requested = row.get("effort")
    observed = found.get("effort_observed")
    if state == "mismatch":
        return f"mismatch: asked {requested}, ran at {observed}"
    if state in ("native", "verified", "unconfirmed", "unverified") and requested:
        return f"{state} ({requested})"
    if state == CLI_DEFAULT and observed:
        return f"{state} (ran at {observed})"
    return state


def report_lines(run_meta: Mapping[str, Any]) -> list[str]:
    """report.md's `## Output guarantees` table; nothing for older runs."""
    rows = [
        row
        for row in run_meta.get("friends") or []
        if isinstance(row, dict) and isinstance(row.get("guarantees"), dict)
    ]
    if not rows:
        return []
    lines = [
        "## Output guarantees",
        "",
        "What each friend's answer was held to. A `prompt-only` schema was asked for in "
        "the prompt but not enforced by the CLI, so that friend's answer could be "
        "misshaped. Effort `verified` means the CLI reported running at the level asked "
        "for; `native` means the CLI's own control took it.",
        "",
        "| friend | round | output schema | effort | token usage |",
        "|---|---|---|---|---|",
    ]
    for row in rows:
        found = row["guarantees"]
        cells = [
            str(row.get("name", "?")),
            str(row.get("round", "?")),
            str(found.get("output_schema", "?")),
            _effort_cell(row, found),
            str(found.get("usage", "?")),
        ]
        lines.append("| " + " | ".join(escape_cell(cell) for cell in cells) + " |")
    lines.append("")
    return lines
