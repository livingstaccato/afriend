"""Core run.json metadata contract, constants, and row validators.

Lives in the core package (with no ``commands/`` imports) so both core modules
such as ``rounds`` and command-layer modules such as ``runmeta``,
``runmeta_restore``, ``runmeta_checkpoint``, ``runmeta_schema``,
``resumevalidation``, and ``checkpoint`` depend strictly downward on one
definition of the persisted metadata contract.
"""

from collections.abc import Mapping
from typing import Any

from . import egresshint, netpolicy
from .adapters import MODEL_SOURCES
from .cliargs import MERGE_CHOICES, RUN_MODES
from .dispatch import STDERR_TAIL_CHARS, _stderr_tail, failure_summary
from .errors import UsageError
from .guarantees import row_error as guarantees_row_error
from .outcomes import MAX_JSON_SAFE_INTEGER
from .presets import PRESETS
from .readiness import can_be_host_provider
from .reportedmodel import row_error as reported_model_error
from .trust import validate_roster_entry
from .usage import row_usage_error
from .workspaceassets import normalize_workspace_asset_audits

# 5, not 4: `successful_friend_ids` changed meaning in this release. It
# recorded independent friends only; it now records every success, advisory
# host included, because the audit rows it is checked against have always
# listed all of them.
CURRENT_SCHEMA_VERSION = 5

IMPLEMENTED_MODES = frozenset(RUN_MODES)
# Every mode that judges claims after critiquing them. `report` stops at the
# critique round; the rest all run cross-examination and differ only in what
# they do with its result.
JUDGING_MODES = frozenset({"crossexam", "gate", "loop"})

_RESUMABLE_ARGS = (
    "mode",
    "profile",
    "preset",
    "merge",
    "timeout",
    "attributed",
    "include_self",
    "host_provider",
    "enable_provider",
    "disable_provider",
    "max_rounds",
    "max_calls",
    "max_wall_clock",
    "max_loop_iterations",
    "model",
    "effort",
    "roster",
    "lens",
    "max_friends",
    "require_friends",
    "keep",
    "qualification_policy",
    "judging_effort",
    "critique_tool_budget",
    # The token budget (#22), frozen with its source and the per-provider caps
    # user configuration held at the start: a resume keeps the budget the
    # run began under rather than re-reading configuration mid-run.
    "max_tokens",
    "max_tokens_source",
    "provider_max_tokens",
)

# Invocation-local authority grants are recorded for audit and continuity,
# but never restored from attacker-editable run.json. A resume must repeat
# any non-default grant exactly on its own command line.
_SECURITY_GRANTS: dict[str, tuple[type, object]] = {
    "allow_external_tools": (list, []),
    "allow_unsandboxed_friend": (bool, False),
    "unsafe_extra_args": (str, None),
    "i_accept_unsandboxed": (bool, False),
    "pass_env": (list, []),
    "allow_port": (list, []),
}

_OPTIONAL_STRINGS = {
    "preset",
    "profile",
    "host_provider",
    "model",
    "effort",
    "roster",
    "qualification_policy",
    "judging_effort",
    "max_tokens_source",
}
_STRING_SETTINGS = {"mode", "merge"}
_BOOL_SETTINGS = {"attributed", "keep"}
_OPTIONAL_BOOLS = {"include_self"}
_LIST_SETTINGS = {"enable_provider", "disable_provider", "lens"}
_OPTIONAL_INTS = {
    "max_friends",
    "max_calls",
    "require_friends",
    "critique_tool_budget",
    "max_tokens",
}
_INT_SETTINGS = {
    "timeout",
    "max_rounds",
    "max_wall_clock",
    "max_loop_iterations",
}

_SUCCESS_STATUSES = frozenset({"ok", "ok [orphans suspected]"})
_OPTIONAL_FRIEND_STRINGS = frozenset(
    {
        "transport",
        "network_egress",
        "declared_scope",
        "scope",
        "external_tool_policy",
        "external_tools",
        "diagnostics",
        "diagnostics_path",
    }
)
_OPTIONAL_FRIEND_BOOLS = frozenset(
    {"write_protected", "readonly", "os_confined", "independent", "host_self_review"}
)
_OPTIONAL_FRIEND_STRING_LISTS = frozenset({"external_tool_sources", "deny_external_tools_argv"})


