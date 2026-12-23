"""Argument parsing: the `afriend` parser itself, and turning repeated
--friend cli:lens flags into FriendSpecs.

Split out of cli.py.
"""

import argparse
from collections.abc import Iterable
from typing import Any

from . import __version__
from .adapters import Adapter, FriendSpec
from .ceilings import (
    DEFAULT_MAX_LOOP_ITERATIONS,
    DEFAULT_MAX_ROUNDS,
    DEFAULT_MAX_WALL_CLOCK_S,
)
from .chatargs import configure_chat
from .commandhelp import _command
from .errors import UsageError
from .ids import validate_friend_name
from .presets import PRESETS
from .qualification import QUALIFICATION_POLICIES
from .resolutions import DISPOSITIONS, resolve_form_error
from .trust import MODEL_RE, validate_lens

RUN_MODES = ("report", "crossexam", "gate", "loop")
MERGE_CHOICES = ("exact", "orchestrator")
REVIEW_CONTEXT_SOURCES = ("current-task", "recent-session")
REVIEW_CONTEXT_AMBIGUITIES = ("ask", "newest", "refuse")
MAX_PRUNE_AGE_DAYS = 365_000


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


def _resolve_form_error(args: argparse.Namespace) -> str | None:
    """Adapt CLI arguments to the resolution form contract."""
    return resolve_form_error(
        discovery=bool(getattr(args, "list", False) or getattr(args, "next", False)),
        claim=getattr(args, "claim", None),
        disposition=getattr(args, "disposition", None),
        evidence=getattr(args, "evidence", None),
        author=getattr(args, "author", None),
    )


def _nonnegative_days(value: str) -> int:
    if not value.isascii() or not value.isdecimal():
        raise argparse.ArgumentTypeError("must be a non-negative whole number of days")
    days = int(value)
    if days > MAX_PRUNE_AGE_DAYS:
        raise argparse.ArgumentTypeError(f"must be no more than {MAX_PRUNE_AGE_DAYS} days")
    return days


def _tcp_port(value: str) -> int:
    if not value.isascii() or not value.isdecimal() or not 1 <= int(value) <= 65535:
        raise argparse.ArgumentTypeError("must be an integer from 1 to 65535")
    return int(value)


class _AfArgumentParser(argparse.ArgumentParser):
    """Keep cross-flag CLI contracts as ordinary argparse errors."""

    def parse_args(self, args: Iterable[str] | None = None, namespace: Any = None) -> Any:
        parsed = super().parse_args(args, namespace)
        if getattr(parsed, "command", None) == "resolve":
            error = _resolve_form_error(parsed)
            if error is not None:
                self.error(error)
        if parsed.command != "context":
            return parsed
        settings = ("enabled", "sources", "automatic_combine", "ambiguity")
        if parsed.context_command == "set" and all(
            getattr(parsed, k, None) is None for k in settings
        ):
            self.error("context set requires at least one setting")
        if parsed.context_command == "compose":
            if not parsed.plan and not parsed.review:
                self.error("context compose requires at least one --plan or --review")
            if not parsed.worktree_diff and not parsed.ranges:
                self.error("context compose requires --worktree-diff or at least one --range")
        return parsed


