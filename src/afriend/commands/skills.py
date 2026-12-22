"""`afriend skills` and `afriend skills update`.

The work is in `skillsync`; this module only prints it. Bare `afriend
skills` is read-only: it asks each host what it has and changes nothing.
"""

import argparse
import json
import os
from pathlib import Path
from typing import Any

from .. import __version__, skillsync

_WIDTH = 10


def _join(versions: list[str] | None) -> str:
    return ", ".join(dict.fromkeys(versions or [])) or "-"


def _status_lines(rows: list[dict[str, Any]], current: str) -> list[str]:
    lines = [f"{'host':<{_WIDTH}} {'installed':<10} {'version':<10} {'matches':<8} source"]
    stale = False
    for row in rows:
        if row["installed"] is None:
            lines.append(
                f"{row['host']:<{_WIDTH}} {'?':<10} {'-':<10} {'-':<8} "
                f"could not check: {row['problem']}"
            )
            continue
        if not row["installed"]:
            lines.append(
                f"{row['host']:<{_WIDTH}} {'no':<10} {'-':<10} {'-':<8} {row['note'] or '-'}"
            )
            continue
        for install in row["installs"]:
            stale = stale or not install["matches"]
            where = f"{install['kind']} {install['source'] or '-'}"
            lines.append(
                f"{row['host']:<{_WIDTH}} {'yes':<10} {install['version'] or 'unknown':<10} "
                f"{'yes' if install['matches'] else 'no':<8} {where}"
            )
    lines.append("")
    lines.append(f"afriend {__version__}; the CLI's copy of its skills goes to {current}")
    if stale:
        lines.append(
            "run `afriend skills update` to bring installed hosts to this version "
            "(--dry-run shows each change first)"
        )
    return lines


def _step_lines(steps: list[dict[str, Any]]) -> list[str]:
    labels = {
        ("planned", "command"): "would run",
        ("planned", "file"): "would change",
        ("done", "command"): "ran",
        ("done", "file"): "changed",
        ("undone", "command"): "rolled back, ran",
        ("undone", "file"): "rolled back, changed",
    }
    lines = []
    for step in steps:
        label = labels.get((step["status"], step["kind"]), step["status"])
        line = f"    {label}: {step['text']}"
        if step["status"] in ("failed", "undo failed") and step["detail"]:
            line += f" ({step['detail']})"
        lines.append(line)
    return lines


def _host_line(entry: dict[str, Any]) -> str:
    name, outcome = f"{entry['host']:<{_WIDTH}}", entry["outcome"]
    if outcome == "updated":
        line = f"{name} updated {_join(entry['before'])} -> {_join(entry['after'])}"
        return f"{line}; {entry['restart']}" if entry["restart"] else line
    if outcome == "up to date":
        return f"{name} up to date ({_join(entry['after'] or entry['before'])})"
    if outcome == "would update":
        return f"{name} would update (now {_join(entry['before'])})"
    if outcome == "not installed":
        return f"{name} not installed ({entry['message']}); left alone"
    line = f"{name} {outcome}: {entry['message']}"
    if outcome == "failed" and entry["steps"] and entry["after"] is not None:
        line += f" (now {_join(entry['after'])})" if entry["after"] else " (now not installed)"
    return line


def _update_lines(result: dict[str, Any]) -> list[str]:
    payload = result["payload"]
    lines = []
    if result["dry_run"]:
        lines.append("dry run: nothing was changed")
    version_dir = Path(payload["version_dir"]).name
    lines.append(
        f"afriend {result['cli_version']}: skill payload {payload['current']} "
        f"-> versions/{version_dir} ({payload['state']})"
    )
    for entry in result["hosts"]:
        lines.append(_host_line(entry))
        lines += _step_lines(entry["steps"])
        lines += [f"    note: {note}" for note in entry["notes"]]
    return lines


def cmd_skills(args: argparse.Namespace) -> int:
    if getattr(args, "skills_command", None) == "update":
        result = skillsync.update(os.environ, dry_run=args.dry_run, migrate=args.migrate)
        if args.json:
            print(json.dumps(result, indent=2, sort_keys=True))
        else:
            print("\n".join(_update_lines(result)))
        return 0 if result["ok"] else 1
    payload, statuses = skillsync.survey(os.environ)
    rows = skillsync.status_rows(statuses)
    if args.json:
        document = {"cli_version": __version__, "current": str(payload.current), "hosts": rows}
        print(json.dumps(document, indent=2, sort_keys=True))
    else:
        print("\n".join(_status_lines(rows, str(payload.current))))
    return 0