def _resume_type_error(name: str, value: object) -> UsageError:
    return UsageError(
        f"cannot resume: saved --{name.replace('_', '-')} has invalid type/value {value!r}"
    )


def _validate_saved_setting(name: str, value: object) -> None:
    if name in _OPTIONAL_STRINGS and value is not None and not isinstance(value, str):
        raise _resume_type_error(name, value)
    if name in _STRING_SETTINGS and not isinstance(value, str):
        raise _resume_type_error(name, value)
    if name in _BOOL_SETTINGS and not isinstance(value, bool):
        raise _resume_type_error(name, value)
    if name in _OPTIONAL_BOOLS and value is not None and not isinstance(value, bool):
        raise _resume_type_error(name, value)
    if name in _LIST_SETTINGS and (
        not isinstance(value, list) or not all(isinstance(item, str) for item in value)
    ):
        raise _resume_type_error(name, value)
    if (
        name in _OPTIONAL_INTS
        and value is not None
        and (isinstance(value, bool) or not isinstance(value, int))
    ):
        raise _resume_type_error(name, value)
    if name in _INT_SETTINGS and (isinstance(value, bool) or not isinstance(value, int)):
        raise _resume_type_error(name, value)
    if (
        name == "provider_max_tokens"
        and value is not None
        and (
            not isinstance(value, dict)
            or not all(
                isinstance(key, str) and type(cap) is int and cap > 0 for key, cap in value.items()
            )
        )
    ):
        raise _resume_type_error(name, value)
    choices: tuple[str, ...] | None = None
    if name == "mode":
        choices = RUN_MODES
    elif name == "merge":
        choices = MERGE_CHOICES
    elif name == "preset" and value is not None:
        choices = PRESETS
    if choices is not None and value not in choices:
        raise _resume_type_error(name, value)


def _validate_saved_grant(name: str, value: object, expected_type: type) -> None:
    valid = isinstance(value, expected_type)
    if expected_type is bool:
        valid = type(value) is bool
    elif name == "pass_env":
        valid = isinstance(value, list) and all(isinstance(item, str) for item in value)
    elif name == "unsafe_extra_args":
        valid = value is None or isinstance(value, str)
    elif name == "allow_port":
        valid = isinstance(value, list) and all(
            type(item) is int and 1 <= item <= 65535 for item in value
        )
    elif name == "allow_external_tools":
        valid = isinstance(value, list) and all(isinstance(item, str) for item in value)
    if not valid:
        raise _resume_type_error(name, value)


def _normalize_saved_grants(value: object) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise UsageError("cannot resume: external tool grants must be a list of strings")
    grants = list(value)
    if len(grants) != len(set(grants)):
        raise UsageError("cannot resume: saved --allow-external-tools contains duplicates")
    if "*" in grants and grants != ["*"]:
        raise UsageError(
            "cannot resume: saved --allow-external-tools global '*' grant must be used alone"
        )
    return sorted(grants)


def _frozen_host_context(
    meta: dict[str, Any], saved: dict[str, Any]
) -> tuple[bool, str | None, bool | None]:
    has_host = "detected_host" in meta
    has_inclusion = "effective_include_self" in meta
    if has_host != has_inclusion:
        raise UsageError(
            "cannot resume: frozen host metadata must record both detected_host "
            "and effective_include_self"
        )
    if has_host:
        detected_host = meta["detected_host"]
        effective_include_self = meta["effective_include_self"]
        if detected_host is not None and (type(detected_host) is not str or not detected_host):
            raise UsageError("cannot resume: saved detected_host must be a nonempty string or null")
        if type(effective_include_self) is not bool:
            raise UsageError("cannot resume: saved effective_include_self must be a boolean")
        return True, detected_host, effective_include_self

    explicit_host = saved.get("host_provider")
    if isinstance(explicit_host, str) and explicit_host:
        requested = saved.get("include_self")
        # Legacy metadata from before `effective_include_self` was recorded.
        # Those runs were made when a Codex host was included by default, so
        # replaying history must use that rule -- not today's, which excludes
        # every host alike unless --include-self was given.
        effective = requested if type(requested) is bool else explicit_host == "codex"
        return True, explicit_host, effective
    return False, None, None