def _add_run_selection_args(run_p: argparse.ArgumentParser) -> None:
    # Optional: `--resume` names a run directory that already knows its
    # artifact, so requiring one again would invite passing a different
    # file than the run actually reviewed.
    run_p.add_argument("artifact", nargs="?", default=None)
    run_p.set_defaults(_mode_explicit=False, _profile_settings_explicit=set())
    run_p.add_argument(
        "--mode",
        default="report",
        choices=list(RUN_MODES),
        action=_ExplicitModeAction,
    )
    run_p.add_argument(
        "--profile",
        default=None,
        metavar="NAME",
        help="use a built-in review profile for this run",
    )
    run_p.add_argument(
        "--qualification-policy",
        choices=list(QUALIFICATION_POLICIES),
        default=None,
        action=_ExplicitProfileSettingAction,
        help="evidence rule for judging modes; defaults to cross-provider",
    )
    # The default depends on the mode (gate defaults to thorough), so
    # it is resolved after parsing rather than baked in here -- None means
    # "the operator did not say".
    run_p.add_argument(
        "--preset", default=None, choices=list(PRESETS), action=_ExplicitProfileSettingAction
    )
    run_p.add_argument(
        "--friend",
        action="append",
        default=[],
        help="cli:lens[:model], repeatable; overrides discovery",
    )
    self_selection = run_p.add_mutually_exclusive_group()
    self_selection.add_argument("--include-self", dest="include_self", action="store_true")
    self_selection.add_argument("--exclude-self", dest="include_self", action="store_false")
    run_p.set_defaults(include_self=None)
    run_p.add_argument(
        "--host-provider",
        default=None,
        metavar="NAME",
        help="explicitly identify the provider hosting this run",
    )
    run_p.add_argument(
        "--fresh-host-worker",
        action="store_true",
        help="treat explicitly named host-provider friends as fresh workers, not advisory host review",
    )
    run_p.add_argument(
        "--enable-provider",
        action="append",
        default=[],
        metavar="NAME",
        help="enable a provider for this run (repeatable)",
    )
    run_p.add_argument(
        "--disable-provider",
        action="append",
        default=[],
        metavar="NAME",
        help="disable a provider for this run (repeatable)",
    )
    # `exact` always reaches a terminal state unaided, which is what
    # makes the documented CLI usable from a plain shell; `orchestrator`
    # halts with exit 10 for judgment the runner cannot make.
    run_p.add_argument("--merge", default="exact", choices=list(MERGE_CHOICES))
    # An explicitly named roster may live anywhere, including inside the
    # repository -- naming it is the operator's act. Only the trusted
    # user-level path is ever picked up automatically.
    run_p.add_argument("--roster", default=None, metavar="FILE")
    # Invocation flags outrank everything, including a
    # roster entry's own values.
    run_p.add_argument("--model", default=None, help="override every friend's model")
    run_p.add_argument("--effort", default=None, help="override every friend's effort")
    run_p.add_argument(
        "--judging-effort",
        default=None,
        metavar="LEVEL",
        action=_ExplicitProfileSettingAction,
        help="effort for judging rounds only; 'inherit' drops an adapter default",
    )
    run_p.add_argument(
        "--critique-tool-budget",
        type=int,
        default=None,
        metavar="N",
        action=_ExplicitProfileSettingAction,
        help="ask critique-round friends for at most N tool calls; 0 drops an adapter default",
    )
    # Shape discovery without naming individual friends.
    run_p.add_argument(
        "--lens",
        action=_ExplicitProfileSettingAction,
        default=[],
        help="restrict discovery to these lenses",
    )
    run_p.add_argument(
        "--max-friends", type=int, default=None, metavar="N", action=_ExplicitProfileSettingAction
    )
    # A floor, not a ceiling. Without it, a run where 1 of 50 friends
    # answered (everyone else misconfigured, rate-limited, or down) exits 0
    # the same as a run where 50 of 50 did -- the report says plainly that
    # it reflects one opinion rather than disagreement between several, but
    # nothing in the exit code carries that, so a CI wrapper reading only
    # the exit code cannot tell the two apart. Opt-in and unenforced by
    # default: a fresh checkout with one CLI installed is a normal use of
    # this tool, not a degraded one, and a floor nobody asked for would
    # fail that case for no reason.
    run_p.add_argument(
        "--require-friends",
        type=int,
        default=None,
        metavar="N",
        action=_ExplicitProfileSettingAction,
        help="fail the run (exit 12) if fewer than N friends produce a usable answer",
    )


