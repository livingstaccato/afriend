"""The `afriend run` argument parser, grouped for readability.

Split out of cliargs.py to keep both files well below the file-size cap.
"""

import argparse
from collections.abc import Sequence

from .ceilings import (
    DEFAULT_MAX_LOOP_ITERATIONS,
    DEFAULT_MAX_ROUNDS,
    DEFAULT_MAX_WALL_CLOCK_S,
)
from .presets import PRESETS
from .qualification import QUALIFICATION_POLICIES


class _ExplicitModeAction(argparse.Action):
    """Remember that a caller chose ``--mode`` instead of accepting its default."""

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: object,
        option_string: str | None = None,
    ) -> None:
        del parser, option_string
        setattr(namespace, self.dest, values)
        namespace._mode_explicit = True


class _ExplicitProfileSettingAction(argparse.Action):
    """Track a run flag so profile defaults cannot replace an explicit choice."""

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: object,
        option_string: str | None = None,
    ) -> None:
        del parser, option_string
        current = getattr(namespace, self.dest, None)
        if isinstance(current, list):
            setattr(namespace, self.dest, [*current, values])
        else:
            setattr(namespace, self.dest, values)
        explicit = set(getattr(namespace, "_profile_settings_explicit", set()))
        explicit.add(self.dest)
        namespace._profile_settings_explicit = explicit


def _tcp_port(value: str) -> int:
    if not value.isascii() or not value.isdecimal() or not 1 <= int(value) <= 65535:
        raise argparse.ArgumentTypeError("must be an integer from 1 to 65535")
    return int(value)


def _add_common_args(run_p: argparse.ArgumentParser, run_modes: Sequence[str]) -> None:
    common = run_p.add_argument_group("Common")
    common.add_argument(
        "--mode",
        default="report",
        choices=list(run_modes),
        action=_ExplicitModeAction,
    )
    common.add_argument(
        "--profile",
        default=None,
        metavar="NAME",
        help="use a built-in or custom review profile for this run",
    )
    # The default depends on the mode (gate defaults to thorough), so
    # it is resolved after parsing rather than baked in here -- None means
    # "the operator did not say".
    common.add_argument(
        "--preset", default=None, choices=list(PRESETS), action=_ExplicitProfileSettingAction
    )
    common.add_argument(
        "--resume",
        default=None,
        metavar="RUN_ID",
        help="continue a run that halted for the orchestrator (exit 10)",
    )
    common.add_argument("--out", default=None)
    common.add_argument(
        "--repo",
        default=None,
        metavar="PATH",
        help="explicit Git worktree root whose code friends may inspect; does not grant authority",
    )
    common.add_argument("--json", action="store_true", help="print run.json instead of the path")
    # Worktrees and the run directory are removed at run end unless
    # asked otherwise. Keeping them is how you inspect what a friend saw.
    common.add_argument("--keep", action="store_true", help="keep friend worktrees for inspection")
    # Progress is ON by default and goes to stderr. Opting out exists for a
    # caller that captures both streams together and wants only the result.
    common.add_argument(
        "--no-progress",
        action="store_true",
        help="suppress per-friend progress on stderr (stdout is unaffected)",
    )


def _add_roster_args(run_p: argparse.ArgumentParser) -> None:
    roster = run_p.add_argument_group("Roster & models")
    roster.add_argument(
        "--friend",
        action="append",
        default=[],
        help="cli:lens[:model], repeatable; overrides discovery",
    )
    # An explicitly named roster may live anywhere, including inside the
    # repository -- naming it is the operator's act. Only the trusted
    # user-level path is ever picked up automatically.
    roster.add_argument("--roster", default=None, metavar="FILE")
    # Shape discovery without naming individual friends.
    roster.add_argument(
        "--lens",
        action=_ExplicitProfileSettingAction,
        default=[],
        help="restrict discovery to these lenses",
    )
    # Invocation flags outrank everything, including a roster entry's own values.
    roster.add_argument("--model", default=None, help="override every friend's model")
    roster.add_argument("--effort", default=None, help="override every friend's effort")
    roster.add_argument(
        "--judging-effort",
        default=None,
        metavar="LEVEL",
        action=_ExplicitProfileSettingAction,
        help="effort for judging rounds only; 'inherit' drops an adapter default",
    )
    roster.add_argument(
        "--max-friends", type=int, default=None, metavar="N", action=_ExplicitProfileSettingAction
    )
    roster.add_argument(
        "--require-friends",
        type=int,
        default=None,
        metavar="N",
        action=_ExplicitProfileSettingAction,
        help="fail the run (exit 12) if fewer than N friends produce a usable answer",
    )
    self_selection = roster.add_mutually_exclusive_group()
    self_selection.add_argument("--include-self", dest="include_self", action="store_true")
    self_selection.add_argument("--exclude-self", dest="include_self", action="store_false")
    run_p.set_defaults(include_self=None)
    roster.add_argument(
        "--enable-provider",
        action="append",
        default=[],
        metavar="NAME",
        help="enable a provider for this run (repeatable)",
    )
    roster.add_argument(
        "--disable-provider",
        action="append",
        default=[],
        metavar="NAME",
        help="disable a provider for this run (repeatable)",
    )
    roster.add_argument(
        "--host-provider",
        default=None,
        metavar="NAME",
        help="explicitly identify the provider hosting this run",
    )
    roster.add_argument(
        "--fresh-host-worker",
        action="store_true",
        help="treat explicitly named host-provider friends as fresh workers, not advisory host review",
    )


