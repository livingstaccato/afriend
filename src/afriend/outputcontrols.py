"""How a friend's output schema and effort reach it, beyond plain argv flags.

`schema_flag` and the `[effort]` argv table cover a CLI that takes both as
flags. Three measured shapes do not fit that, and each is declared here as
data rather than as a per-CLI branch:

* **Effort a CLI reports back** (`[effort_report]`). pi 1.4.0's
  `--thinking` warns and runs anyway on a value it does not know -- measured:
  `--thinking bogus` printed "Invalid thinking level" and ran at `medium`.
  So the flag alone proves nothing. But pi writes the level each assistant
  turn actually ran at into `message.thinkingLevel`, so afriend can read it
  back and compare it with the level it asked for.
* **Effort as a model variant** (`effort_model_suffix`). opencode 2.5.1 has
  no effort flag; it selects one as `provider/model#variant`, and refuses a
  variant the model does not have ("Variant unavailable for verda/glm-5-4:
  bogus", exit 1, before any model call). The variant needs an explicit
  model to attach to.
* **Fields of an HTTP request body** (`request_schema_field`,
  `request_effort_field`). ollama's `/api/generate` takes a JSON schema in
  `format` and a thinking level in `think`; there is no argv. Each `[effort]`
  entry of an HTTP adapter is therefore one JSON literal, the value that
  field carries.
"""

from collections.abc import Mapping
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any

from .envelopes import _dotted_get, strip_ansi
from .errors import UsageError


@dataclass(frozen=True)
class EffortReport:
    """Where a CLI's output states the effort level it actually ran at."""

    match_field: str
    match: str
    path: str


def parse_effort_report(data: object, *, source: Path | str) -> EffortReport | None:
    if data is None:
        return None
    if not isinstance(data, dict) or set(data) != {"match_field", "match", "path"}:
        raise UsageError(
            f"{source}: effort_report must be a table of exactly match_field, match and path"
        )
    values = [data["match_field"], data["match"], data["path"]]
    if not all(isinstance(value, str) and value for value in values):
        raise UsageError(f"{source}: effort_report values must be non-empty strings")
    return EffortReport(*values)


def _string(source: Path | str, data: Mapping[str, Any], key: str) -> str:
    value = data.get(key, "")
    if not isinstance(value, str):
        raise UsageError(f"{source}: {key} must be a string")
    return value


@dataclass(frozen=True)
class OutputControls:
    effort_model_suffix: str = ""
    effort_report: EffortReport | None = None
    request_schema_field: str = ""
    request_effort_field: str = ""
    # False where the levels a friend accepts depend on its MODEL (opencode's
    # variants, ollama's thinking support): a preset would have to guess, and
    # a wrong guess fails the friend, so only an explicit effort reaches it.
    effort_presets: bool = True


def parse_output_controls(
    data: Mapping[str, Any],
    *,
    source: Path | str,
    transport: str,
    effort_kind: str,
    effort: Mapping[str, list[str]],
) -> OutputControls:
    """Validate the declarations above against the adapter they sit in."""
    controls = OutputControls(
        effort_model_suffix=_string(source, data, "effort_model_suffix"),
        effort_report=parse_effort_report(data.get("effort_report"), source=source),
        request_schema_field=_string(source, data, "request_schema_field"),
        request_effort_field=_string(source, data, "request_effort_field"),
        effort_presets=data.get("effort_presets", True),
    )
    if not isinstance(controls.effort_presets, bool):
        raise UsageError(f"{source}: effort_presets must be true or false")
    if transport != "http" and (controls.request_schema_field or controls.request_effort_field):
        raise UsageError(f"{source}: request_*_field declarations need transport = 'http'")
    if transport == "http" and controls.effort_model_suffix:
        raise UsageError(f"{source}: effort_model_suffix is for exec adapters")
    if (effort_kind == "reported") != (controls.effort_report is not None):
        raise UsageError(f"{source}: effort_kind 'reported' and [effort_report] go together")
    if controls.effort_model_suffix and any(effort.values()):
        raise UsageError(
            f"{source}: an effort_model_suffix adapter's [effort] levels carry no argv"
        )
    if transport == "http" and effort:
        if not controls.request_effort_field:
            raise UsageError(f"{source}: an http adapter's [effort] needs request_effort_field")
        for level, values in effort.items():
            try:
                if len(values) != 1:
                    raise ValueError
                json.loads(values[0])
            except ValueError as exc:
                raise UsageError(
                    f"{source}: effort.{level} of an http adapter must be one JSON literal"
                ) from exc
    return controls


def http_effort_value(effort: Mapping[str, list[str]], level: str) -> object:
    """The JSON value an HTTP adapter's request carries for `level`."""
    return json.loads(effort[level][0])


def observed_effort(raw: str, report: EffortReport | None) -> str | None:
    """The level the LAST matching event says the friend ran at, or None.

    The last one, because that is the turn that produced the answer; every
    turn of a pi run reports the same level, but a final turn is the one a
    reader is judging. Never raises: like usage, this is observational.
    """
    if report is None:
        return None
    found: str | None = None
    for line in strip_ansi(raw).splitlines():
        if report.match not in line:
            continue
        try:
            event = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(event, dict) or _dotted_get(event, report.match_field) != report.match:
            continue
        value = _dotted_get(event, report.path)
        if isinstance(value, str) and value and len(value) <= 32:
            found = value
    return found