def _add_run_execution_args(run_p: argparse.ArgumentParser) -> None:
    # Worktrees and the run directory are removed at run end unless
    # asked otherwise. Keeping them is how you inspect what a friend saw.
    run_p.add_argument("--keep", action="store_true", help="keep friend worktrees for inspection")
    run_p.add_argument("--json", action="store_true", help="print run.json instead of the path")
    run_p.add_argument(
        "--failure-summary",
        choices=["terminal", "report-only"],
        default="terminal",
        help="where to show a zero-response review summary (default: terminal)",
    )
    # The escape hatch -- and the only way arbitrary flags ever reach a
    # friend. Command line ONLY -- never from any file -- and only together
    # with the acknowledgement below.
    run_p.add_argument(
        "--unsafe-extra-args",
        default=None,
        metavar="'...'",
        # Use the = form: argparse only accepts a dash-leading VALUE when it
        # contains a space, so `--unsafe-extra-args --foo` is parsed as two
        # flags while `--unsafe-extra-args '--foo --bar'` happens to work.
        # Saying so here beats letting an operator discover it.
        help="extra flags for every friend, e.g. --unsafe-extra-args='--foo'; "
        "requires --i-accept-unsandboxed",
    )
    run_p.add_argument("--i-accept-unsandboxed", action="store_true")
    # Every executable friend gets an allowlisted environment. This is for
    # the operator who knows a variable their CLI needs that its adapter
    # does not declare -- the alternative is a friend that fails to
    # authenticate with no useful error.
    run_p.add_argument(
        "--pass-env",
        action="append",
        default=[],
        metavar="VAR",
        help="also pass VAR to every executable friend process (repeatable)",
    )
    run_p.add_argument(
        "--allow-port",
        action="append",
        default=[],
        type=_tcp_port,
        metavar="PORT",
        help="also let friends under an OS sandbox connect to TCP PORT on any "
        "host, for this run only (repeatable)",
    )
    run_p.add_argument(
        "--resume",
        default=None,
        metavar="RUN_ID",
        help="continue a run that halted for the orchestrator (exit 10)",
    )
    # A friend with no read-only mode of its own is refused when the
    # OS offers no way to confine it; this accepts that risk explicitly and
    # stamps every affected friend in the report.
    run_p.add_argument(
        "--allow-unsandboxed-friend",
        action="store_true",
        help="fallback-only when no OS confinement mechanism is available: permit a provider "
        "without a read-only mode to run without confinement; it never disables an available "
        "bwrap or sandbox-exec. On fallback, it retains same-user filesystem read access",
    )
    run_p.add_argument(
        "--allow-external-tools",
        action="append",
        default=[],
        metavar="PROVIDER",
        help="allow provider-managed tools for PROVIDER (repeatable; '*' allows all)",
    )
    run_p.add_argument("--timeout", type=int, default=900, action=_ExplicitProfileSettingAction)
    run_p.add_argument("--out", default=None)
    run_p.add_argument(
        "--repo",
        default=None,
        metavar="PATH",
        help="explicit Git worktree root whose code friends may inspect; does not grant authority",
    )
    # Progress is ON by default and goes to stderr. A crossexam is silent
    # for tens of minutes otherwise, and a silent run cannot be told from a
    # hung one -- measured here at 357s for a single friend in a single
    # round, against a 900s default timeout.
    #
    # Default-on is safe for scripts because stdout is untouched: it still
    # carries the run directory and nothing else. Opting out exists for a
    # caller that captures both streams together and wants only the result.
    run_p.add_argument(
        "--no-progress",
        action="store_true",
        help="suppress per-friend progress on stderr (stdout is unaffected)",
    )
    run_p.add_argument(
        "--attributed",
        action="store_true",
        help="show judges who wrote each claim (judging is blind by default)",
    )
    # Run ceilings. --max-calls defaults to None rather than a number
    # because its default is DERIVED from the roster size (see
    # ceilings.derive_max_calls): a constant here is exactly the bug of
    # a shipped default that trips its own ceiling mid-run.
    run_p.add_argument(
        "--max-rounds", type=int, default=DEFAULT_MAX_ROUNDS, action=_ExplicitProfileSettingAction
    )
    run_p.add_argument("--max-calls", type=int, default=None, action=_ExplicitProfileSettingAction)
    run_p.add_argument(
        "--max-wall-clock",
        type=int,
        default=DEFAULT_MAX_WALL_CLOCK_S,
        action=_ExplicitProfileSettingAction,
    )
    run_p.add_argument(
        "--max-loop-iterations",
        type=int,
        default=DEFAULT_MAX_LOOP_ITERATIONS,
        action=_ExplicitProfileSettingAction,
    )
    # No default here: unset, a profile's max_tokens applies, then the user
    # configuration's (`providers set-run-max-tokens`), then none.
    run_p.add_argument(
        "--max-tokens",
        type=int,
        metavar="N",
        action=_ExplicitProfileSettingAction,
        help="no new round past N tokens; spend ending past N stops it (running calls finish)",
    )


