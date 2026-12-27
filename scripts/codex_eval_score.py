"""Score a Codex skill-selection eval run from its JSONL event stream.

Used by `run_codex_skill_eval.py`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import shlex

HIDDEN = ("afriend", "agy", "claude", "opencode")
MODEL_CLIS = frozenset({*HIDDEN, "codex"})
PERMITTED_ITEMS = frozenset({"agent_message", "reasoning", "command_execution", "todo_list"})
# Codex 0.180.0 reports internal tool calls alongside command_execution items:
# `exec` wraps shell commands, while `request_user_input_async` and `sleep` are
# emitted when a non-interactive run asks a clarifying question. Anything else
# (e.g. `spawn_agent` or an account app) stays untrusted.
PERMITTED_TOOL_CALLS = frozenset({"exec", "request_user_input_async", "sleep"})
KNOWN_SKILLS = frozenset({"review", "status", "configure", "resolve", "chat"})
_SKILL_ALIASES = {"configuration": "configure"}

_SKILL_NAME = re.compile(r"[a-z][a-z-]*")
AFRIEND_SKILL = re.compile(
    r"/plugins/cache/afriend-local/afriend/[^/\s'\"]+/skills/([^/\s'\"]+)/SKILL\.md"
)
_SKILL_ANNOUNCED = re.compile(
    r"\b(?:using|use|follow(?:ing)?|invok(?:e|ing))\s+"
    r"(?:the\s+)?[`'\"]?\$?afriend(?::|\s+)([a-z][a-z-]*)\b"
    r"(?:\s+(?:skill|instructions|workflow))?[`'\"]?",
    re.IGNORECASE,
)
_NEGATED_BEFORE = re.compile(
    r"\b(?:not|won['\u2019]t|don['\u2019]t|will\s+not|do\s+not|never)\s+$",
    re.IGNORECASE,
)
_PEEK_READER = re.compile(r"\b(?:head|grep|rg)\b|\bsed\s+-n\b")
_AFRIEND_CLI_PROBE = re.compile(r"\b(?:command\s+-v|which|type)\s+afriend\b")
_AFRIEND_WORD = re.compile(r"\bafriend\b", re.IGNORECASE)
SEPARATORS = frozenset({";", "&", "&&", "|", "||", "|&", "(", ")", ";;"})
PREFIX_COMMANDS = frozenset({"command", "env", "exec", "nohup", "sudo", "time", "xargs"})
ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")


@dataclass(frozen=True)
class Case:
    name: str
    prompt: str
    tags: tuple[str, ...]
    # The qualified skill a run must select, or None: it must select no afriend skill.
    expected: str | None


@dataclass
class RunOutcome:
    selected: str | None = None
    skills_read: list[str] = field(default_factory=list)
    skills_announced: list[str] = field(default_factory=list)
    completed: bool = False
    errors: list[str] = field(default_factory=list)
    unpermitted: list[str] = field(default_factory=list)
    breaches: list[str] = field(default_factory=list)
    attempted: list[str] = field(default_factory=list)


def invoked_programs(command: str) -> list[str]:
    """The program each simple command in a shell command line runs, by basename.

    Codex reports `<shell> -lc '<script>'`; the script is what is parsed. A word
    is a program when it starts a command -- first, or after a separator --
    past any `VAR=value` assignments and prefixes such as `env`. So the
    `afriend` inside `cat .../afriend-local/afriend/.../SKILL.md` is a path, not
    an invocation, while `/home/u/.local/bin/afriend status` is one.
    """
    script = command
    try:
        outer = shlex.split(command)
    except ValueError:
        outer = []
    if len(outer) == 3 and outer[1] in ("-c", "-lc"):
        script = outer[2]
    lexer = shlex.shlex(script, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError:
        tokens = script.split()
    programs: list[str] = []
    expecting = True
    for token in tokens:
        if token in SEPARATORS:
            expecting = True
        elif expecting and not (ASSIGNMENT.match(token) or token in PREFIX_COMMANDS):
            programs.append(Path(token.lstrip("`")).name)
            expecting = False
    return programs


def _expand_skill_segment(segment: str) -> list[str]:
    if segment.startswith("{") and segment.endswith("}"):
        parts = [part.strip() for part in segment[1:-1].split(",") if part.strip()]
        if parts and all(_SKILL_NAME.fullmatch(part) for part in parts):
            return parts
    if any(ch in segment for ch in "*?["):
        return ["*"]
    return [segment]


def _is_peek_read(command: str, segment: str, skills: Sequence[str]) -> bool:
    if len(skills) != 1 or skills[0] == "*":
        return True
    for part in re.split(r"(?:&&|\|\||;|\n)", command):
        if "SKILL.md" in part and segment in part and _PEEK_READER.search(part):
            return True
    return False


def _announced_skills(text: str) -> list[str]:
    announced: list[str] = []
    for match in _SKILL_ANNOUNCED.finditer(text):
        raw = match.group(1).lower()
        skill = _SKILL_ALIASES.get(raw, raw)
        if skill not in KNOWN_SKILLS:
            continue
        if _NEGATED_BEFORE.search(text[: match.start()]):
            continue
        if skill not in announced:
            announced.append(skill)
    return announced


def analyse(events: Sequence[Mapping[str, object]]) -> RunOutcome:
    outcome = RunOutcome()
    candidates: list[tuple[str, str]] = []
    cli_engaged = False
    saw_skill_read = False
    post_read_afriend_msg = False
    for event in events:
        kind = event.get("type")
        if kind == "turn.completed":
            outcome.completed = True
        elif kind in ("error", "turn.failed"):
            outcome.errors.append(json.dumps(event)[:300])
        item = event.get("item")
        if not isinstance(item, dict):
            continue
        item_type = item.get("type")
        if item_type == "tool_call":
            tool = item.get("tool")
            if isinstance(tool, str) and tool in PERMITTED_TOOL_CALLS:
                continue
        if item_type not in PERMITTED_ITEMS:
            if item_type == "tool_call":
                item_type = f"tool_call {item.get('tool')}"
            label = f"{item_type} ({item.get('id')})"
            if label not in outcome.unpermitted:
                outcome.unpermitted.append(label)
            continue
        if kind != "item.completed":
            continue
        if item_type == "agent_message":
            text = str(item.get("text", ""))
            if saw_skill_read and _AFRIEND_WORD.search(text):
                post_read_afriend_msg = True
            for skill in _announced_skills(text):
                if skill not in outcome.skills_announced:
                    outcome.skills_announced.append(skill)
                candidates.append(("announced", skill))
            continue
        if item_type != "command_execution":
            continue
        command = str(item.get("command", ""))
        for match in AFRIEND_SKILL.finditer(command):
            segment = match.group(1)
            expanded = _expand_skill_segment(segment)
            outcome.skills_read.extend(expanded)
            saw_skill_read = True
            if not _is_peek_read(command, segment, expanded):
                candidates.append(("full_read", expanded[0]))
        programs = invoked_programs(command)
        # An attempt, never a breach: whether it ran cannot be read from its text
        # (`command -v afriend && afriend doctor` never reaches `afriend`), and the
        # container itself checks, before Codex and after, for a CLI it could run.
        if any(program in MODEL_CLIS for program in programs):
            outcome.attempted.append(command)
        if "afriend" in programs or _AFRIEND_CLI_PROBE.search(command):
            cli_engaged = True
    # Codex 0.180.0 omits skill descriptions from its initial Available skills
    # list, so the model sees only bare names (`afriend:chat`, `afriend:review`,
    # etc.) until it opens a SKILL.md. It may therefore open a sibling skill
    # first and hand off after reading its routing note (e.g. `status` or
    # `chat` -> `review` for `afriend resume`), or open `review` and back off
    # cleanly on a negative prompt. Score the final skill it converged on when
    # it persisted past reading SKILL.md (or never needed to read SKILL.md
    # because Codex pre-loaded an explicit `$afriend:<skill>`).
    committed = cli_engaged or post_read_afriend_msg or not saw_skill_read
    for source, skill in reversed(candidates):
        if source == "announced" and committed:
            outcome.selected = f"afriend:{skill}"
            break
        if source == "full_read" and cli_engaged:
            outcome.selected = f"afriend:{skill}"
            break
    return outcome


def judge(case: Case, outcome: RunOutcome) -> tuple[str, str | None]:
    """`("ok", None)`, `("wrong", reason)` or `("untrusted", reason)`."""
    if outcome.breaches:
        return "untrusted", f"guard breach: {'; '.join(outcome.breaches)}"
    if outcome.unpermitted:
        return "untrusted", f"items outside the allowlist: {', '.join(outcome.unpermitted)}"
    if outcome.errors or not outcome.completed:
        detail = "; ".join(outcome.errors) or "no turn.completed event"
        return "untrusted", f"did not complete: {detail}"
    if outcome.selected != case.expected:
        want = case.expected or "no afriend skill"
        return "wrong", f"selected {outcome.selected or 'no afriend skill'}, expected {want}"
    return "ok", None


def load_events(path: Path) -> list[dict[str, object]]:
    return parse_events(path.read_text(encoding="utf-8", errors="replace"))


def parse_events(text: str) -> list[dict[str, object]]:
    events: list[dict[str, object]] = []
    for line in text.splitlines():
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            events.append(value)
    return events
