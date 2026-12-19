#!/usr/bin/env python3
"""Run the skill-selection suite through `claude plugin eval`, from outside the plugin.

`claude plugin eval` reads its cases from a directory below the plugin it
loads. The cases live in evals/skill-selection/cases/ so that nothing
eval-related ships with plugins/afriend, which a marketplace install copies
whole. This stages a copy of the plugin with the cases as its `evals/`, runs
the harness against that copy, and writes the result where
scripts/check_eval_skill_selection.py reads it:

    scripts/run_claude_skill_eval.py --runs 2 --ablation none --keep-temp --no-publish
    scripts/check_eval_skill_selection.py evals/skill-selection/results/claude

Every argument this script does not define is passed to `claude plugin eval`
unchanged (`--tag`, `--case`, `--ablation`, `--keep-temp`, ...). `--dry-run`
stages the copy and prints the command without running it.

The stage is a fixed path under the gitignored results directory, so the
harness's first-run trust prompt is answered once rather than on every run.
It is rebuilt from the checkout each time, so an edited skill is measured
without reinstalling anything.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
import shlex
import shutil
import subprocess
import sys

REPO = Path(__file__).resolve().parents[1]
PLUGIN = REPO / "plugins" / "afriend"
SUITE = REPO / "evals" / "skill-selection"
CASES = SUITE / "cases"
RESULTS = SUITE / "results"
STAGE = RESULTS / "claude-stage" / "afriend"
OUTPUT = RESULTS / "claude"
DEFAULT_RUNS = 2


def stage(plugin: Path = PLUGIN, cases: Path = CASES, target: Path = STAGE) -> Path:
    """A fresh copy of the plugin whose `evals/` holds the suite's cases."""
    if target.exists():
        shutil.rmtree(target)
    # An `evals/` left in the plugin by an older checkout (its gitignored
    # results) would otherwise be merged with the suite's cases.
    shutil.copytree(plugin, target, ignore=shutil.ignore_patterns("__pycache__", "evals"))
    shutil.copytree(cases, target / "evals", ignore=shutil.ignore_patterns("results"))
    return target


def eval_argv(runs: int, extra: Sequence[str], plugin: Path, output: Path) -> list[str]:
    return [
        "claude",
        "plugin",
        "eval",
        str(plugin),
        "--runs",
        str(runs),
        "--output-dir",
        str(output),
        *extra,
    ]


def main(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(
        description="Run the skill-selection suite through claude plugin eval.",
        epilog="Other arguments are passed to claude plugin eval.",
    )
    parser.add_argument("--runs", type=int, default=DEFAULT_RUNS)
    parser.add_argument("--dry-run", action="store_true", help="stage and print; run nothing")
    args, extra = parser.parse_known_args(argv)
    if {word.split("=", 1)[0] for word in extra} & {"--output-dir", "--eval-dir"}:
        parser.error("--output-dir and --eval-dir are set by this script")
    plugin = stage()
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H-%M-%SZ")
    command = eval_argv(args.runs, extra, plugin, OUTPUT / stamp)
    print(shlex.join(command), file=sys.stderr)
    if args.dry_run:
        return 0
    try:
        return subprocess.run(command, check=False).returncode
    except FileNotFoundError:
        print("error: claude is not on PATH.", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