def _configure_run_parser(run_p: argparse.ArgumentParser) -> None:
    _add_run_selection_args(run_p)
    _add_run_execution_args(run_p)


def _configure_resolve_parser(resolve_p: argparse.ArgumentParser) -> None:
    # Appends a Resolution to a finished run's ledger and re-reports
    # the gate. Separate from `run` because resolving happens after a human
    # has gone and changed something, which may be days later.
    resolve_p.add_argument("run_id", help="run directory name, or a path to one")
    discovery = resolve_p.add_mutually_exclusive_group()
    discovery.add_argument("--list", action="store_true", help="list unresolved canonical claims")
    discovery.add_argument(
        "--next", action="store_true", help="show the unique highest-priority claim"
    )
    resolve_p.add_argument("--claim", default=None, help="claim id, e.g. c-0007@2")
    resolve_p.add_argument("--disposition", default=None, choices=list(DISPOSITIONS))
    resolve_p.add_argument(
        "--evidence",
        default=None,
        help="a location the fix touched, e.g. src/auth.py:38 (required)",
    )
    resolve_p.add_argument("--author", default=None, help="defaults to $USER")
    resolve_p.add_argument("--out", default=None, help="run root, if not the default")


def _configure_init_parser(init_p: argparse.ArgumentParser) -> None:
    # Writes a roster from what is actually installed; asks nothing.
    init_p.add_argument("--force", action="store_true", help="overwrite an existing roster")
    init_p.add_argument("--out", default=None, help="write somewhere other than the default")
    init_p.add_argument(
        "--guided",
        action="store_true",
        help="preview a no-prompt setup change; use --apply to persist it",
    )
    init_p.add_argument(
        "--apply",
        action="store_true",
        help="apply the explicitly selected guided setup changes",
    )
    init_p.add_argument(
        "--default-profile",
        default=None,
        metavar="NAME",
        help="set the default built-in review profile in guided setup",
    )
    review_context_enabled = init_p.add_mutually_exclusive_group()
    review_context_enabled.add_argument(
        "--enable-review-context",
        action="store_const",
        const=True,
        default=None,
        dest="review_context_enabled",
        help="enable review-context resolution in guided setup",
    )
    review_context_enabled.add_argument(
        "--disable-review-context",
        action="store_const",
        const=False,
        default=None,
        dest="review_context_enabled",
        help="disable review-context resolution in guided setup",
    )
    init_p.add_argument(
        "--review-context-sources",
        default=None,
        metavar="SOURCES",
        help="set review-context source window in guided setup",
    )
    automatic_combine = init_p.add_mutually_exclusive_group()
    automatic_combine.add_argument(
        "--review-context-automatic-combine",
        action="store_const",
        const=True,
        default=None,
        dest="review_context_automatic_combine",
        help="enable automatic review-context combining in guided setup",
    )
    automatic_combine.add_argument(
        "--no-review-context-automatic-combine",
        action="store_const",
        const=False,
        default=None,
        dest="review_context_automatic_combine",
        help="disable automatic review-context combining in guided setup",
    )
    init_p.add_argument(
        "--review-context-ambiguity",
        default=None,
        metavar="POLICY",
        help="set review-context ambiguity policy in guided setup",
    )
    init_p.add_argument(
        "--enable-provider",
        action="append",
        default=[],
        metavar="NAME",
        help="enable a provider in guided setup (repeatable)",
    )
    init_p.add_argument(
        "--disable-provider",
        action="append",
        default=[],
        metavar="NAME",
        help="disable a provider in guided setup (repeatable)",
    )
    init_p.add_argument(
        "--ollama-model",
        default=None,
        metavar="MODEL",
        help="set Ollama's model in guided setup; requires --enable-provider ollama",
    )
    init_p.add_argument(
        "--json",
        action="store_true",
        help="print a guided setup preview as JSON",
    )


