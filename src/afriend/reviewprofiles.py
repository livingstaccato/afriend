"""Built-in, deliberately narrow review profiles."""

from collections.abc import Mapping
from dataclasses import dataclass, field as dataclass_field
from types import MappingProxyType
from typing import Final

from . import roundcontrols
from .cliargs import RUN_MODES
from .errors import UsageError
from .presets import PRESETS
from .qualification import QUALIFICATION_POLICIES
from .trust import validate_lens


def _empty_settings() -> Mapping[str, object]:
    """Make an immutable, independent settings mapping for each profile."""
    return MappingProxyType({})


@dataclass(frozen=True)
class ReviewProfile:
    """A named run-mode default.

    Built-in profiles carry no authority. A custom profile -- the operator's
    own, in user-level session configuration -- may additionally name
    providers to grant external tools (`allow_external_tools`), so a
    "trusted" profile can grant what the default profile does not.
    """

    name: str
    mode: str
    settings: Mapping[str, object] = dataclass_field(default_factory=_empty_settings)


SAFE_FIELDS: Final[frozenset[str]] = frozenset(
    {
        "mode",
        "preset",
        "lenses",
        "max_friends",
        "require_friends",
        "timeout",
        "max_rounds",
        "max_calls",
        "max_wall_clock",
        "max_loop_iterations",
        "max_tokens",
        "qualification_policy",
        "judging_effort",
        "critique_tool_budget",
    }
)


# Fields that confer authority. Accepted only in custom profiles, validated
# against the installed adapters at run time, and never restored on resume
# (a resumed run's profile is provenance, not a current-session input).
AUTHORITY_FIELDS: Final[frozenset[str]] = frozenset({"allow_external_tools"})


def validate_profile_setting(field: str, value: object) -> object:
    """Validate one custom-profile setting, including authority fields."""
    if field == "allow_external_tools":
        if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
            raise UsageError("profile allow_external_tools must be a list of provider names")
        if "*" in value:
            raise UsageError(
                "profile allow_external_tools must name providers; '*' is a per-run "
                "flag only (--allow-external-tools='*')"
            )
        if len(value) != len(set(value)):
            raise UsageError("profile allow_external_tools contains a duplicate provider")
        return tuple(sorted(value))
    return validate_safe_setting(field, value)


_BUILTINS: Final[Mapping[str, ReviewProfile]] = MappingProxyType(
    {
        "quick": ReviewProfile(name="quick", mode="report"),
        "balanced": ReviewProfile(name="balanced", mode="crossexam"),
        "thorough": ReviewProfile(name="thorough", mode="loop"),
    }
)


def builtins() -> Mapping[str, ReviewProfile]:
    """Return the immutable built-in profile registry."""
    return _BUILTINS


def names() -> tuple[str, ...]:
    """Return stable, sorted built-in profile names."""
    return tuple(sorted(_BUILTINS))


def get(name: str) -> ReviewProfile | None:
    """Look up one built-in profile without raising for an unknown name."""
    return _BUILTINS.get(name)


def resolve(name: str, custom: Mapping[str, Mapping[str, object]]) -> ReviewProfile | None:
    """Resolve a safe custom profile through its validated inheritance chain."""
    builtin = get(name)
    if builtin is not None:
        return builtin
    definition = custom.get(name)
    if definition is None:
        return None
    chain: list[Mapping[str, object]] = []
    seen: set[str] = set()
    current_name = name
    while current_name not in _BUILTINS:
        if current_name in seen:
            raise UsageError(f"review profile {name!r} has an inheritance cycle")
        seen.add(current_name)
        current = custom.get(current_name)
        if current is None:
            raise UsageError(f"review profile {name!r} has unknown base {current_name!r}")
        chain.append(current)
        base = current.get("base")
        if not isinstance(base, str):
            raise UsageError(f"review profile {name!r} has an invalid base")
        current_name = base
    base_profile = _BUILTINS[current_name]
    settings: dict[str, object] = dict(base_profile.settings)
    mode = base_profile.mode
    for item in reversed(chain):
        for field, value in item.items():
            if field == "base":
                continue
            if field == "mode":
                mode = str(value)
            else:
                settings[field] = value
    return ReviewProfile(name=name, mode=mode, settings=MappingProxyType(settings))


def validate_safe_setting(field: str, value: object) -> object:
    """Validate one declarative profile setting without exposing authority controls."""
    if field not in SAFE_FIELDS:
        raise UsageError(f"profile has unknown fields: {field!r}")
    if field == "mode":
        if value not in RUN_MODES:
            raise UsageError(f"profile mode must be one of {list(RUN_MODES)}")
        return value
    if field == "preset":
        if value not in PRESETS:
            raise UsageError(f"profile preset must be one of {sorted(PRESETS)}")
        return value
    if field == "lenses":
        if (
            not isinstance(value, list)
            or not value
            or not all(isinstance(item, str) and item for item in value)
        ):
            raise UsageError("profile lenses must be a non-empty list of names")
        return tuple(validate_lens(item) for item in value)
    if field == "judging_effort":
        return roundcontrols.validate_judging_effort(value)
    if field == "critique_tool_budget":
        return roundcontrols.validate_tool_budget(value)
    if field == "qualification_policy":
        if value not in QUALIFICATION_POLICIES:
            raise UsageError(
                f"profile qualification_policy must be one of {list(QUALIFICATION_POLICIES)}"
            )
        return value
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise UsageError(f"profile {field} must be a positive integer")
    return value
