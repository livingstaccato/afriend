"""`afriend init`: write a roster reflecting what is actually installed.

It "probes `$PATH`, checks auth, reads each CLI's own config where the
format is known, and writes a commented roster reflecting discovered reality
-- a file to edit, not a wizard to answer."

So this asks nothing. It writes what the machine actually has, with the
reasoning in comments, and leaves the editing to a human who can see it all
at once. `afriend doctor` performs the same probe read-only.

It refuses to overwrite without `--force`, because the file it would replace
is one someone edited by hand.
"""

import argparse
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import Any

from .. import execresolve, providerconfig, reviewprofiles, sandbox, sessionconfig, termstyle
from ..adapters import Adapter, load_adapters
from ..authority import AuthorityPolicy
from ..errors import NoFriendsError, UsageError
from ..hostonly import host_would_be_ready
from ..paths import ADAPTER_DIR
from ..prompt import available_lenses
from ..readiness import ReadinessState, assess_all, detect_host, effective_host_inclusion
from ..rosterfile import default_roster_path, render
from . import init_wizard

_GUIDED_SETUP_SCHEMA_VERSION = 1


# Flags only the guided flow reads. Without --guided each of these was
# accepted, never validated and silently dropped, while the command still
# printed "wrote N friend(s)" -- so an operator who asked to enable a
# provider, pin an Ollama model or set a default profile was told the write
# succeeded and got none of it. --apply was already guarded this way; the
# other eight were not.
_GUIDED_ONLY_FLAGS = (
    ("apply", "--apply"),
    ("json", "--json"),
    ("enable_provider", "--enable-provider"),
    ("disable_provider", "--disable-provider"),
    ("default_profile", "--default-profile"),
    ("ollama_model", "--ollama-model"),
    ("review_context_enabled", "--enable-review-context/--disable-review-context"),
    ("review_context_sources", "--review-context-sources"),
    (
        "review_context_automatic_combine",
        "--review-context-automatic-combine/--no-review-context-automatic-combine",
    ),
    ("review_context_ambiguity", "--review-context-ambiguity"),
)


# `store_const` pairs whose off-switch carries `const=False` over a `None`
# default. For these, `False` means "the user explicitly asked for off" --
# the one thing a presence check must not read as absence. Every other
# guided-only dest is a `store_true` (default `False`) or a collection
# (default `[]`), where a falsy value really does mean "not supplied".
_TRI_STATE_GUIDED_ONLY = frozenset(
    {
        "review_context_enabled",
        "review_context_automatic_combine",
    }
)


def _was_supplied(args: argparse.Namespace, attribute: str) -> bool:
    value = getattr(args, attribute, None)
    if attribute in _TRI_STATE_GUIDED_ONLY:
        return value is not None
    return value not in (None, False, (), [])


def _is_interactive_tty() -> bool:
    return init_wizard._is_interactive_tty()


def cmd_init(args: argparse.Namespace) -> int:
    if getattr(args, "interactive", False):
        return _cmd_interactive_init(args)
    if getattr(args, "guided", False):
        return _cmd_guided_init(args)
    supplied = [flag for attribute, flag in _GUIDED_ONLY_FLAGS if _was_supplied(args, attribute)]
    if supplied:
        raise UsageError(
            f"{', '.join(supplied)} {'requires' if len(supplied) == 1 else 'require'} "
            "--guided; without it these are not read and the roster is written "
            "from what is installed."
        )

    target, count = _write_roster(args)
    print(target)
    print(
        f"wrote {count} friend(s) from what is installed. Edit it, then "
        f"run `afriend run <artifact>` -- it is picked up automatically.",
        file=sys.stderr,
    )
    return 0


def _roster_target(args: argparse.Namespace) -> Path:
    target = Path(args.out) if args.out else default_roster_path()
    if target.exists() and not args.force:
        raise UsageError(
            f"{target} already exists. It is a file you are meant to edit, so "
            "this will not overwrite it; pass --force if that is what you want."
        )
    return target


def _write_roster(args: argparse.Namespace, *, target: Path | None = None) -> tuple[Path, int]:
    """Write the normal discovered roster without choosing a user-facing stream."""
    target = _roster_target(args) if target is None else target
    contents, count = _render_roster(args)
    with _staged_roster(target, contents) as staged:
        try:
            staged.replace(target)
            _fsync_directory(target.parent)
        except OSError as exc:
            raise UsageError(f"{target}: cannot finalize roster: {exc}") from exc
    return target, count


