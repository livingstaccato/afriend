"""The model a friend's CLI named in its own output, read declaratively.

Each adapter's `[reported_model]` table says where its output names a model,
the way `[usage]` says where its token counts are: dotted `paths` whose value
is a model name, or `keys` naming an object whose keys are model names
(claude's `modelUsage`). An adapter whose output has never been seen naming
one says so in `unavailable`.

The name is what the CLI said, not proof of the backend model that answered:
a proxy or an alias can put anything there. Every surface that shows it says
"reported", and qualification policy keeps using the requested identifiers.

A row records `reported_model`: `{"models": [...], "source": "...",
"mixed": bool}`, or null with a `reported_model_unavailable` reason. A row
without either predates this field: "not recorded".
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import json
import re
from typing import Any

from . import usage
from .envelopes import _dotted_get
from .errors import UsageError
from .usage import SESSION_LOG, UsageSpec, json_events

NOT_REPORTED = "the CLI named no model in this output"
NO_SOURCE = "afriend declares no reported-model source for this CLI"
UNSAFE = "the CLI named a model afriend cannot display safely"
NOT_RECORDED = "not recorded"
CAVEAT = (
    "**Reported model:** the name each CLI printed in its own output (where "
    "from: `reported_model.source` in run.json). It is what the CLI said, not "
    "proof of the backend model that answered. A requested and a reported name "
    "are compared after dropping any provider prefix (up to the last `/`), a "
    "bracketed suffix such as `[1m]`, and letter case; a requested alias without "
    "digits (`opus`) matches a reported name that contains it."
)
MAX_MODELS = 8
MAX_REASON_CHARS = 300
_SAFE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+\[\]-]{0,119}")
_KEYS = frozenset({"match_field", "match", "paths", "keys", "source", "unavailable"})


@dataclass(frozen=True)
class ModelSpec:
    """Where one CLI's output names its model. See the module docstring."""

    match_field: str = ""
    match: str = ""
    paths: tuple[str, ...] = ()
    keys: tuple[str, ...] = ()
    source: str = "stdout"
    unavailable: str = ""


# The test-only "fake" cli: its usage events may carry a `model`.
FAKE_SPEC = ModelSpec(match_field="type", match="fake.usage", paths=("model",))


def _paths(source: str, key: str, value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(p, str) and p for p in value):
        raise UsageError(f"{source}: reported_model.{key} must be a list of nonempty dotted paths")
    return tuple(value)


def parse_spec(data: object, *, source: object = "adapter") -> ModelSpec | None:
    """Build a ModelSpec from an adapter TOML's `[reported_model]` table."""
    if data is None:
        return None
    where = str(source)
    if not isinstance(data, dict):
        raise UsageError(f"{where}: reported_model must be a table")
    unknown = set(data) - _KEYS
    if unknown:
        raise UsageError(f"{where}: unknown reported_model keys {sorted(unknown)}")
    strings = {key: data.get(key, "") for key in ("match_field", "match", "unavailable")}
    if not all(isinstance(value, str) for value in strings.values()):
        raise UsageError(f"{where}: reported_model match keys and unavailable are strings")
    origin = data.get("source", "stdout")
    if origin not in ("stdout", SESSION_LOG):
        raise UsageError(f"{where}: reported_model.source must be stdout or {SESSION_LOG}")
    if bool(strings["match_field"]) != bool(strings["match"]):
        raise UsageError(f"{where}: reported_model.match_field and match go together")
    spec = ModelSpec(
        match_field=strings["match_field"],
        match=strings["match"],
        paths=_paths(where, "paths", data.get("paths")),
        keys=_paths(where, "keys", data.get("keys")),
        source=origin,
        unavailable=strings["unavailable"],
    )
    declared = bool(spec.paths or spec.keys)
    if spec.unavailable and (declared or spec.match):
        raise UsageError(f"{where}: reported_model.unavailable excludes every other key")
    if not spec.unavailable and not declared:
        raise UsageError(f"{where}: reported_model needs paths or keys, or an `unavailable` reason")
    return spec


def spec_for(cli: str, registry: Mapping[str, Any]) -> ModelSpec | None:
    """The declaration for a friend's cli, the test-only fake included."""
    if cli == "fake":
        return FAKE_SPEC
    found = getattr(registry.get(cli), "reported_model", None)
    return found if isinstance(found, ModelSpec) else None


def source_text(spec: ModelSpec | None, stdout: str, session_log: str) -> str:
    """The text `spec` reads: the CLI's session log, or its stdout."""
    return session_log if spec is not None and spec.source == SESSION_LOG else stdout


def describe(spec: ModelSpec) -> str:
    """Where the name came from, in words, for run.json and the report."""
    where = "session log" if spec.source == SESSION_LOG else "stdout"
    fields = [*spec.paths, *(f"keys of {key}" for key in spec.keys)]
    scope = f" of `{spec.match}` events" if spec.match else ""
    return f"{where}: {', '.join(fields)}{scope}"


