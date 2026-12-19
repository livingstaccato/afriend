"""Effort presets -- spec §10, §10.1.

**Inherit, don't override.** Each CLI carries a model and effort its owner
chose deliberately; overriding silently produces surprise behaviour and
surprise cost, and inheriting is the only policy correct on an unseen
machine. So `inherit` is the default and emits no flags at all.

`thorough` is "maximum *available* effort per friend", which is uneven by
construction: claude reaches `max`, codex `xhigh`, agy stops at `high`, and
kimi has no effort control whatsoever. That unevenness is why the report
header states the effort each friend actually received -- otherwise a weak
critique from a friend that topped out low reads as a signal about the
artifact when it is a signal about the flag matrix.

**Presets leave OpenCode and Ollama alone** (`effort_presets = false`).
OpenCode 2.5.1 selects effort as a model variant (`provider/model#variant`),
and each model has its own variant list: `verda/glm-5-4` has
low/medium/high/max and refuses minimal/xhigh. Ollama refuses any thinking
level for a model without thinking. A preset cannot know the operator's
model, and a wrong guess fails the friend, so only an explicit `effort`
reaches either. Pi's `--thinking` warns and continues on an invalid level,
so its effort is `reported`: afriend reads the level pi says it ran at back
from the output. Kimi Code has no per-invocation effort control at all
(thinking effort lives in its config.toml), so it reports no effort levels.
"""

from .adapters import Adapter

INHERIT = "inherit"
THOROUGH = "thorough"
CHEAP = "cheap"
PRESETS = (INHERIT, THOROUGH, CHEAP)

# §7: `gate` defaults to thorough. It is the mode that fails a build, so
# spending more per friend is the right default there and nowhere else.
DEFAULT_PRESET_FOR_MODE = {"gate": THOROUGH}

# Best-first. `thorough` walks this and takes the first level an adapter
# actually declares, rather than naming one key and failing on adapters that
# do not have it -- build_argv raises UsageError for an unsupported effort,
# so a fixed key would turn "run thoroughly" into "refuse to run".
_THOROUGH_ORDER = ("max", "xhigh", "high", "medium", "low")
_CHEAP_ORDER = ("low", "medium", "high")


def default_preset(mode: str) -> str:
    return DEFAULT_PRESET_FOR_MODE.get(mode, INHERIT)


def effort_for(preset: str, adapter: Adapter) -> str | None:
    """The effort level `preset` selects for this adapter, or None.

    None means "emit no effort flag", which is both `inherit`'s whole
    behaviour and the honest answer for an adapter with no effort table
    (kimi) or whose levels depend on the model (`effort_presets = false`).
    """
    if preset == INHERIT or not adapter.effort or not adapter.controls.effort_presets:
        return None
    order = _THOROUGH_ORDER if preset == THOROUGH else _CHEAP_ORDER
    for level in order:
        if level in adapter.effort:
            return level
    return None


def unverifiable_note(preset: str, adapter: Adapter) -> str | None:
    """A note for a friend whose effort cannot be confirmed (§18.8).

    Returned rather than raised: the run should still happen. What must not
    happen is a report that implies `thorough` was honoured everywhere when
    one friend's effective effort cannot be independently confirmed.
    """
    if preset == INHERIT or adapter.effort_kind != "unverified":
        return None
    return (
        f"{adapter.name} reports effort as unverified: the adapter cannot confirm "
        f"its effective effort, so --preset {preset} cannot be confirmed for it. "
        "The level it actually ran at is unknown."
    )


def no_effort_note(preset: str, adapter: Adapter) -> str | None:
    """A note for a friend that has no effort concept a preset can set."""
    if preset == INHERIT:
        return None
    if adapter.effort and not adapter.controls.effort_presets:
        return (
            f"{adapter.name}'s effort levels depend on its model, so --preset {preset} "
            "changes nothing for it; set an explicit effort on the friend instead."
        )
    if adapter.effort:
        return None
    return f"{adapter.name} has no effort levels, so --preset {preset} changes nothing for it."