def _render_roster(
    args: argparse.Namespace,
    *,
    registry: dict[str, Adapter] | None = None,
    policy: providerconfig.ProviderPolicy | None = None,
) -> tuple[str, int]:
    """Perform normal discovery and return a roster before anything is written."""

    registry = load_adapters(ADAPTER_DIR) if registry is None else registry
    policy = providerconfig.load(registry) if policy is None else policy
    authority_policy = AuthorityPolicy.deny_all()
    host = detect_host(os.environ)
    include_self = effective_host_inclusion(host)
    readiness = assess_all(
        registry,
        policy,
        which=execresolve.safe_which,
        include_self=include_self,
        authority_policy=authority_policy,
    )
    eligible = {ReadinessState.READY, ReadinessState.REACHABLE_UNCONFIGURED}
    selected = [name for name, row in readiness.items() if row.state in eligible]
    host_only_notes: list[str] = []
    if not selected and host_would_be_ready(
        registry,
        readiness,
        host,
        policy,
        env=os.environ,
        which=execresolve.safe_which,
        authority_policy=authority_policy,
    ):
        # The same rule a run applies under every host: the host's own
        # provider is the only one here, and a report run would use it as a
        # fresh worker. Writing nothing and claiming no CLI is on PATH would
        # be false; write it and say what it means.
        assert host is not None
        selected = [host]
        readiness = assess_all(
            {host: registry[host]},
            policy,
            which=execresolve.safe_which,
            include_self=True,
            host_provider=host,
            authority_policy=authority_policy,
        )
        host_only_notes.append(
            f"{host}: it is the host running afriend and the only provider found. Runs "
            f"under this host use it as a fresh worker in report mode only; install a "
            "second provider for an independent review or any judging mode."
        )
    if not selected:
        raise NoFriendsError(
            "no agent CLIs found on PATH, so there is nothing to write a roster "
            "from. Install at least two (claude, codex, agy, opencode, pi, kimi) or run a "
            "local ollama, then try again."
        )

    lenses = available_lenses()
    notes: list[str] = host_only_notes
    entries = []
    # Probed lazily and at most once, the same way readiness does it: a
    # roster of HTTP friends alone must not cause any confinement probing,
    # and the answer cannot change within one render.
    mechanism: str | None = None
    mechanism_probed = False

    def confinement_mechanism() -> str | None:
        nonlocal mechanism, mechanism_probed
        if not mechanism_probed:
            mechanism = sandbox.detect()
            mechanism_probed = True
        return mechanism

    for index, cli in enumerate(selected):
        adapter = registry[cli]
        assessed = readiness[cli]
        lens = lenses[index % len(lenses)]
        entry: dict[str, object] = {
            "name": f"{cli}-{lens}",
            "cli": cli,
            "lens": lens,
            # Same rule the discovery path uses: a CLI with no verified
            # read-only control only ever sees the artifact.
            "scope": "repo" if adapter.is_readonly else "doc",
        }
        if assessed.model is not None:
            entry["model"] = assessed.model
        if adapter.transport == "http" and assessed.model is None:
            # An HTTP friend is a bare model behind an endpoint and has no
            # default -- a roster naming one without a model would fail at
            # dispatch, so the placeholder is written and called out.
            entry["model"] = "CHANGE-ME"
            notes.append(
                f"{cli}: set a model. It is an HTTP endpoint with no default, "
                "so this entry will not run until you name one. It has no "
                "filesystem access of any kind, so it needs no confinement."
            )
        if adapter.needs_os_confinement and adapter.transport != "http":
            # Only an adapter that SPAWNS something can be confined. An HTTP
            # friend is a bare model behind an endpoint with no subprocess and
            # no filesystem access at all -- telling the operator it runs
            # under a sandbox would describe a mechanism that never engages.
            #
            # Keyed on the predicate dispatch decides with, and stating the
            # reason and the scope this entry actually got: agy has a
            # read-only mode, runs at repo scope, and is still confined, so
            # the older wording was wrong about it three ways over.
            #
            # The reason comes from the adapter rather than a branch of its
            # own -- one decision, two subjects, so this note and dispatch's
            # refusal cannot drift apart.
            reason = adapter.confinement_reason()
            # "at", not "limited to": `repo` is the WIDER of the two scopes
            # -- a git worktree of the code under review, against a doc-only
            # directory -- so calling it a limit reassures the operator with
            # the larger of the two access grants.
            if confinement_mechanism() is None:
                # The note used to assert confinement unconditionally, on a
                # host that may have no mechanism to provide it. Writing the
                # entry is still right (`--allow-unsandboxed-friend` runs it,
                # and installing bubblewrap fixes it), but the roster must
                # not describe a sandbox that is absent and a run dispatch
                # will refuse.
                notes.append(
                    f"{cli}: {reason}, and no OS sandbox is available here, "
                    f"so it runs at {entry['scope']} scope only with "
                    "--allow-unsandboxed-friend."
                )
            else:
                notes.append(
                    f"{cli}: {reason}, so it runs under OS confinement "
                    f"and runs at {entry['scope']} scope."
                )
        if adapter.effort_kind == "unverified":
            notes.append(
                f"{cli}: effort cannot be verified -- its effort flag accepts "
                "any value silently, so a --preset makes no promise for it."
            )
        elif adapter.effort_kind == "reported":
            notes.append(
                f"{cli}: its effort flag accepts unknown values with a warning, so "
                "afriend checks the level it reports having run at after each run."
            )
        entries.append(entry)

    if len(entries) < 2:
        notes.append(
            "Only one friend was found. Cross-examination needs at least two "
            "independent friends; with one, a run is a single opinion."
        )

    return render(entries, notes), len(entries)