def _validated_roster_entries(
    value: object,
    *,
    detected_host: str | None = None,
    host_context_known: bool = False,
) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        raise UsageError("cannot resume: saved roster must be a list")
    validated: list[dict[str, Any]] = []
    for entry in value:
        if not isinstance(entry, dict):
            raise UsageError("cannot resume: each saved roster entry must be an object")
        candidate = dict(entry)
        for field_name in ("name", "cli", "lens", "scope"):
            if not isinstance(candidate.get(field_name), str):
                raise UsageError(
                    f"cannot resume: saved roster field {field_name!r} must be a string"
                )
        for field_name in ("model", "effort"):
            if candidate.get(field_name) is not None and not isinstance(
                candidate.get(field_name), str
            ):
                raise UsageError(
                    f"cannot resume: saved roster field {field_name!r} must be a string or null"
                )
        if "model_source" not in candidate:
            candidate["model_source"] = (
                "cli-default" if candidate.get("model") is None else "recorded-unknown"
            )
        elif (
            type(candidate["model_source"]) is not str
            or candidate["model_source"] not in MODEL_SOURCES
        ):
            raise UsageError(
                "cannot resume: saved roster field 'model_source' must be one of "
                f"{sorted(MODEL_SOURCES)}"
            )
        source = candidate["model_source"]
        model = candidate.get("model")
        source_requires_model = source not in {"cli-default"}
        source_forbids_model = source == "cli-default"
        if (source_requires_model and (not isinstance(model, str) or not model)) or (
            source_forbids_model and model is not None
        ):
            raise UsageError(
                "cannot resume: saved roster field 'model_source' conflicts with its model value"
            )
        for field_name in ("independent", "host_self_review", "fresh_host_worker"):
            if field_name in candidate and type(candidate[field_name]) is not bool:
                raise UsageError(
                    f"cannot resume: saved roster field {field_name!r} must be a boolean"
                )
        ambiguous_possible_host = (
            not host_context_known
            and can_be_host_provider(candidate["cli"])
            and ("independent" not in candidate or "host_self_review" not in candidate)
        )
        if host_context_known:
            fresh_host_worker = candidate.get("fresh_host_worker", False)
            expected_host = candidate["cli"] == detected_host and not fresh_host_worker
            expected_independent = not expected_host
            for field_name, expected in (
                ("independent", expected_independent),
                ("host_self_review", expected_host),
            ):
                if field_name in candidate and candidate[field_name] != expected:
                    raise UsageError(
                        f"cannot resume: saved roster field {field_name!r} "
                        "conflicts with the frozen detected host"
                    )
                candidate[field_name] = expected
        elif ambiguous_possible_host:
            candidate["independent"] = False
            candidate["host_self_review"] = False
        if candidate.get("host_self_review") is True and candidate.get("independent", True):
            raise UsageError(
                "cannot resume: saved roster host_self_review cannot also be independent"
            )
        validate_roster_entry(
            {
                key: item
                for key, item in candidate.items()
                if key
                not in {"independent", "host_self_review", "model_source", "fresh_host_worker"}
            }
        )
        candidate.setdefault("independent", True)
        candidate.setdefault("host_self_review", False)
        candidate.setdefault("fresh_host_worker", False)
        validated.append(candidate)
    return validated


def _friend_error(index: int, detail: str) -> UsageError:
    return UsageError(f"cannot resume: saved friends[{index}] {detail}")


def _success_status(status: str) -> bool:
    return status in _SUCCESS_STATUSES or status.startswith("ok (diagnostics: ")


def _validate_tagged_failure(
    index: int,
    payload: str,
    *,
    marker: str,
    suffix: str,
    label: str,
) -> None:
    before_suffix, separator, trailing = payload.rpartition(suffix)
    if not separator or trailing:
        raise _friend_error(index, f"{label} diagnostic reference is malformed")
    reason, found_marker, summary = before_suffix.partition(marker)
    if not found_marker or not reason or failure_summary(reason) != reason:
        raise _friend_error(index, "failure reason is not a bounded sanitized summary")
    if not summary or len(summary) > STDERR_TAIL_CHARS or _stderr_tail(summary) != summary:
        raise _friend_error(index, f"{label} diagnostics is not a bounded sanitized summary")


