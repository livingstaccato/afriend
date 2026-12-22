"""Refusing a friend whose prompt cannot be exec'd, before the run exists.

Issue #12. kimi passes its whole prompt as one argv element, and past the
platform's hard limit (Linux's 131072-byte MAX_ARG_STRLEN) the launch fails
with E2BIG before kimi starts -- in every round, since judging prompts carry
the same artifact plus claims and verdicts. Measuring it here, from the same
prompt the critique round will build, refuses that friend the way an
unavailable provider is refused: named, with the reason, before a run
directory or any other friend's model call exists.
"""

from ..adapters import Adapter, FriendSpec
from ..dispatch import argv_size_refusal
from ..errors import NoFriendsError
from ..prompt import _build_friend_prompt
from ..roundcontrols import critique_tool_budget


def refuse_oversized_argv_prompts(
    specs: list[FriendSpec],
    registry: dict[str, Adapter],
    artifact_text: str,
    downgrades: list[str],
    require_friends: int | None,
    run_tool_budget: int | None = None,
) -> list[FriendSpec]:
    """Drop every friend whose critique prompt is past the hard argv limit.

    Raises when nobody is left, or when the refusal takes the roster below
    `--require-friends`: that run could only fail at the end, after paying
    for the friends that remained.

    `run_tool_budget` is this run's `--critique-tool-budget`, which the
    critique round folds into the adapter after this runs (roundcontrols); 0
    switches the budget off, as it does there.
    """
    kept: list[FriendSpec] = []
    refused: list[str] = []
    for spec in specs:
        adapter = registry.get(spec.cli)
        if spec.cli == "fake" or adapter is None or adapter.prompt_mode == "stdin":
            kept.append(spec)
            continue
        budget = (
            critique_tool_budget(adapter) if run_tool_budget is None else run_tool_budget or None
        )
        prompt_text, _advisory, _note = _build_friend_prompt(spec, artifact_text, budget)
        reason = argv_size_refusal(spec.name, adapter, prompt_text)
        if reason is None:
            kept.append(spec)
        else:
            refused.append(reason)
    if not refused:
        return kept
    detail = "; ".join(refused)
    if not kept:
        raise NoFriendsError(f"every friend was refused at preflight: {detail}")
    if require_friends is not None and len(specs) >= require_friends > len(kept):
        raise NoFriendsError(
            f"--require-friends {require_friends} cannot be met: only {len(kept)} "
            f"friend(s) remain after the preflight refused {len(refused)}: {detail}"
        )
    downgrades.extend(refused)
    return kept