def _configure_doctor_parser(doctor_p: argparse.ArgumentParser) -> None:
    doctor_p.add_argument(
        "--chat",
        action="store_true",
        help="inspect receiver setup, listener counts and last live checks",
    )
    doctor_p.add_argument("--json", action="store_true", help="machine-readable output")
    doctor_p.add_argument(
        "--gc",
        action="store_true",
        help=(
            "remove run directories left by abandoned runs and release the git "
            "worktrees runs left registered (including --keep ones of finished runs)"
        ),
    )
    doctor_p.add_argument("--out", default=None, help="run root, if not the default")
    # The run doctor answers for: `afriend run --profile NAME --mode MODE`.
    doctor_p.add_argument(
        "--profile",
        default=None,
        metavar="NAME",
        help="answer for a run with this review profile (default: your default profile)",
    )
    doctor_p.add_argument(
        "--mode",
        default=None,
        choices=list(RUN_MODES),
        help="answer for a run in this mode (default: the profile's mode)",
    )


def _configure_status_parser(status_p: argparse.ArgumentParser) -> None:
    status_p.add_argument("run_id", metavar="RUN_ID_OR_PATH")
    status_p.add_argument("--out", default=None, help="run root, if not the default")
    status_p.add_argument("--json", action="store_true", help="machine-readable output")
    status_p.add_argument("--watch", action="store_true", help="follow live review progress")
    status_p.add_argument(
        "--details", action="store_true", help="with --watch, replay and follow claims and verdicts"
    )


def _configure_plan_parser(plan_p: argparse.ArgumentParser) -> None:
    plan_p.add_argument("run_id", metavar="RUN_ID_OR_PATH")
    plan_p.add_argument("--out", default=None, help="run root, if not the default")


def _configure_export_parser(export_p: argparse.ArgumentParser) -> None:
    export_p.add_argument("run_id", metavar="RUN_ID_OR_PATH")
    export_p.add_argument("--out", default=None, help="run root, if not the default")
    export_p.add_argument(
        "--output",
        default=None,
        metavar="FILE",
        help="write the JSON to a new FILE instead of stdout; refuses an existing file "
        "or a path inside the run directory",
    )


def _configure_runs_parser(runs_p: argparse.ArgumentParser) -> None:
    runs_sub = runs_p.add_subparsers(dest="runs_command", required=True)
    runs_list_p = runs_sub.add_parser("list")
    runs_list_p.add_argument("--out", default=None, help="run root, if not the default")
    runs_list_p.add_argument("--json", action="store_true", help="machine-readable output")
    runs_prune_p = runs_sub.add_parser("prune")
    runs_prune_p.add_argument("--older-than", required=True, type=_nonnegative_days, metavar="DAYS")
    runs_prune_p.add_argument("--out", default=None, help="run root, if not the default")
    runs_prune_p.add_argument("--json", action="store_true", help="machine-readable output")
    runs_prune_p.add_argument(
        "--confirm", action="store_true", help="remove selected terminal runs"
    )