@contextmanager
def _staged_roster(target: Path, contents: str) -> Iterator[Path]:
    """Durably stage a roster beside its target without making it visible yet."""
    temporary: Path | None = None
    descriptor: int | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f".{target.name}.", suffix=".tmp", dir=target.parent
        )
        temporary = Path(temporary_name)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            descriptor = None
            handle.write(contents)
            handle.flush()
            os.fsync(handle.fileno())
        yield temporary
    except OSError as exc:
        raise UsageError(f"{target}: cannot stage roster: {exc}") from exc
    finally:
        if descriptor is not None:
            with suppress(OSError):
                os.close(descriptor)
        if temporary is not None:
            with suppress(OSError):
                temporary.unlink(missing_ok=True)


def _fsync_directory(directory: Path) -> None:
    descriptor: int | None = None
    try:
        descriptor = os.open(directory, os.O_RDONLY)
        os.fsync(descriptor)
    except OSError:
        pass
    finally:
        if descriptor is not None:
            with suppress(OSError):
                os.close(descriptor)


def _prospective_provider_policy(
    policy: providerconfig.ProviderPolicy,
    *,
    enabled: set[str],
    disabled: set[str],
    ollama_model: str | None,
) -> providerconfig.ProviderPolicy:
    """Apply only guided selections in memory before deciding a roster exists."""
    settings = dict(policy.providers)
    for name in enabled:
        settings[name] = providerconfig.ProviderSetting(True, policy.setting(name).model)
    for name in disabled:
        settings[name] = providerconfig.ProviderSetting(False, policy.setting(name).model)
    if ollama_model is not None:
        settings["ollama"] = providerconfig.ProviderSetting(True, ollama_model)
    return providerconfig.ProviderPolicy(settings)


@dataclass(frozen=True)
class _GuidedPlan:
    default_profile: str | None
    review_context_changes: dict[str, Any]
    enabled: set[str]
    disabled: set[str]
    ollama_model: str | None
    provider_changes: dict[str, dict[str, object]]
    changes: dict[str, object]


