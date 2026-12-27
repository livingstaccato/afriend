"""One-line descriptions of the `afriend` subcommands.

`afriend -h` and the home screen bare `afriend` prints both read these, so
the two cannot drift apart.
"""

import argparse
from typing import Any


def _command(sub: Any, name: str) -> argparse.ArgumentParser:
    """Always register a top-level command with its shared help text."""
    parser: argparse.ArgumentParser = sub.add_parser(name, help=COMMAND_HELP[name])
    return parser


COMMAND_HELP: dict[str, str] = {
    "run": "review a file (modes: report, crossexam, gate, loop)",
    "chat": "message open local sessions, hand off work and ask for peer reviews",
    "status": "show a run's progress and findings",
    "export": "code-review-friendly JSON for a PR/MR",
    "resolve": "answer a gate run's claims",
    "doctor": "full readiness detail",
    "providers": "enable, disable, models, ports, external-tool grants",
    "profiles": "named review settings",
    "init": "write a roster; --guided previews setup (writes nothing)",
    "runs": "list or prune past runs",
    "plan": "write an implementation proposal from a finished run",
    "context": "review-context preferences and composed review evidence",
    "skills": "afriend's skills in each host harness; `update` refreshes them",
}

# The home screen's command list: (usage, description), in the order shown.
HOME_COMMANDS: tuple[tuple[str, str], ...] = (
    ("run FILE", COMMAND_HELP["run"]),
    ("status [RUN]", COMMAND_HELP["status"]),
    ("export RUN", COMMAND_HELP["export"]),
    ("resolve RUN", COMMAND_HELP["resolve"]),
    ("chat", COMMAND_HELP["chat"]),
    ("doctor", COMMAND_HELP["doctor"]),
    ("providers", COMMAND_HELP["providers"]),
    ("profiles", COMMAND_HELP["profiles"]),
    ("init --guided", "setup walkthrough (writes nothing)"),
)