def _configure_providers_parser(providers_p: argparse.ArgumentParser) -> None:
    provider_sub = providers_p.add_subparsers(dest="provider_command", required=True)
    list_p = provider_sub.add_parser("list")
    list_p.add_argument("--json", action="store_true", help="machine-readable output")
    for action in ("enable", "disable", "clear-model"):
        action_p = provider_sub.add_parser(action)
        action_p.add_argument("name", metavar="NAME")
    for action, verb in (("allow-external-tools", "grant"), ("deny-external-tools", "withdraw")):
        grant_p = provider_sub.add_parser(
            action,
            help=f"{verb} NAME's standing access to its own MCP servers, plugins and tools "
            "(user configuration only; `run --allow-external-tools` grants one run)",
        )
        grant_p.add_argument("name", metavar="NAME")
    models_p = provider_sub.add_parser("models")
    models_p.add_argument("name", metavar="NAME", nargs="?")
    models_p.add_argument("--json", action="store_true", help="machine-readable output")
    set_model_p = provider_sub.add_parser("set-model")
    set_model_p.add_argument("name", metavar="NAME")
    set_model_p.add_argument("model", metavar="MODEL")
    set_ports_p = provider_sub.add_parser("set-ports")
    set_ports_p.add_argument("name", metavar="NAME")
    set_ports_p.add_argument("ports", metavar="PORTS", help="comma-separated, e.g. 443,8080")
    clear_ports_p = provider_sub.add_parser("clear-ports")
    clear_ports_p.add_argument("name", metavar="NAME")
    set_default_ports_p = provider_sub.add_parser("set-default-ports")
    set_default_ports_p.add_argument("ports", metavar="PORTS", help="comma-separated")
    provider_sub.add_parser("clear-default-ports")
    set_tokens_p = provider_sub.add_parser(
        "set-max-tokens",
        help="no new call to NAME once its friends spent N tokens (running calls finish)",
    )
    set_tokens_p.add_argument("name", metavar="NAME")
    set_tokens_p.add_argument("tokens", metavar="N", type=int)
    provider_sub.add_parser("clear-max-tokens").add_argument("name", metavar="NAME")
    set_run_tokens_p = provider_sub.add_parser(
        "set-run-max-tokens",
        help="every run's --max-tokens unless a flag or profile sets one",
    )
    set_run_tokens_p.add_argument("tokens", metavar="N", type=int)
    provider_sub.add_parser("clear-run-max-tokens")


def _configure_profiles_parser(profiles_p: argparse.ArgumentParser) -> None:
    profiles_sub = profiles_p.add_subparsers(dest="profiles_command", required=True)
    list_profiles_p = profiles_sub.add_parser("list")
    list_profiles_p.add_argument("--json", action="store_true")
    show_profiles_p = profiles_sub.add_parser("show")
    show_profiles_p.add_argument("name", metavar="NAME")
    show_profiles_p.add_argument("--json", action="store_true")
    for action in ("create", "update"):
        profile_p = profiles_sub.add_parser(action)
        profile_p.add_argument("name", metavar="NAME")
        profile_p.add_argument("--base", default=None, metavar="NAME")
        profile_p.add_argument("--mode", choices=list(RUN_MODES), default=None)
        profile_p.add_argument("--preset", choices=list(PRESETS), default=None)
        profile_p.add_argument(
            "--qualification-policy", choices=list(QUALIFICATION_POLICIES), default=None
        )
        profile_p.add_argument("--lens", action="append", default=None, metavar="NAME")
        profile_p.add_argument("--max-friends", type=int, default=None, metavar="N")
        profile_p.add_argument("--require-friends", type=int, default=None, metavar="N")
        profile_p.add_argument("--timeout", type=int, default=None, metavar="SECONDS")
        profile_p.add_argument("--max-rounds", type=int, default=None, metavar="N")
        profile_p.add_argument("--max-calls", type=int, default=None, metavar="N")
        profile_p.add_argument("--max-wall-clock", type=int, default=None, metavar="SECONDS")
        profile_p.add_argument("--max-loop-iterations", type=int, default=None, metavar="N")
        profile_p.add_argument("--max-tokens", type=int, default=None, metavar="N")
        profile_p.add_argument("--judging-effort", default=None, metavar="LEVEL")
        profile_p.add_argument("--critique-tool-budget", type=int, default=None, metavar="N")
        grant_group = profile_p.add_mutually_exclusive_group()
        grant_group.add_argument(
            "--allow-external-tools",
            action="append",
            default=None,
            metavar="PROVIDER",
            help="runs using this profile let PROVIDER use its own MCP servers, plugins "
            "and tools (repeatable; replaces the profile's list)",
        )
        grant_group.add_argument(
            "--no-external-tools",
            action="store_true",
            help="this profile grants no provider external tools (overrides its base)",
        )
    profiles_sub.choices["create"].set_defaults(base_required=True)
    profiles_sub.add_parser("delete").add_argument("name", metavar="NAME")
    profiles_sub.add_parser("set-default").add_argument("name", metavar="NAME")