def _build_guided_plan(args: argparse.Namespace, known: set[str]) -> _GuidedPlan:
    default_profile = getattr(args, "default_profile", None)
    review_context_changes = {
        name: value
        for name, value in {
            "enabled": getattr(args, "review_context_enabled", None),
            "sources": getattr(args, "review_context_sources", None),
            "automatic_combine": getattr(args, "review_context_automatic_combine", None),
            "ambiguity": getattr(args, "review_context_ambiguity", None),
        }.items()
        if value is not None
    }
    enabled = set(getattr(args, "enable_provider", []))
    disabled = set(getattr(args, "disable_provider", []))
    ollama_model = getattr(args, "ollama_model", None)

    session = (
        sessionconfig.load() if default_profile is not None or review_context_changes else None
    )
    if default_profile is not None:
        assert session is not None
        if reviewprofiles.resolve(default_profile, session.profiles) is None:
            known_profiles = [*reviewprofiles.names(), *sorted(session.profiles)]
            raise UsageError(
                f"default profile must be one of {known_profiles}; got {default_profile!r}"
            )
    if review_context_changes:
        assert session is not None
        sessionconfig._validate_review_context(
            sessionconfig.config_path(),
            {
                "enabled": session.review_context.enabled,
                "sources": session.review_context.sources,
                "automatic_combine": session.review_context.automatic_combine,
                "ambiguity": session.review_context.ambiguity,
                **review_context_changes,
            },
        )
    for name in sorted(enabled | disabled):
        if name not in known:
            raise UsageError(f"provider must be one of {sorted(known)}; got {name!r}")
    conflict = enabled & disabled
    if conflict:
        raise UsageError(f"provider cannot be both enable and disable: {sorted(conflict)}")
    if ollama_model is not None:
        if "ollama" not in enabled:
            raise UsageError("--ollama-model requires --enable-provider ollama")
        # Validate before any configuration write, using the provider config's
        # established model contract rather than accepting a guided-only form.
        providerconfig._validate_model(
            providerconfig.config_path(), "providers.ollama.model", ollama_model
        )

    provider_changes: dict[str, dict[str, object]] = {}
    for name in sorted(enabled):
        provider_changes[name] = {"enabled": True}
    for name in sorted(disabled):
        provider_changes[name] = {"enabled": False}
    if ollama_model is not None:
        provider_changes["ollama"]["model"] = ollama_model
    changes: dict[str, object] = {}
    if default_profile is not None:
        changes["session"] = {"default_profile": default_profile}
    if review_context_changes:
        changes["review_context"] = review_context_changes
    if provider_changes:
        changes["providers"] = provider_changes
    return _GuidedPlan(
        default_profile=default_profile,
        review_context_changes=review_context_changes,
        enabled=enabled,
        disabled=disabled,
        ollama_model=ollama_model,
        provider_changes=provider_changes,
        changes=changes,
    )


def _apply_guided_changes(
    args: argparse.Namespace,
    registry: dict[str, Adapter],
    known: set[str],
    plan: _GuidedPlan,
    target: Path,
    prospective_policy: providerconfig.ProviderPolicy,
) -> None:
    # Discovery happens first: an empty or otherwise invalid roster is a
    # refusal before any preference document can be changed.
    roster_contents, _ = _render_roster(
        args,
        registry=registry,
        policy=prospective_policy,
    )
    with _staged_roster(target, roster_contents) as staged:
        # Parse every configuration document needed by this transaction
        # before changing either file. A malformed pre-existing config is
        # therefore a safe refusal, never a reason to apply only the
        # earlier half.
        if plan.default_profile is not None or plan.review_context_changes:
            sessionconfig.load(reviewprofiles.names())
        if plan.provider_changes:
            providerconfig.load(known)
        if plan.review_context_changes:
            sessionconfig.set_review_context(**plan.review_context_changes)
        if plan.default_profile is not None:
            sessionconfig.set_default(plan.default_profile, known=reviewprofiles.names())
        for name in sorted(plan.enabled):
            providerconfig.set_enabled(name, True, known=known)
        for name in sorted(plan.disabled):
            providerconfig.set_enabled(name, False, known=known)
        if plan.ollama_model is not None:
            providerconfig.set_model("ollama", plan.ollama_model, known=known)

        # The roster is staged before any setter runs, so discovery or
        # staging failure cannot persist setup. The two existing config
        # APIs atomically replace their individual files, but cannot make
        # a cross-file transaction with this final rename: an OS failure
        # during a later config write or this rename may leave already
        # committed selected settings without a new roster. We do not
        # roll back by overwriting a concurrent user edit.
        try:
            staged.replace(target)
            _fsync_directory(target.parent)
        except OSError as exc:
            raise UsageError(f"{target}: cannot finalize roster: {exc}") from exc