def _validate_status(index: int, row: dict[str, Any], status: str) -> None:
    """Validate status even when an attacker removes its supporting fields."""
    has_diagnostics = "diagnostics" in row or "diagnostics_path" in row
    orphan_suffix = " [orphans suspected]"
    orphan = status.endswith(orphan_suffix)
    body = status.removesuffix(orphan_suffix) if orphan else status
    expected_err_path = f"round-{row['round']}/{row['name']}.err"
    expected_raw_path = f"round-{row['round']}/{row['name']}.raw"
    stderr_marker = " (stderr: "
    stderr_suffix = f"; full text in {expected_err_path})"
    provider_marker = " (provider: "
    provider_suffix = f"; full text in {expected_raw_path})"

    if not has_diagnostics:
        if body.startswith("ok (diagnostics: "):
            raise _friend_error(index, "status has no bounded diagnostic summary fields")
        if body == "ok":
            return
        if body.startswith("failed: "):
            payload = body[len("failed: ") :]
            if provider_marker in payload:
                _validate_tagged_failure(
                    index,
                    payload,
                    marker=provider_marker,
                    suffix=provider_suffix,
                    label="provider",
                )
                return
            if stderr_marker in payload:
                _validate_tagged_failure(
                    index,
                    payload,
                    marker=stderr_marker,
                    suffix=stderr_suffix,
                    label="stderr",
                )
                return
            reason = payload
            if not reason or failure_summary(reason) != reason:
                raise _friend_error(index, "failure reason is not a bounded sanitized summary")
            return
        if body.startswith("skipped: "):
            reason = body[len("skipped: ") :]
            if not reason or _stderr_tail(reason) != reason:
                raise _friend_error(index, "skip reason is not a bounded sanitized summary")
            return
        raise _friend_error(index, "status is not a recognized friend result")

    diagnostics = row.get("diagnostics")
    path = row.get("diagnostics_path")
    if type(diagnostics) is not str or len(diagnostics) > STDERR_TAIL_CHARS:
        raise _friend_error(index, "diagnostics must be a bounded string")
    if diagnostics and _stderr_tail(diagnostics) != diagnostics:
        raise _friend_error(index, "diagnostics is not a sanitized summary")
    if status.startswith("ok (diagnostics: ") and not diagnostics:
        raise _friend_error(index, "status has no bounded diagnostic summary")
    if type(path) is not str or path != expected_err_path:
        raise _friend_error(index, "diagnostics_path does not match the friend capture")
    suffix = orphan_suffix if orphan else ""
    if body == "ok" or body.startswith("ok (diagnostics: "):
        expected = "ok"
        if diagnostics:
            expected += f" (diagnostics: {diagnostics}; full text in {path})"
        if status != expected + suffix:
            raise _friend_error(index, "status disagrees with its diagnostic summary")
        return
    if body.startswith("failed: "):
        payload = body[len("failed: ") :]
        if provider_marker in payload:
            # Provider errors take precedence over stderr diagnostics in
            # rounds.persist_result even when stderr was also captured.
            _validate_tagged_failure(
                index,
                payload,
                marker=provider_marker,
                suffix=provider_suffix,
                label="provider",
            )
            return
        reason = payload.split(stderr_marker, 1)[0]
        if not reason or failure_summary(reason) != reason:
            raise _friend_error(index, "failure reason is not a bounded sanitized summary")
        expected = f"failed: {reason}"
        if diagnostics:
            expected += f" (stderr: {diagnostics}; full text in {path})"
        if status != expected + suffix:
            raise _friend_error(index, "status disagrees with its diagnostic summary")
        return
    raise _friend_error(index, "diagnostic fields are unsupported for this status")