def _configure_context_parser(context_p: argparse.ArgumentParser) -> None:
    context_sub = context_p.add_subparsers(dest="context_command", required=True)
    context_show = context_sub.add_parser("show")
    context_show.add_argument("--json", action="store_true", help="machine-readable output")

    context_set = context_sub.add_parser("set")
    context_enabled = context_set.add_mutually_exclusive_group()
    context_enabled.add_argument("--enabled", action="store_const", const=True, default=None)
    context_enabled.add_argument("--disabled", dest="enabled", action="store_const", const=False)
    context_set.add_argument("--sources", choices=sorted(REVIEW_CONTEXT_SOURCES), default=None)
    context_automatic = context_set.add_mutually_exclusive_group()
    context_automatic.add_argument(
        "--automatic-combine", action="store_const", const=True, default=None
    )
    context_automatic.add_argument(
        "--no-automatic-combine", dest="automatic_combine", action="store_const", const=False
    )
    context_set.add_argument(
        "--ambiguity", choices=sorted(REVIEW_CONTEXT_AMBIGUITIES), default=None
    )

    context_compose = context_sub.add_parser("compose")
    context_compose.add_argument("--repo", required=True, metavar="REPO")
    context_compose.add_argument("--out", required=True, metavar="COMPOSITE")
    context_compose.add_argument("--plan", action="append", default=[], metavar="PLAN")
    context_compose.add_argument("--review", action="append", default=[], metavar="REVIEW")
    context_compose.add_argument("--worktree-diff", action="store_true")
    context_compose.add_argument(
        "--range", dest="ranges", action="append", default=[], metavar="BASE..HEAD"
    )
    context_compose.add_argument("--json", action="store_true", help="machine-readable output")


def _configure_skills_parser(skills_p: argparse.ArgumentParser) -> None:
    skills_p.add_argument("--json", action="store_true", help="machine-readable output")
    skills_sub = skills_p.add_subparsers(dest="skills_command", metavar="update")
    update_p = skills_sub.add_parser(
        "update",
        help="refresh hosts that already have afriend from this CLI's own copy",
    )
    update_p.add_argument(
        "--dry-run", action="store_true", help="print every command and file change; run none"
    )
    update_p.add_argument(
        "--migrate",
        action="store_true",
        help="also switch hosts that load from a checkout or another source to the CLI's copy",
    )
    update_p.add_argument("--json", action="store_true", help="machine-readable output")


def build_parser() -> argparse.ArgumentParser:
    parser = _AfArgumentParser(prog="afriend")
    parser.add_argument("--version", action="version", version=f"afriend {__version__}")
    parser.add_argument(
        "--json", dest="home_json", action="store_true", help="bare `afriend` overview as JSON"
    )
    sub = parser.add_subparsers(dest="command", metavar="COMMAND")

    _configure_run_parser(_command(sub, "run"))
    configure_chat(_command(sub, "chat"))
    _configure_resolve_parser(_command(sub, "resolve"))
    _configure_init_parser(_command(sub, "init"))
    _configure_doctor_parser(_command(sub, "doctor"))
    _configure_status_parser(_command(sub, "status"))
    _configure_plan_parser(_command(sub, "plan"))
    _configure_export_parser(_command(sub, "export"))
    _configure_runs_parser(_command(sub, "runs"))
    _configure_providers_parser(_command(sub, "providers"))
    _configure_profiles_parser(_command(sub, "profiles"))
    _configure_context_parser(_command(sub, "context"))
    _configure_skills_parser(_command(sub, "skills"))
    return parser