def _build_guided_payload(
    registry: dict[str, Adapter],
    known: set[str],
    plan: _GuidedPlan,
    *,
    applying: bool,
    files_before: dict[Path, bool],
) -> tuple[dict[str, object], list[str], list[str]]:
    policy = providerconfig.load(known)
    current_session = sessionconfig.load()
    profiles: list[dict[str, str]] = []
    for name in sorted({*reviewprofiles.names(), *current_session.profiles}):
        resolved_profile = reviewprofiles.resolve(name, current_session.profiles)
        assert resolved_profile is not None
        profiles.append({"name": name, "mode": resolved_profile.mode})
    host = _guided_host_role()
    providers = _guided_provider_rows(registry, policy)
    payload: dict[str, object] = {
        "schema_version": _GUIDED_SETUP_SCHEMA_VERSION,
        "guided": True,
        "apply": applying,
        "changes": plan.changes,
        "external_tools": "denied",
        "profiles": profiles,
        "host": host,
        "providers": providers,
    }
    created: list[str] = []
    changed: list[str] = []
    if applying:
        for path, existed in files_before.items():
            if path.exists():
                (changed if existed else created).append(str(path))
        payload["created_files"] = sorted(created)
        payload["changed_files"] = sorted(changed)
    return payload, created, changed


def _print_guided_summary(
    payload: dict[str, object],
    plan: _GuidedPlan,
    created: list[str],
    changed: list[str],
) -> None:
    color = termstyle.wants_color(sys.stderr)
    profiles = payload["profiles"]
    host = payload["host"]
    providers = payload["providers"]
    assert isinstance(profiles, list)
    assert isinstance(providers, list)
    phase = "applied" if payload["apply"] else "preview"
    if color:
        print(
            f"{termstyle.heading(f'Guided setup {phase}', enabled=True)}  "
            f"{termstyle.dim(f'(schema v{_GUIDED_SETUP_SCHEMA_VERSION})', enabled=True)}",
            file=sys.stderr,
        )
    else:
        print(f"guided setup {phase}:", file=sys.stderr)
        print(f"  schema version: {_GUIDED_SETUP_SCHEMA_VERSION}", file=sys.stderr)
    profile_text = ", ".join(f"{item['name']} ({item['mode']})" for item in profiles)
    if color:
        print(f"  {termstyle.dim('profiles:', enabled=True)} {profile_text}", file=sys.stderr)
    else:
        print(f"  profiles: {profile_text}", file=sys.stderr)
    if isinstance(host, dict):
        print(
            f"  host: {host['provider']} ({host['role']}; excluded by default; "
            "--include-self adds it as an advisory friend)",
            file=sys.stderr,
        )
    if color:
        print(f"  {termstyle.dim('providers:', enabled=True)}", file=sys.stderr)
        for row in providers:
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
            meta = termstyle.dim(
                f"enabled={row['enabled']}  discovered={row['discovered']}", enabled=True
            )
            print(f"    {icon} {name} {badge}  {meta}", file=sys.stderr)
    else:
        print("  providers:", file=sys.stderr)
        for row in providers:
            print(
                f"    {row['name']}: {row['readiness']} "
                f"(enabled={row['enabled']}; discovered={row['discovered']})",
                file=sys.stderr,
            )
    if plan.default_profile is not None:
        if color:
            print(
                f"  {termstyle.dim('default profile:', enabled=True)} "
                f"{termstyle.paint(plan.default_profile, termstyle.BLUE, enabled=True, bold=True)}",
                file=sys.stderr,
            )
        else:
            print(f"  default profile: {plan.default_profile}", file=sys.stderr)
    for key, label in (
        ("enabled", "review context enabled"),
        ("sources", "review context sources"),
        ("automatic_combine", "review context automatic combine"),
        ("ambiguity", "review context ambiguity"),
    ):
        if key in plan.review_context_changes:
            print(f"  {label}: {plan.review_context_changes[key]}", file=sys.stderr)
    for name in sorted(plan.enabled):
        print(f"  enable provider: {name}", file=sys.stderr)
    for name in sorted(plan.disabled):
        print(f"  disable provider: {name}", file=sys.stderr)
    if plan.ollama_model is not None:
        print(f"  Ollama model: {plan.ollama_model}", file=sys.stderr)
    if not plan.changes:
        print("  no configuration changes selected", file=sys.stderr)
    print(
        "  external tools remain denied; no external tools were enabled or used",
        file=sys.stderr,
    )
    if not payload["apply"]:
        print(
            "  no files were written; rerun with --apply to persist these changes", file=sys.stderr
        )
    else:
        for output_path in created:
            print(f"  created: {output_path}", file=sys.stderr)
        for output_path in changed:
            print(f"  changed: {output_path}", file=sys.stderr)
        print("  first review: afriend run <artifact>", file=sys.stderr)


