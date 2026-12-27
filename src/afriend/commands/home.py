"""Bare `afriend`: a home screen naming the friends on this machine, what a
plain run would do with them, and the commands to reach for next.

It reads `doctor.survey`, the same readiness probe `afriend doctor` prints, so
the two cannot disagree; it calls no model. `afriend --json` prints the same
information as JSON.
"""

import argparse
import json
import os
from pathlib import Path
import sys
import textwrap
from typing import Any, TextIO
from urllib.parse import urlsplit

from .. import __version__, skillsync, termstyle
from ..commandhelp import HOME_COMMANDS
from ..errors import AfError
from ..readiness import detect_host
from . import doctor

WIDTH = 100
TAGLINE = "send a spec, plan or diff to other agent CLIs for independent review"

# Readiness state -> the short label shown, in display order (ready first).
_LABELS: dict[str, str] = {
    "ready": "ready",
    "reachable-unconfigured": "needs model",
    "policy-blocked": "blocked",
    "host-excluded": "host",
    "disabled": "off",
    "unavailable": "missing",
}
_ORDER = {state: index for index, state in enumerate(_LABELS)}
# ANSI SGR codes, applied to labels only and only on a colour-capable TTY.
_COLOURS = {"ready": "32", "missing": "31", "blocked": "31", "off": "2", "host": "2"}
_LABEL_WIDTH = 10
_NAME_WIDTH = 10


def _tilde(path: str | None) -> str | None:
    """`path` with the home directory written as `~`, when it is under it."""
    if not path:
        return path
    try:
        relative = Path(path).relative_to(Path.home())
    except ValueError:
        return path
    return "~" if str(relative) == "." else f"~{os.sep}{relative}"


def _schema(row: dict[str, Any]) -> str:
    value = str(row.get("output_schema") or "")
    return "prompt" if value == "prompt-only" else value


def _hint(row: dict[str, Any]) -> str | None:
    """What to know about a friend that is not ready, and how to change it."""
    state, name, reason = row["state"], row["name"], row["reason"]
    if state == "host-excluded":
        # The flag alone is refused: it marks a friend named with --friend.
        return (
            "left out (you're running inside it) — add a fresh worker: "
            f"--friend {name}:LENS --fresh-host-worker"
        )
    if state == "disabled":
        if reason == "disabled by provider policy":
            return f"disabled — enable: afriend providers enable {name}"
        return str(reason)
    if state == "unavailable":
        where = str(row.get("where") or "")
        if where.startswith(("http://", "https://")):
            parts = urlsplit(where)
            return f"{parts.scheme}://{parts.netloc} not reachable"
        return str(reason)
    if state == "reachable-unconfigured":
        return f"reachable, no model set — choose one: afriend providers models {name}"
    if state == "policy-blocked":
        return str(reason)
    return None


def providers(found: dict[str, Any]) -> list[dict[str, Any]]:
    """One entry per provider, ready first, then by name."""
    entries = [
        {
            "name": row["name"],
            "state": row["state"],
            "label": _LABELS.get(row["state"], row["state"]),
            "schema": _schema(row),
            "readonly": bool(row["readonly"]),
            "model": row.get("model"),
            "where": _tilde(row.get("where")) or None,
            "hint": _hint(row),
        }
        for row in found["friends"]
    ]
    return sorted(entries, key=lambda entry: (_ORDER.get(entry["state"], 99), entry["name"]))


def planned_run(found: dict[str, Any]) -> dict[str, Any]:
    """What a plain `afriend run FILE` would do here: doctor's run check."""
    check = found["run_check"]
    network = found["network"]
    return {
        "ok": bool(check["ok"]),
        "exit_code": int(check["exit_code"]),
        "friends": list(check["friends"]),
        "mode": check["mode"],
        "profile": check["profile"],
        "roster_source": _tilde(check["roster_source"]),
        "refusal": check["refusal"],
        "downgrades": list(check["downgrades"]),
        "egress": network["egress"],
        "ports": list(network["base_ports"]) + list(network["default_ports"]),
        "token_budget": check.get("token_budget"),
    }