def normalize_friend_rows(
    value: object,
    roster_names: set[str],
    roster_roles: Mapping[str, tuple[bool, bool]] | None = None,
) -> list[dict[str, Any]]:
    """Validate every saved row before it can reach resume logic or report rendering."""
    if type(value) is not list:
        raise UsageError("cannot resume: saved friends must be a list")
    normalized: list[dict[str, Any]] = []
    for index, raw in enumerate(value):
        if type(raw) is not dict:
            raise _friend_error(index, "must be an object")
        row = dict(raw)
        name = row.get("name")
        if type(name) is not str or not name:
            raise _friend_error(index, "name must be a nonempty string")
        if name not in roster_names:
            raise _friend_error(index, "name is outside the frozen roster")
        round_no = row.get("round")
        if type(round_no) is not int or not 1 <= round_no <= MAX_JSON_SAFE_INTEGER:
            raise _friend_error(index, "round must be a positive integer")
        status = row.get("status")
        if type(status) is not str or not (
            _success_status(status)
            or (status.startswith("failed: ") and len(status) > len("failed: "))
            or (status.startswith("skipped: ") and len(status) > len("skipped: "))
        ):
            raise _friend_error(index, "status is not a recognized friend result")
        for field in ("model", "effort"):
            if field not in row or (row[field] is not None and type(row[field]) is not str):
                raise _friend_error(index, f"{field} must be a string or null")
        for field in _OPTIONAL_FRIEND_STRINGS:
            if field in row and type(row[field]) is not str:
                raise _friend_error(index, f"{field} must be a string")
        for field in _OPTIONAL_FRIEND_BOOLS:
            if field in row and type(row[field]) is not bool:
                raise _friend_error(index, f"{field} must be a boolean")
        ports = row.get("allowed_ports", [])
        if type(ports) is not list or any(
            type(port) is not int or not 1 <= port <= 65535 for port in ports
        ):
            raise _friend_error(index, "allowed_ports must be a list of ports")
        spans = row.get("allowed_port_ranges", [])
        if type(spans) is not list or any(
            type(span) is not list
            or len(span) != 2
            or any(type(port) is not int or not 1 <= port <= 65535 for port in span)
            or span[0] > span[1]
            for span in spans
        ):
            raise _friend_error(index, "allowed_port_ranges must be a list of [low, high]")
        non_tcp = row.get("non_tcp_egress", netpolicy.NON_TCP_UNFILTERED)
        if type(non_tcp) is not str or non_tcp not in netpolicy.NON_TCP_VALUES:
            raise _friend_error(index, "non_tcp_egress is not a recorded non-TCP filter")
        blocked_error = egresshint.check_recorded(row)
        if blocked_error is not None:
            raise _friend_error(index, blocked_error)
        for field in _OPTIONAL_FRIEND_STRING_LISTS:
            item = row.get(field, [])
            if type(item) is not list or any(type(entry) is not str for entry in item):
                raise _friend_error(index, f"{field} must be a list of strings")
        # Optional: rows written before #6 recorded no usage, and must load.
        usage_error = row_usage_error(row) or guarantees_row_error(row) or reported_model_error(row)
        if usage_error is not None:
            raise _friend_error(index, usage_error)
        if "workspace_assets" in row:
            try:
                row["workspace_assets"] = normalize_workspace_asset_audits(row["workspace_assets"])
            except UsageError as exc:
                raise _friend_error(index, str(exc)) from exc
        if (
            "write_protected" in row
            and "readonly" in row
            and row["write_protected"] != row["readonly"]
        ):
            raise _friend_error(index, "has ambiguous write-protection fields")
        if "declared_scope" in row and "scope" in row and row["declared_scope"] != row["scope"]:
            raise _friend_error(index, "has ambiguous scope fields")
        if roster_roles is not None:
            independent, host_self_review = roster_roles[name]
            for field, expected in (
                ("independent", independent),
                ("host_self_review", host_self_review),
            ):
                if field in row and row[field] != expected:
                    raise _friend_error(index, f"{field} conflicts with the frozen roster")
                row[field] = expected
        _validate_status(index, row, status)
        normalized.append(row)
    return normalized


def successful_friend_ids_from_audit(rows: list[dict[str, Any]], critique_round: int) -> list[str]:
    """Derive quorum only from the pending iteration's completed critique round."""
    if rows and not any(row["round"] == critique_round for row in rows):
        raise UsageError("cannot resume: saved friends have no rows for the pending critique round")
    status_by_name: dict[str, str] = {}
    ordered_names: list[str] = []
    for row in rows:
        if row["round"] != critique_round:
            continue
        name = row["name"]
        status = row["status"]
        prior = status_by_name.get(name)
        if prior is not None and prior != status:
            raise UsageError(
                "cannot resume: saved friends contain ambiguous duplicate statuses "
                f"for {name!r} in critique round {critique_round}"
            )
        if name not in status_by_name:
            ordered_names.append(name)
        status_by_name[name] = status
    return [name for name in ordered_names if _success_status(status_by_name[name])]


def any_friend_succeeded(rows: list[dict[str, Any]]) -> bool:
    """Whether any persisted result was usable, advisory or independent."""
    return any(_success_status(str(row["status"])) for row in rows)