def _guided_files_before(plan: _GuidedPlan, target: Path | None) -> dict[Path, bool]:
    files_before: dict[Path, bool] = {}
    if plan.default_profile is not None or plan.review_context_changes:
        session_path = sessionconfig.config_path()
        files_before[session_path] = session_path.exists()
    if plan.provider_changes:
        provider_path = providerconfig.config_path()
        files_before[provider_path] = provider_path.exists()
    if target is not None:
        files_before[target] = target.exists()
    return files_before


def _cmd_interactive_init(args: argparse.Namespace) -> int:
    """Run the interactive guided-setup wizard on a terminal."""
    if getattr(args, "json", False):
        raise UsageError("--interactive cannot be combined with --json")
    if not _is_interactive_tty():
        raise UsageError("--interactive requires an interactive terminal (TTY) on stdin")

    registry = load_adapters(ADAPTER_DIR)
    known = set(registry)
    current_policy = providerconfig.load(known)
    current_session = sessionconfig.load()
    provider_rows = _guided_provider_rows(registry, current_policy)

    def preview(wizard_args: argparse.Namespace) -> None:
        plan = _build_guided_plan(wizard_args, known)
        payload, created, changed = _build_guided_payload(
            registry, known, plan, applying=False, files_before={}
        )
        _print_guided_summary(payload, plan, created, changed)

    def apply(wizard_args: argparse.Namespace) -> None:
        plan = _build_guided_plan(wizard_args, known)
        prospective_policy = _prospective_provider_policy(
            current_policy,
            enabled=plan.enabled,
            disabled=plan.disabled,
            ollama_model=plan.ollama_model,
        )
        target = _roster_target(wizard_args)
        files_before = _guided_files_before(plan, target)
        _apply_guided_changes(wizard_args, registry, known, plan, target, prospective_policy)
        payload, created, changed = _build_guided_payload(
            registry, known, plan, applying=True, files_before=files_before
        )
        _print_guided_summary(payload, plan, created, changed)

    hooks = init_wizard.WizardHooks(
        known=known,
        provider_rows=provider_rows,
        current_policy=current_policy,
        current_session=current_session,
        preview=preview,
        apply=apply,
    )
    return init_wizard.run_init_wizard(args, hooks, is_tty=_is_interactive_tty)


def _cmd_guided_init(args: argparse.Namespace) -> int:
    """Preview or persist only explicitly selected, local setup defaults."""
    registry = load_adapters(ADAPTER_DIR)
    known = set(registry)
    plan = _build_guided_plan(args, known)

    current_policy = providerconfig.load(known)
    prospective_policy = _prospective_provider_policy(
        current_policy,
        enabled=plan.enabled,
        disabled=plan.disabled,
        ollama_model=plan.ollama_model,
    )

    applying = bool(getattr(args, "apply", False))
    target = _roster_target(args) if applying else None
    files_before = _guided_files_before(plan, target)

    if applying:
        assert target is not None
        _apply_guided_changes(args, registry, known, plan, target, prospective_policy)

    payload, created, changed = _build_guided_payload(
        registry,
        known,
        plan,
        applying=applying,
        files_before=files_before,
    )
    if getattr(args, "json", False):
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 0

    _print_guided_summary(payload, plan, created, changed)
    return 0


def _guided_host_role() -> dict[str, object] | None:
    """Describe host advisory status without discovering or running a provider."""
    host = detect_host(os.environ)
    if host is None:
        return None
    return {
        "provider": host,
        "role": "host-provider",
        "advisory": False,
        "independent": False,
        "default": "excluded",
    }


def _guided_provider_rows(
    registry: dict[str, Adapter], policy: providerconfig.ProviderPolicy
) -> list[dict[str, object]]:
    """Give setup static discovery details without spawning or probing providers."""
    rows: list[dict[str, object]] = []
    for name, adapter in sorted(registry.items()):
        setting = policy.setting(name)
        discovered = bool(adapter.binary and execresolve.safe_which(adapter.binary))
        if not setting.enabled:
            readiness = "disabled"
        elif adapter.transport == "http":
            readiness = "not-probed"
        else:
            readiness = "available" if discovered else "unavailable"
        rows.append(
            {
                "name": name,
                "enabled": setting.enabled,
                "model": setting.model,
                "transport": adapter.transport,
                "discovered": discovered,
                "readiness": readiness,
            }
        )
    return rows
