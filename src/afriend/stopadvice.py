"""What to do about a run a ceiling or a signal stopped.

Every such stop writes terminal metadata, and `afriend run --resume` accepts
only a run halted for the orchestrator (or one whose response was being
applied), so none of them can be resumed at any setting. The stop message on
stderr, the `run_finished` event, `afriend status` and report.md all give
`retry` as the next action and say what works instead, using the sentence
built here: a new run with a higher value of the flag that stopped the run,
or, after a signal, the same review run again.
"""

from collections.abc import Mapping
from typing import Any

from .reportescape import _sanitize_display as sanitize

# stop reason -> (what stopped it, its run.json invocation key, its flag, unit)
_CEILINGS: dict[str, tuple[str, str, str, str]] = {
    "max-tokens": ("token budget", "max_tokens", "--max-tokens", ""),
    "max-calls": ("call ceiling", "max_calls", "--max-calls", ""),
    "max-wall-clock": ("wall-clock ceiling", "max_wall_clock", "--max-wall-clock", " seconds"),
    "max-loop-iterations": (
        "loop-iteration ceiling",
        "max_loop_iterations",
        "--max-loop-iterations",
        "",
    ),
}
INTERRUPTED = "interrupted"
FINAL_STOPS = frozenset({*_CEILINGS, INTERRUPTED})


def advice(stop_reason: str, limit: object = None) -> str | None:
    """The sentence for a stop `run --resume` refuses, or None for any other.

    `limit` is the value the run stopped at, named when it is known; a
    derived `--max-calls` default is not saved, so that one may be absent.
    """
    if stop_reason == INTERRUPTED:
        return (
            "A run interrupted by a signal cannot be resumed; to review further, "
            "run the review again with `afriend run`"
        )
    entry = _CEILINGS.get(stop_reason)
    if entry is None:
        return None
    what, _key, flag, unit = entry
    than = f" than {limit:,}{unit}" if type(limit) is int else ""
    # Only the token budget may be unset; the other ceilings always apply.
    none = ", or with none" if stop_reason == "max-tokens" else ""
    return (
        f"A run stopped by its {what} cannot be resumed; to review further, "
        f"start a new run with a higher `{flag}`{than}{none}"
    )


def limit(stop_reason: str, run_meta: Mapping[str, Any]) -> object:
    """The ceiling value a run.json records for `stop_reason`."""
    if stop_reason == "max-tokens":
        budget = run_meta.get("token_budget")
        return budget.get("max_tokens") if isinstance(budget, dict) else None
    entry = _CEILINGS.get(stop_reason)
    invocation = run_meta.get("invocation")
    if entry is None or not isinstance(invocation, dict):
        return None
    return invocation.get(entry[1])


def for_run(run_meta: Mapping[str, Any]) -> str | None:
    """The advice for a terminal run.json, or None when its stop needs none."""
    reason = run_meta.get("stop_reason")
    if not isinstance(reason, str):
        return None
    return advice(reason, limit(reason, run_meta))


def status_next(run_meta: Mapping[str, Any], reported: str | None) -> tuple[str | None, str | None]:
    """`afriend status`'s next action and advice sentence.

    Keyed on the saved stop reason, which only a terminal run carries, so a
    run that recorded `resume` for one of these stops before that was
    corrected gets `retry` too. Any other run keeps `reported`.
    """
    step = for_run(run_meta)
    return (reported, None) if step is None else ("retry", step)


def step_lines(summary: Mapping[str, object]) -> list[str]:
    """The status text's line under `next:` for a summary carrying advice."""
    step = summary.get("next_step")
    return [f"  {sanitize(step, single_line=True)}"] if isinstance(step, str) else []