def overview(found: dict[str, Any]) -> dict[str, Any]:
    """The home screen as data; `afriend --json` prints exactly this."""
    plan = planned_run(found)
    return {
        "version": __version__,
        "host": found["host"],
        "providers": providers(found),
        "ready": sum(1 for row in found["friends"] if row["state"] == "ready"),
        "host_only_fallback": found.get("host_only_fallback"),
        "problem": None,
        "planned_run": plan,
        "commands": [{"usage": usage, "description": text} for usage, text in HOME_COMMANDS],
        "next": "afriend run docs/plan.md" if plan["ok"] else "afriend init --guided",
        "skills_behind": None,
    }


def _wrap(text: str, indent: str, first: str | None = None) -> list[str]:
    return textwrap.wrap(
        text,
        width=WIDTH,
        initial_indent=indent if first is None else first,
        subsequent_indent=indent,
        break_on_hyphens=False,
        break_long_words=False,
    ) or [first or indent]


def _detail(entry: dict[str, Any]) -> str:
    if entry["state"] != "ready":
        return str(entry["hint"] or "")
    cells = [f"{'schema ' + entry['schema']:<17}"]
    if entry["readonly"]:
        cells.append(f"{'read-only':<11}")
    if entry["model"]:
        cells.append(f"model {entry['model']}")
    return " ".join(cells).rstrip()


def _provider_lines(entry: dict[str, Any], colour: bool) -> list[str]:
    label = f"{entry['label']:<{_LABEL_WIDTH}}"
    name = f"{entry['name']:<{_NAME_WIDTH}}"
    prefix = f"  {label} {name} "
    lines = _wrap(_detail(entry), " " * len(prefix), prefix)
    if colour:
        status_color = {
            "ready": termstyle.MINT,
            "needs model": termstyle.AMBER,
            "host": termstyle.AMBER,
            "blocked": termstyle.PINK,
            "missing": termstyle.PINK,
            "off": termstyle.MUTED,
        }.get(entry["label"])
        colored_label = (
            termstyle.paint(label, status_color, enabled=True, bold=entry["label"] == "ready")
            if status_color
            else label
        )
        colored_name = (
            termstyle.bold(name, enabled=True)
            if entry["label"] == "ready"
            else termstyle.dim(name, enabled=True)
        )
        detail = lines[0][2 + len(label) + 1 + len(name) :]
        if entry["label"] != "ready":
            detail = termstyle.dim(detail, enabled=True)
        lines[0] = f"  {colored_label} {colored_name}{detail}"
        for idx in range(1, len(lines)):
            lines[idx] = termstyle.dim(lines[idx], enabled=True)
    return [line.rstrip() for line in lines]


def _run_lines(plan: dict[str, Any]) -> list[str]:
    if not plan["ok"]:
        lines = [f"A plain `afriend run FILE` here would refuse (exit {plan['exit_code']}):"]
        lines += _wrap(str(plan["refusal"]), "  ")
        lines += _wrap(
            "fix: see `afriend doctor` for each provider's state, "
            "or `afriend init --guided` to set one up",
            "  ",
        )
        return lines
    lines = ["A plain `afriend run FILE` here would use:"]
    lines += _wrap(", ".join(plan["friends"]), "  ")
    ports = ",".join(str(port) for port in plan["ports"])
    meta = (
        f"mode {plan['mode']} · profile {plan['profile']} · "
        f"roster {plan['roster_source'] or 'discovery'} · egress {plan['egress']}, ports {ports}"
    )
    lines += _wrap(meta, "  ")
    if plan.get("token_budget"):
        lines += _wrap(f"token budget: {plan['token_budget']['summary']}", "  ")
    for note in plan["downgrades"]:
        lines += _wrap(f"note: {note}", "    ", "  ")
    return lines


