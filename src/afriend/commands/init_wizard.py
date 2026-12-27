"""Interactive TTY wizard for `afriend init --interactive` / `-i`.

Collects guided-setup choices on stderr/stdin, previews the resulting plan
through the standard guided-setup summary, and persists only after explicit
confirmation (defaulting to no-write).
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass
import sys
from typing import Any, TextIO

from .. import providerconfig, reviewprofiles, sessionconfig, termstyle
from ..errors import UsageError


def _is_interactive_tty() -> bool:
    """Return True when stdin is attached to an interactive terminal."""
    stream = sys.stdin
    isatty = getattr(stream, "isatty", None)
    return bool(callable(isatty) and isatty())


def _read_input(prompt: str = "") -> str:
    """Wrapper around built-in input so tests can inject scripted replies."""
    return input(prompt)


def _prompt(message: str, *, input_fn: Callable[[str], str], err: TextIO) -> str:
    print(message, end="", flush=True, file=err)
    return input_fn("")


def _prompt_yes_no(
    message: str,
    *,
    default: bool,
    input_fn: Callable[[str], str],
    err: TextIO,
) -> bool:
    while True:
        raw = _prompt(message, input_fn=input_fn, err=err).strip().lower()
        if not raw:
            return default
        if raw in {"y", "yes"}:
            return True
        if raw in {"n", "no"}:
            return False
        print("  please answer y or n.", file=err)


def _prompt_optional_bool(
    message: str,
    *,
    input_fn: Callable[[str], str],
    err: TextIO,
) -> bool | None:
    while True:
        raw = _prompt(message, input_fn=input_fn, err=err).strip().lower()
        if not raw:
            return None
        if raw in {"y", "yes"}:
            return True
        if raw in {"n", "no"}:
            return False
        print("  please answer y, n, or press Enter to keep the current value.", file=err)


def _prompt_optional_choice(
    message: str,
    *,
    choices: set[str] | frozenset[str],
    input_fn: Callable[[str], str],
    err: TextIO,
) -> str | None:
    ordered = sorted(choices)
    while True:
        raw = _prompt(message, input_fn=input_fn, err=err).strip()
        if not raw:
            return None
        if raw in choices:
            return raw
        print(f"  invalid choice {raw!r}; expected one of {', '.join(ordered)}.", file=err)


def _prompt_provider_list(
    message: str,
    *,
    known: set[str],
    forbidden: set[str],
    input_fn: Callable[[str], str],
    err: TextIO,
) -> list[str]:
    ordered_known = sorted(known)
    while True:
        raw = _prompt(message, input_fn=input_fn, err=err).strip()
        if not raw:
            return []
        parts = [part.strip() for part in raw.split(",")]
        if any(not part for part in parts):
            print("  empty provider name; use comma-separated provider names.", file=err)
            continue
        unknown = [name for name in parts if name not in known]
        if unknown:
            print(
                f"  unknown provider(s): {', '.join(unknown)} (known: {', '.join(ordered_known)}).",
                file=err,
            )
            continue
        conflicts = sorted(set(parts) & forbidden)
        if conflicts:
            print(
                f"  cannot both enable and disable: {', '.join(conflicts)}.",
                file=err,
            )
            continue
        seen: list[str] = []
        for name in parts:
            if name not in seen:
                seen.append(name)
        return seen


def _prompt_ollama_model(
    *,
    existing_model: str | None,
    input_fn: Callable[[str], str],
    err: TextIO,
) -> str | None:
    if existing_model is not None:
        prompt = f"Ollama model [current: {existing_model}, Enter to keep]: "
    else:
        prompt = "Ollama model (required when enabling ollama, e.g. qwen3:8b): "
    while True:
        raw = _prompt(prompt, input_fn=input_fn, err=err).strip()
        if not raw:
            if existing_model is not None:
                return None
            print("  Ollama model is required when enabling ollama.", file=err)
            continue
        try:
            providerconfig._validate_model(
                providerconfig.config_path(), "providers.ollama.model", raw
            )
        except UsageError as exc:
            print(f"  {exc}", file=err)
            continue
        return raw


def _prompt_profile(
    session: sessionconfig.SessionConfig,
    *,
    input_fn: Callable[[str], str],
    err: TextIO,
) -> str | None:
    color = termstyle.wants_color(err)
    all_names = sorted({*reviewprofiles.names(), *session.profiles})
    if color:
        print(
            f"\n{termstyle.heading('Profiles', enabled=True)}  "
            f"{termstyle.dim(f'(current default: {session.default_profile})', enabled=True)}",
            file=err,
        )
    else:
        print(f"\nProfiles (current default: {session.default_profile}):", file=err)
    for name in all_names:
        resolved = reviewprofiles.resolve(name, session.profiles)
        assert resolved is not None
        if color:
            marker = (
                termstyle.paint("●", termstyle.MINT, enabled=True)
                if name == session.default_profile
                else termstyle.dim("·", enabled=True)
            )
            print(
                f"  {marker} {termstyle.paint(f'{name:<10}', termstyle.BLUE, enabled=True, bold=True)} "
                f"{termstyle.dim(resolved.mode, enabled=True)}",
                file=err,
            )
        else:
            print(f"  {name} ({resolved.mode})", file=err)
    raw_prompt = f"Default profile [Enter to keep '{session.default_profile}']: "
    prompt = termstyle.paint(raw_prompt, termstyle.GOLD, enabled=color, bold=True)
    while True:
        raw = _prompt(prompt, input_fn=input_fn, err=err).strip()
        if not raw:
            return None
        if reviewprofiles.resolve(raw, session.profiles) is not None:
            return raw
        print(
            f"  unknown profile {raw!r}; expected one of {', '.join(all_names)}.",
            file=err,
        )


def _prompt_review_context(
    current: sessionconfig.ReviewContextConfig,
    *,
    input_fn: Callable[[str], str],
    err: TextIO,
) -> dict[str, Any]:
    if not _prompt_yes_no(
        "\nConfigure review-context policy? [y/N]: ",
        default=False,
        input_fn=input_fn,
        err=err,
    ):
        return {}
    enabled = _prompt_optional_bool(
        f"Review context enabled? [y/n, Enter to keep {'yes' if current.enabled else 'no'}]: ",
        input_fn=input_fn,
        err=err,
    )
    sources_list = "/".join(sorted(sessionconfig.REVIEW_CONTEXT_SOURCES))
    sources = _prompt_optional_choice(
        f"Review context sources ({sources_list}) [Enter to keep '{current.sources}']: ",
        choices=sessionconfig.REVIEW_CONTEXT_SOURCES,
        input_fn=input_fn,
        err=err,
    )
    automatic_combine = _prompt_optional_bool(
        f"Automatic combine? [y/n, Enter to keep {'yes' if current.automatic_combine else 'no'}]: ",
        input_fn=input_fn,
        err=err,
    )
    ambiguity_list = "/".join(sorted(sessionconfig.REVIEW_CONTEXT_AMBIGUITIES))
    ambiguity = _prompt_optional_choice(
        f"Ambiguity policy ({ambiguity_list}) [Enter to keep '{current.ambiguity}']: ",
        choices=sessionconfig.REVIEW_CONTEXT_AMBIGUITIES,
        input_fn=input_fn,
        err=err,
    )
    return {
        "review_context_enabled": enabled,
        "review_context_sources": sources,
        "review_context_automatic_combine": automatic_combine,
        "review_context_ambiguity": ambiguity,
    }


def _display_providers(provider_rows: list[dict[str, object]], *, err: TextIO) -> None:
    color = termstyle.wants_color(err)
    if color:
        print(
            f"{termstyle.paint('◆ A Friend · guided setup', termstyle.BLUE, enabled=True, bold=True)}",
            file=err,
        )
        print("", file=err)
        print(termstyle.heading("Providers", enabled=True), file=err)
    else:
        print("Providers:", file=err)
    for row in provider_rows:
        model = row.get("model")
        if color:
            readiness = str(row["readiness"])
            icon = (
                termstyle.paint("●", termstyle.MINT, enabled=True)
                if readiness == "available"
                else termstyle.paint("◌", termstyle.AMBER, enabled=True)
                if readiness == "not-probed"
                else termstyle.paint("○", termstyle.MUTED, enabled=True)
            )
            name = termstyle.bold(f"{row['name']!s:<10}", enabled=True)
            badge = termstyle.status_badge(f"{readiness:<11}", enabled=True)
            meta = f"enabled={row['enabled']}  discovered={row['discovered']}"
            if model is not None:
                meta += f"  model={model}"
            print(f"  {icon} {name} {badge}  {termstyle.dim(meta, enabled=True)}", file=err)
        else:
            model_suffix = f"; model={model}" if model is not None else ""
            print(
                f"  {row['name']}: {row['readiness']} "
                f"(enabled={row['enabled']}; discovered={row['discovered']}{model_suffix})",
                file=err,
            )
    if color:
        print("", file=err)


@dataclass(frozen=True)
class WizardHooks:
    """Guided-init callbacks injected from `commands/init.py`."""

    known: set[str]
    provider_rows: list[dict[str, object]]
    current_policy: providerconfig.ProviderPolicy
    current_session: sessionconfig.SessionConfig
    preview: Callable[[argparse.Namespace], None]
    apply: Callable[[argparse.Namespace], None]


def _collect_choices(
    args: argparse.Namespace,
    hooks: WizardHooks,
    *,
    input_fn: Callable[[str], str],
    err: TextIO,
) -> argparse.Namespace:
    _display_providers(hooks.provider_rows, err=err)
    enabled = _prompt_provider_list(
        "Providers to enable (comma-separated, Enter for none): ",
        known=hooks.known,
        forbidden=set(),
        input_fn=input_fn,
        err=err,
    )
    disabled = _prompt_provider_list(
        "Providers to disable (comma-separated, Enter for none): ",
        known=hooks.known,
        forbidden=set(enabled),
        input_fn=input_fn,
        err=err,
    )
    ollama_model: str | None = getattr(args, "ollama_model", None)
    if "ollama" in enabled and ollama_model is None:
        ollama_model = _prompt_ollama_model(
            existing_model=hooks.current_policy.setting("ollama").model,
            input_fn=input_fn,
            err=err,
        )
    default_profile = _prompt_profile(hooks.current_session, input_fn=input_fn, err=err)
    rc_values = _prompt_review_context(
        hooks.current_session.review_context, input_fn=input_fn, err=err
    )
    return argparse.Namespace(
        force=getattr(args, "force", False),
        out=getattr(args, "out", None),
        guided=True,
        interactive=True,
        apply=False,
        json=False,
        enable_provider=enabled,
        disable_provider=disabled,
        ollama_model=ollama_model,
        default_profile=default_profile,
        review_context_enabled=rc_values.get("review_context_enabled"),
        review_context_sources=rc_values.get("review_context_sources"),
        review_context_automatic_combine=rc_values.get("review_context_automatic_combine"),
        review_context_ambiguity=rc_values.get("review_context_ambiguity"),
    )


def run_init_wizard(
    args: argparse.Namespace,
    hooks: WizardHooks,
    *,
    input_fn: Callable[[str], str] | None = None,
    is_tty: Callable[[], bool] | None = None,
    err: TextIO | None = None,
) -> int:
    """Run the interactive guided-setup wizard and apply only on explicit confirmation."""
    if getattr(args, "json", False):
        raise UsageError("--interactive cannot be combined with --json")
    tty_check = _is_interactive_tty if is_tty is None else is_tty
    if not tty_check():
        raise UsageError("--interactive requires an interactive terminal (TTY) on stdin")
    reader = _read_input if input_fn is None else input_fn
    out_err = sys.stderr if err is None else err
    try:
        wizard_args = _collect_choices(args, hooks, input_fn=reader, err=out_err)
        color = termstyle.wants_color(out_err)
        print("", file=out_err)
        if color:
            print(termstyle.rule(56, enabled=True), file=out_err)
        hooks.preview(wizard_args)
        confirmed = _prompt_yes_no(
            termstyle.paint(
                "\nApply these changes now? [y/N]: ", termstyle.GOLD, enabled=color, bold=True
            ),
            default=False,
            input_fn=reader,
            err=out_err,
        )
    except EOFError:
        print("\ncancelled; no files were written", file=out_err)
        return 1
    except KeyboardInterrupt:
        print("\ncancelled; no files were written", file=out_err)
        return 130

    if not confirmed:
        print("no files were written", file=out_err)
        return 0
    hooks.apply(wizard_args)
    return 0
