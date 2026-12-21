"""Per-round cost controls: a judging effort and a critique tool budget (#20).

A friend's effort is one value for the whole run, and critique and judging
are different jobs. Measured across the author's run store (#8): about 70% of
pi's judging output is reasoning -- 1,879 output tokens per claim judged,
against 308 for codex -- and pi's critique input tracks its turn count far
more than the artifact's size. Two controls follow, each declared per
adapter (`[rounds]` in its TOML) and overridable for a run
(`--judging-effort`, `--critique-tool-budget`, or a profile):

* **`judging_effort`** is the effort level a judging round runs at. An
  adapter default applies only to a friend that inherits its effort: a level
  chosen by roster, `--effort` or `--preset` is the operator's and wins. The
  run-level setting applies to every judge whose adapter has that level, and
  `inherit` switches an adapter default off. It changes argv only. The
  friend's ledger identity, `(cli, lens, model, effort)`, stays the one its
  claims were written under, so a judge is still recognised as their author.

* **`critique_tool_budget`** asks a critique-round friend to stop after that
  many tool calls. pi 1.4.0 has no turn or tool-call cap (`--help`,
  docs/settings.md and docs/models-configuration.md name none), so this is
  prompt guidance, not enforcement: a friend can exceed it, and its turn
  count in run.json is what shows whether it did. Judging rounds get no
  budget; opening the file a claim cites is how a verdict earns evidence.
"""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
import re
from typing import TYPE_CHECKING

from .errors import UsageError

if TYPE_CHECKING:
    from .adapters import Adapter, FriendSpec

INHERIT = "inherit"
# VERDICT_CONTRACT.name: the payload kind a judging round dispatches for.
JUDGING_CONTRACT = "verdicts"
_LEVEL_RE = re.compile(r"[a-z][a-z0-9-]{0,31}")
_KEYS = frozenset({"judging_effort", "critique_tool_budget"})


@dataclass(frozen=True)
class RoundControls:
    """An adapter's per-round settings; `forced` marks a run-level effort."""

    judging_effort: str | None = None
    critique_tool_budget: int | None = None
    judging_effort_forced: bool = False


def parse_round_controls(
    data: object, *, source: Path | str, effort: Mapping[str, list[str]]
) -> RoundControls:
    """Validate an adapter's optional `[rounds]` table."""
    if data is None:
        return RoundControls()
    if not isinstance(data, dict) or not set(data) <= _KEYS:
        raise UsageError(f"{source}: rounds must be a table of {sorted(_KEYS)} only")
    level = data.get("judging_effort")
    if level is not None and (not isinstance(level, str) or level not in effort):
        raise UsageError(
            f"{source}: rounds.judging_effort must be one of this adapter's effort "
            f"levels {sorted(effort)}; got {level!r}"
        )
    budget = data.get("critique_tool_budget")
    if budget is not None and (type(budget) is not int or budget < 1):
        raise UsageError(
            f"{source}: rounds.critique_tool_budget must be a positive integer; got {budget!r}"
        )
    return RoundControls(judging_effort=level, critique_tool_budget=budget)


def validate_judging_effort(value: object) -> str:
    """Shape check for a profile or flag value; adapters decide support."""
    if not isinstance(value, str) or _LEVEL_RE.fullmatch(value) is None:
        raise UsageError(f"judging effort must be an effort level or {INHERIT!r}; got {value!r}")
    return value


def validate_tool_budget(value: object) -> int:
    """A budget of 0 switches an adapter's budget off."""
    if type(value) is not int or value < 0:
        raise UsageError(f"critique tool budget must be a non-negative integer; got {value!r}")
    return value


def judging_effort(adapter: "Adapter | None", spec: "FriendSpec") -> str | None:
    """The effort a judging round dispatches this friend at."""
    if adapter is None:
        return spec.effort
    controls = adapter.rounds
    if controls.judging_effort is None:
        return spec.effort
    if controls.judging_effort_forced or spec.effort is None:
        return controls.judging_effort
    return spec.effort


def round_spec(spec: "FriendSpec", adapter: "Adapter", contract_name: str) -> "FriendSpec":
    """The spec argv is built from: the judging effort in a judging round."""
    if contract_name != JUDGING_CONTRACT:
        return spec
    effort = judging_effort(adapter, spec)
    return spec if effort == spec.effort else replace(spec, effort=effort)


def critique_tool_budget(adapter: "Adapter | None") -> int | None:
    return None if adapter is None else adapter.rounds.critique_tool_budget


def apply_run_overrides(
    registry: Mapping[str, "Adapter"],
    *,
    judging_effort: str | None,
    critique_tool_budget: int | None,
) -> tuple[dict[str, "Adapter"], dict[str, str]]:
    """Fold a run's round settings into its adapters; return a note per provider.

    A level an adapter lacks leaves it on its own effort, said in a note
    rather than refused: one run-wide value meets adapters with different
    level names, as `--preset` does. Effort chosen as a model variant
    (opencode) is left alone for the same reason presets leave it alone.
    """
    if judging_effort is not None and judging_effort != INHERIT:
        validate_judging_effort(judging_effort)
        if not any(judging_effort in a.effort for a in registry.values()):
            raise UsageError(f"no adapter has judging effort {judging_effort!r}")
    if critique_tool_budget is not None:
        validate_tool_budget(critique_tool_budget)
    overridden: dict[str, Adapter] = {}
    notes: dict[str, str] = {}
    for name, adapter in registry.items():
        controls = adapter.rounds
        if judging_effort == INHERIT:
            controls = replace(controls, judging_effort=None, judging_effort_forced=False)
        elif judging_effort is not None:
            if judging_effort in adapter.effort and adapter.controls.effort_presets:
                controls = replace(
                    controls, judging_effort=judging_effort, judging_effort_forced=True
                )
            elif adapter.effort:
                why = (
                    "its effort levels depend on its model"
                    if not adapter.controls.effort_presets
                    else f"it has no {judging_effort!r} level"
                )
                notes[name] = (
                    f"--judging-effort {judging_effort} changes nothing for {name}: "
                    f"{why}, so its judges keep their own effort."
                )
        if critique_tool_budget is not None:
            controls = replace(controls, critique_tool_budget=critique_tool_budget or None)
        overridden[name] = replace(adapter, rounds=controls)
    return overridden, notes


def budget_note(budget: int) -> str:
    """The critique prompt's exploration budget, placed with the scope note."""
    return (
        f"Exploration budget: make at most {budget} tool calls (file reads, searches "
        "and listings together) before you answer. Spend them on the evidence your "
        "strongest findings depend on; once they are spent, answer with what you have "
        "rather than reading further.\n"
    )