def render(view: dict[str, Any], colour: bool = False) -> str:
    """The home screen text for `overview(...)`."""
    host = view["host"]
    where = f"host: {host}, detected" if host else "no host detected"
    ver = view["version"]
    title = (
        f"{termstyle.paint(f'afriend {ver}', termstyle.BLUE, enabled=True, bold=True)}"
        f" — {termstyle.dim(TAGLINE, enabled=True)}"
        if colour
        else f"afriend {ver} — {TAGLINE}"
    )
    friends_hdr = (
        f"{termstyle.heading('Friends on this machine', enabled=True)}"
        f"  {termstyle.dim(f'({where})', enabled=True)}"
        if colour
        else f"Friends on this machine  ({where})"
    )
    lines = [title, "", friends_hdr]
    if view["problem"]:
        lines += _wrap("Cannot check them:", "  ")
        lines += _wrap(str(view["problem"]), "    ")
    for entry in view["providers"]:
        lines += _provider_lines(entry, colour)
    fallback = view["host_only_fallback"]
    if not view["ready"] and fallback and view["planned_run"]["ok"]:
        lines += _wrap(
            f"Only {fallback}, the host, is usable: a plain run uses a fresh {fallback} worker "
            "(a recorded downgrade, correlated with the host's own view). Set up another "
            "provider for an independent review: `afriend init --guided`.",
            "  ",
        )
    elif not view["ready"] and not view["problem"]:
        lines += _wrap(
            "No friend is ready here. `afriend init --guided` shows how to set one up.", "  "
        )
    if view["problem"]:
        code = view["planned_run"]["exit_code"]
        run = [f"A plain `afriend run FILE` here would refuse (exit {code}) for the same reason."]
    else:
        run = _run_lines(view["planned_run"])
        if colour and run:
            run = [termstyle.heading(run[0], enabled=True)] + [
                termstyle.paint(row, termstyle.BLUE, enabled=True)
                if i == 1 and view["planned_run"]["ok"]
                else termstyle.dim(row, enabled=True)
                for i, row in enumerate(run[1:], start=1)
            ]
    lines += ["", *run]
    skills_line = skillsync.behind_line(view.get("skills_behind") or [])
    if skills_line:
        lines += ["", *_wrap(skills_line, "  ", "")]
    lines += ["", termstyle.heading("Commands", enabled=colour)]
    if colour:
        lines += [
            f"  {termstyle.paint(f'{usage:<15}', termstyle.BLUE, enabled=True, bold=True)} {text}"
            for usage, text in HOME_COMMANDS
        ]
        lines += [
            termstyle.dim(
                "  More: afriend -h lists every command, including runs, plan, context and skills.",
                enabled=True,
            )
        ]
        lines += [
            "",
            f"{termstyle.paint('Next:', termstyle.MINT, enabled=True, bold=True)} "
            f"{termstyle.bold(str(view['next']), enabled=True)}",
        ]
    else:
        lines += [f"  {usage:<15} {text}" for usage, text in HOME_COMMANDS]
        lines += [
            "  More: afriend -h lists every command, including runs, plan, context and skills."
        ]
        lines += ["", f"Next: {view['next']}"]
    return "\n".join(lines) + "\n"


def _wants_colour(stream: TextIO) -> bool:
    isatty = getattr(stream, "isatty", None)
    return bool(isatty and isatty()) and not os.environ.get("NO_COLOR")


def unsurveyed(problem: AfError) -> dict[str, Any]:
    """The home screen when the probe itself cannot run, such as a malformed
    provider configuration: the problem, and the commands, still exit 0."""
    return {
        "version": __version__,
        "host": detect_host(os.environ),
        "providers": [],
        "ready": 0,
        "host_only_fallback": None,
        "problem": str(problem),
        "planned_run": {
            "ok": False,
            "exit_code": problem.exit_code,
            "friends": [],
            "mode": None,
            "profile": None,
            "roster_source": None,
            "refusal": str(problem),
            "downgrades": [],
            "egress": None,
            "ports": [],
            "token_budget": None,
        },
        "commands": [{"usage": usage, "description": text} for usage, text in HOME_COMMANDS],
        "next": "fix the problem above, then afriend doctor",
        "skills_behind": None,
    }


def cmd_home(args: argparse.Namespace) -> int:
    """Bare `afriend`: always exit 0, ready friends or not."""
    try:
        view = overview(doctor.survey(argparse.Namespace(profile=None, mode=None)))
    except AfError as exc:
        view = unsurveyed(exc)
    view["skills_behind"] = skillsync.check_behind(os.environ)
    if getattr(args, "home_json", False):
        print(json.dumps(view, indent=2, sort_keys=True))
    else:
        sys.stdout.write(render(view, colour=_wants_colour(sys.stdout)))
    return 0