def _names(event: Mapping[str, Any], spec: ModelSpec) -> Iterable[object]:
    for path in spec.paths:
        yield _dotted_get(event, path)
    for path in spec.keys:
        found = _dotted_get(event, path)
        if isinstance(found, dict):
            yield from found


def extract(raw: str, spec: ModelSpec | None) -> tuple[list[str] | None, str | None]:
    """Return (distinct names in order of appearance, None) or (None, why).

    Never raises: like usage, this is observational and must not cost a
    friend its answer.
    """
    if spec is None:
        return None, NO_SOURCE
    if spec.unavailable:
        return None, spec.unavailable
    names: list[str] = []
    matched = unsafe = False
    for event in json_events(raw, spec.match):
        if spec.match_field and _dotted_get(event, spec.match_field) != spec.match:
            continue
        matched = True
        for name in _names(event, spec):
            if not isinstance(name, str) or not name:
                continue
            if _SAFE.fullmatch(name) is None:
                unsafe = True
            elif name not in names and len(names) < MAX_MODELS:
                names.append(name)
    if names:
        return names, None
    if unsafe:
        return None, UNSAFE
    if spec.match and not matched:
        where = "this run's session log" if spec.source == SESSION_LOG else "this output"
        return None, f"no '{spec.match}' event in {where}, so no model was named"
    return None, NOT_REPORTED


def unavailable_fields(reason: str | None) -> dict[str, Any]:
    """A null `reported_model` with its bounded reason."""
    return {
        "reported_model": None,
        "reported_model_unavailable": (reason or NOT_REPORTED)[:MAX_REASON_CHARS],
    }


def row_fields(raw: str, spec: ModelSpec | None) -> dict[str, Any]:
    """The `reported_model` (and, when null, its reason) row fields."""
    names, reason = extract(raw, spec)
    if names is None or spec is None:
        return unavailable_fields(reason)
    return {"reported_model": {"models": names, "source": describe(spec), "mixed": len(names) > 1}}


def meta_lines(fields: Mapping[str, Any]) -> str:
    text = f"reported_model={json.dumps(fields['reported_model'], sort_keys=True)}\n"
    if "reported_model_unavailable" in fields:
        text += f"reported_model_unavailable={fields['reported_model_unavailable']}\n"
    return text


def _valid_models(value: object) -> list[str] | None:
    if type(value) is not list or not 0 < len(value) <= MAX_MODELS:
        return None
    if any(type(name) is not str or _SAFE.fullmatch(name) is None for name in value):
        return None
    return list(value) if len(set(value)) == len(value) else None


def row_error(row: Mapping[str, Any]) -> str | None:
    """Why a persisted row's reported-model fields are invalid; absent is valid."""
    if "reported_model" not in row:
        return (
            None if "reported_model_unavailable" not in row else "orphan reported_model_unavailable"
        )
    value = row["reported_model"]
    reason = row.get("reported_model_unavailable")
    if value is None:
        if type(reason) is not str or not 0 < len(reason) <= MAX_REASON_CHARS:
            return "reported_model is null without a bounded reported_model_unavailable reason"
        return None
    if reason is not None:
        return "reported_model_unavailable alongside a reported_model"
    if type(value) is not dict or set(value) != {"models", "source", "mixed"}:
        return "reported_model must be null or an object with models, source and mixed"
    models = _valid_models(value["models"])
    if models is None:
        return f"reported_model.models must be 1-{MAX_MODELS} distinct displayable names"
    if type(value["source"]) is not str or not 0 < len(value["source"]) <= MAX_REASON_CHARS:
        return "reported_model.source must be a short string"
    if value["mixed"] is not (len(models) > 1):
        return "reported_model.mixed must say whether more than one model was named"
    return None


def models_of(row: Mapping[str, Any]) -> list[str] | None:
    """A row's reported names; [] when none was reported, None when the row
    predates the field (or holds something unreadable)."""
    if "reported_model" not in row or row_error(row) is not None:
        return None
    value = row["reported_model"]
    return list(value["models"]) if isinstance(value, dict) else []


def _norm(name: str) -> str:
    return re.sub(r"\[[^\]]*\]$", "", name.rsplit("/", 1)[-1]).strip().lower()


def differs(requested: object, reported: Iterable[str]) -> bool:
    """Whether a requested model matches none of the reported names."""
    names = [_norm(name) for name in reported]
    if not isinstance(requested, str) or not requested or not names:
        return False
    wanted = _norm(requested)
    alias = not any(char.isdigit() for char in wanted)
    return not any(
        wanted == name or (alias and wanted in re.split(r"[-_.:]", name)) for name in names
    )


