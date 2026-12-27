"""Argument parsing: the `afriend` parser itself, and turning repeated
--friend cli:lens flags into FriendSpecs.

Split out of cli.py.
"""

import argparse
from collections.abc import Iterable
from typing import Any, NoReturn

from . import __version__
from .adapters import Adapter, FriendSpec
from .chatargs import configure_chat
from .commandhelp import _command
from .doctorargs import configure_doctor_parser
from .errors import UsageError
from .ids import validate_friend_name
from .presets import PRESETS
from .qualification import QUALIFICATION_POLICIES
from .resolutions import DISPOSITIONS, resolve_form_error
from .runargs import configure_run_parser
from .trust import MODEL_RE, validate_lens

RUN_MODES = ("report", "crossexam", "gate", "loop")
MERGE_CHOICES = ("exact", "orchestrator")
REVIEW_CONTEXT_SOURCES = ("current-task", "recent-session")
REVIEW_CONTEXT_AMBIGUITIES = ("ask", "newest", "refuse")
MAX_PRUNE_AGE_DAYS = 365_000
_COMMAND_HINTS: dict[str, str] = {
    "resume": "Did you mean: afriend run --resume <run-id>",
    "review": "Did you mean: afriend run <file>",
}


def _resolve_form_error(args: argparse.Namespace) -> str | None:
    """Adapt CLI arguments to the resolution form contract."""
    return resolve_form_error(
        discovery=bool(getattr(args, "list", False) or getattr(args, "next", False)),
        interactive=bool(getattr(args, "interactive", False)),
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


class _AfArgumentParser(argparse.ArgumentParser):
    """Keep cross-flag CLI contracts as ordinary argparse errors."""

    def error(self, message: str) -> NoReturn:
        if self.prog == "afriend":
            for alias, hint in _COMMAND_HINTS.items():
                if message.startswith(f"argument COMMAND: invalid choice: {alias!r}"):
                    message = f"{message}\n{hint}"
                    break
        super().error(message)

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
    discovery.add_argument(
        "-i",
        "--interactive",
        action="store_true",
        help="interactively pick and resolve blocking claims on a terminal",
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
        "-i",
        "--interactive",
        action="store_true",
        help="walk through guided setup interactively on a terminal (implies --guided)",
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


def _configure_status_parser(status_p: argparse.ArgumentParser) -> None:
    status_p.add_argument(
        "run_id",
        nargs="?",
        default=None,
        metavar="RUN_ID_OR_PATH",
        help="run id or path (defaults to the most recent run)",
    )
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

    configure_run_parser(_command(sub, "run"), run_modes=RUN_MODES, merge_choices=MERGE_CHOICES)
    configure_chat(_command(sub, "chat"))
    _configure_resolve_parser(_command(sub, "resolve"))
    _configure_init_parser(_command(sub, "init"))
    configure_doctor_parser(_command(sub, "doctor"), RUN_MODES)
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