def _specs_from_flags(
    values: list[str], timeout: int, registry: dict[str, Adapter], fake_enabled: bool
) -> list[FriendSpec]:
    """Build FriendSpecs directly from repeated --friend cli:lens flags.

    Deliberately bypasses roster.resolve(overrides=...) entirely, rather
    than converting each flag into an override dict and routing it through
    resolve(). Two reasons:

    1. roster.resolve(..., overrides=[]) treats an *explicit* empty list the
       same as "no overrides given" and falls through to full
       auto-discovery (a landmine inherited from Task 10, documented in
       test_roster.py's neighbors). --friend's own default is `[]`
       (argparse action="append", default=[]) precisely when the caller
       requests auto-discovery, so the two meanings of "empty" would
       collide if this function routed through resolve() at all: an
       explicit but empty override intent would be indistinguishable from
       "no --friend flags given". Building specs directly here means empty
       is only ever the "not given" case (handled by cmd_run choosing the
       discovery branch instead of calling this function), never something
       that can silently expand into every discovered friend.
    2. It is the cleanest available seam for the "fake" test-only cli (see
       the module docstring on tests/test_run_end_to_end.py): "fake" has no
       adapter in the registry at all, so routing it through
       roster.resolve's overrides validation (which requires
       registry[entry["cli"]] to exist) would need either a fabricated
       adapter or a special case inside roster.py -- a Task 10 file this
       task does not own.

    An unknown `cli` therefore raises UsageError (exit 2) here directly,
    the same fix Task 10 needed for roster.resolve's own overrides path
    (a config typo is a usage error, not "no friends available" -- see
    errors.NoFriendsError's exit code 3 vs UsageError's exit 2).
    """
    specs = []
    for index, value in enumerate(values):
        cli, sep, lens = value.partition(":")
        if not sep or not cli or not lens:
            raise UsageError(f"--friend must be formatted as cli:lens, got {value!r}")
        model: str | None = None
        if cli == "fake":
            if not fake_enabled:
                raise UsageError(
                    "cli 'fake' is only available when AF_FAKE_FRIEND is set "
                    "(it exists for tests, not real runs)"
                )
            # fake:<mode> defaults to doc scope, same as always. A test that
            # specifically needs to exercise the repo-scope worktree path
            # (which no real adapter can reach in a test environment with
            # no agent CLI on PATH -- the whole point of that PATH
            # restriction) may instead write fake:<mode>:repo to request
            # it explicitly. This suffix is only recognized for the
            # test-only "fake" cli; it has no effect on any real adapter.
            lens, _, scope_suffix = lens.partition(":")
            if scope_suffix and scope_suffix not in ("repo", "doc"):
                raise UsageError(
                    f"fake friend scope suffix must be 'repo' or 'doc', got {scope_suffix!r}"
                )
            scope = scope_suffix or "doc"
            validate_lens(lens)
        else:
            adapter = registry.get(cli)
            if adapter is None:
                raise UsageError(f"unknown cli: {cli!r} (known: {sorted(registry) or 'none'})")
            # An optional third slot names the model: `cli:lens:model`. The
            # design defines a friend as (cli, model, effort, lens)
            # and without this the only way to set one is a roster file,
            # which has no flag to load it yet. That made the whole HTTP
            # transport unreachable from the CLI, since ollama has no
            # default model and must be told which to run.
            lens, _, model_suffix = lens.partition(":")
            model = model_suffix or None
            validate_lens(lens)
            # The model reaches argv through the adapter's model_flag, so it
            # crosses the same trust boundary a roster entry does and gets
            # the same validation rather than a weaker one.
            if model is not None and MODEL_RE.fullmatch(model) is None:
                raise UsageError(f"invalid model {model!r}: must match {MODEL_RE.pattern!r}")
            if adapter.transport == "http":
                # An HTTP friend is a bare model behind an endpoint: no
                # filesystem access to constrain, so no verified readonly
                # control exists and repo scope would be a claim about
                # enforcement that never happened. Doc scope always -- containment comes
                # from handing it only the artifact text.
                scope = "doc"
            else:
                scope = "repo" if adapter.is_readonly else "doc"
        name = f"{cli}-{lens}-{index}"
        validate_friend_name(name)
        specs.append(
            FriendSpec(
                name=name,
                cli=cli,
                lens=lens,
                model=model,
                effort=None,
                scope=scope,
                timeout=timeout,
            )
        )
    return specs