def cell(requested_display: object, row: Mapping[str, Any]) -> str:
    """The friends-table model cell: requested, then what the CLI reported."""
    shown = str(requested_display)
    models = models_of(row)
    if models is None:
        return f"{shown} → reported model {NOT_RECORDED}"
    if not models:
        return f"{shown} → not reported"
    text = f"{shown} → reported {', '.join(models)}"
    if differs(row.get("model"), models):
        text += " (differs from requested)"
    if len(models) > 1:
        text += " (several models in one call)"
    return text


def _identity(entry: Mapping[str, Any]) -> str | None:
    cli, lens = entry.get("cli"), entry.get("lens")
    if not isinstance(cli, str) or not isinstance(lens, str):
        return None
    key = f"{cli}/{lens}"
    if isinstance(entry.get("model"), str) and entry["model"]:
        key += f"@{entry['model']}"
    if isinstance(entry.get("effort"), str) and entry["effort"]:
        key += f"+{entry['effort']}"
    return key


def by_identity(run_meta: Mapping[str, Any]) -> dict[str, list[str]]:
    """Ledger identity (and roster name) -> every model its rows reported."""
    by_name: dict[str, list[str]] = {}
    for row in run_meta.get("friends") or ():
        if isinstance(row, dict) and isinstance(row.get("name"), str):
            seen = by_name.setdefault(row["name"], [])
            seen.extend(name for name in models_of(row) or () if name not in seen)
    found: dict[str, list[str]] = {}
    for entry in run_meta.get("roster") or ():
        if isinstance(entry, dict) and by_name.get(str(entry.get("name"))):
            models = by_name[str(entry["name"])]
            found[str(entry["name"])] = models
            identity = _identity(entry)
            if identity is not None:
                found[identity] = models
    for name, models in by_name.items():
        if models:
            found.setdefault(name, models)
    return found


def attribute(key: str, mapping: Mapping[str, list[str]]) -> str:
    """`omp/security (gemini-4-neon)`, or the bare key when nothing was reported."""
    models = mapping.get(key)
    return f"{key} ({', '.join(models)})" if models else key


def suffix(key: str, mapping: Mapping[str, list[str]]) -> str:
    """Just the ` (model)` part of `attribute`, for an already-styled key."""
    models = mapping.get(key)
    return f" ({', '.join(models)})" if models else ""


def qualification_lines(run_meta: Mapping[str, Any]) -> list[str]:
    """Reported models beside the qualification result, as information only."""
    shown: list[str] = []
    for row in run_meta.get("friends") or ():
        models = models_of(row) if isinstance(row, dict) else None
        if models:
            shown.extend(f"{row['name']}: {name}" for name in models)
    if not shown:
        return []
    unique = list(dict.fromkeys(shown))
    return [
        "Reported by the CLIs (information only; the policy compares requested "
        "identifiers, and a reported name is not proof of the backend model): " + "; ".join(unique),
        "",
    ]


def status_fields(entry: Mapping[str, Any]) -> dict[str, Any]:
    """Validated names for a status row; nothing for an old or bad row."""
    models = models_of(entry)
    return {"reported_models": models} if models else {}


def status_suffix(row: Mapping[str, Any]) -> str:
    models = row.get("reported_models")
    valid = _valid_models(models)
    return f" reported_model={','.join(valid)}" if valid else ""


def observed_fields(
    stdout: str,
    session_log: str,
    log_error: str | None,
    usage_spec: UsageSpec | None,
    model_spec: ModelSpec | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """A friend row's usage and reported-model fields.

    Observational: a failure to read them, or a session log that could not
    be read (`log_error`), becomes the field's recorded reason and never the
    friend's failure -- by now the friend has answered.
    """
    try:
        token_usage = usage.row_fields(
            usage.source_text(usage_spec, stdout, session_log), usage_spec
        )
    except Exception as exc:  # observational boundary: recorded, never raised
        token_usage = {"usage": None, "usage_unavailable": _failed("usage", exc)}
    try:
        reported = row_fields(source_text(model_spec, stdout, session_log), model_spec)
    except Exception as exc:  # observational boundary: recorded, never raised
        reported = unavailable_fields(_failed("the reported model", exc))
    usage_from_log = usage_spec is not None and usage_spec.source == SESSION_LOG
    if log_error and usage_from_log and token_usage.get("usage") is None:
        token_usage["usage_unavailable"] = log_error[:MAX_REASON_CHARS]
    model_from_log = model_spec is not None and model_spec.source == SESSION_LOG
    if log_error and model_from_log and reported.get("reported_model") is None:
        reported = unavailable_fields(log_error)
    return token_usage, reported


def _failed(what: str, exc: BaseException) -> str:
    return f"reading {what} failed ({type(exc).__name__})"