def _add_budget_args(run_p: argparse.ArgumentParser) -> None:
    budgets = run_p.add_argument_group("Budgets & limits")
    budgets.add_argument("--timeout", type=int, default=900, action=_ExplicitProfileSettingAction)
    # Run ceilings. --max-calls defaults to None rather than a number
    # because its default is DERIVED from the roster size (see
    # ceilings.derive_max_calls).
    budgets.add_argument(
        "--max-rounds", type=int, default=DEFAULT_MAX_ROUNDS, action=_ExplicitProfileSettingAction
    )
    budgets.add_argument(
        "--max-calls", type=int, default=None, action=_ExplicitProfileSettingAction
    )
    budgets.add_argument(
        "--max-wall-clock",
        type=int,
        default=DEFAULT_MAX_WALL_CLOCK_S,
        action=_ExplicitProfileSettingAction,
    )
    budgets.add_argument(
        "--max-loop-iterations",
        type=int,
        default=DEFAULT_MAX_LOOP_ITERATIONS,
        action=_ExplicitProfileSettingAction,
    )
    # No default here: unset, a profile's max_tokens applies, then the user
    # configuration's (`providers set-run-max-tokens`), then none.
    budgets.add_argument(
        "--max-tokens",
        type=int,
        metavar="N",
        action=_ExplicitProfileSettingAction,
        help="no new round past N tokens; spend ending past N stops it (running calls finish)",
    )
    budgets.add_argument(
        "--critique-tool-budget",
        type=int,
        default=None,
        metavar="N",
        action=_ExplicitProfileSettingAction,
        help="ask critique-round friends for at most N tool calls; 0 drops an adapter default",
    )


def _add_safety_args(run_p: argparse.ArgumentParser, merge_choices: Sequence[str]) -> None:
    safety = run_p.add_argument_group("Safety & advanced")
    safety.add_argument(
        "--qualification-policy",
        choices=list(QUALIFICATION_POLICIES),
        default=None,
        action=_ExplicitProfileSettingAction,
        help="evidence rule for judging modes; defaults to cross-provider",
    )
    # `exact` always reaches a terminal state unaided; `orchestrator`
    # halts with exit 10 for judgment the runner cannot make.
    safety.add_argument("--merge", default="exact", choices=list(merge_choices))
    safety.add_argument(
        "--attributed",
        action="store_true",
        help="show judges who wrote each claim (judging is blind by default)",
    )
    safety.add_argument(
        "--failure-summary",
        choices=["terminal", "report-only"],
        default="terminal",
        help="where to show a zero-response review summary (default: terminal)",
    )
    # Every executable friend gets an allowlisted environment.
    safety.add_argument(
        "--pass-env",
        action="append",
        default=[],
        metavar="VAR",
        help="also pass VAR to every executable friend process (repeatable)",
    )
    safety.add_argument(
        "--allow-port",
        action="append",
        default=[],
        type=_tcp_port,
        metavar="PORT",
        help="also let friends under an OS sandbox connect to TCP PORT on any "
        "host, for this run only (repeatable)",
    )
    safety.add_argument(
        "--allow-external-tools",
        action="append",
        default=[],
        metavar="PROVIDER",
        help="allow provider-managed tools for PROVIDER (repeatable; '*' allows all)",
    )
    # A friend with no read-only mode of its own is refused when the
    # OS offers no way to confine it; this accepts that risk explicitly and
    # stamps every affected friend in the report.
    safety.add_argument(
        "--allow-unsandboxed-friend",
        action="store_true",
        help="fallback-only when no OS confinement mechanism is available: permit a provider "
        "without a read-only mode to run without confinement; it never disables an available "
        "bwrap or sandbox-exec. On fallback, it retains same-user filesystem read access",
    )
    # The escape hatch -- and the only way arbitrary flags ever reach a
    # friend. Command line ONLY -- never from any file -- and only together
    # with the acknowledgement below.
    safety.add_argument(
        "--unsafe-extra-args",
        default=None,
        metavar="'...'",
        help="extra flags for every friend, e.g. --unsafe-extra-args='--foo'; "
        "requires --i-accept-unsandboxed",
    )
    safety.add_argument("--i-accept-unsandboxed", action="store_true")


def configure_run_parser(
    run_p: argparse.ArgumentParser,
    *,
    run_modes: Sequence[str],
    merge_choices: Sequence[str],
) -> None:
    # Optional: `--resume` names a run directory that already knows its
    # artifact, so requiring one again would invite passing a different
    # file than the run actually reviewed.
    run_p.add_argument("artifact", nargs="?", default=None)
    run_p.set_defaults(_mode_explicit=False, _profile_settings_explicit=set())
    _add_common_args(run_p, run_modes)
    _add_roster_args(run_p)
    _add_budget_args(run_p)
    _add_safety_args(run_p, merge_choices)
