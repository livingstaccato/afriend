"""`afriend doctor`: report which friends are usable and what each can
actually enforce.

Split out of cli.py.
"""

import argparse
import contextlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
from typing import Any

from .. import (
    execresolve,
    filelock,
    grants,
    guarantees,
    http_transport,
    netpolicy,
    providerconfig,
    rosterfile,
    sandbox,
    skillsync,
    telemetry,
    tokenbudget,
    worktreeledger,
)
from ..adapters import Adapter, Capability, FriendSpec, build_argv, load_adapters
from ..authority import AuthorityPolicy, enforce
from ..chat.common import NOTICE_HOSTS
from ..claimschema import schema_path
from ..cliargs import build_parser
from ..errors import AfError
from ..hostonly import host_would_be_ready
from ..paths import ADAPTER_DIR
from ..readiness import (
    FriendReadiness,
    ReadinessState,
    assess_all,
    detect_host,
    effective_host_inclusion,
)
from ..runstore import default_root
from . import doctorprobe
from .friends import roster_for_run
from .runmeta import _resolve_fresh_profile

_DECLARATION_ONLY_STATES = frozenset({ReadinessState.DISABLED, ReadinessState.HOST_EXCLUDED})


def _compact_status(row: FriendReadiness, adapter: Adapter) -> str:
    if row.ready or row.state is ReadinessState.REACHABLE_UNCONFIGURED:
        return "found"
    if row.state is ReadinessState.UNAVAILABLE:
        return "unreachable" if adapter.transport == "http" else "missing"
    return row.state.value


def _is_run_locked(entry: Path) -> bool:
    """Return True if a run directory holds an active exclusive lock."""
    lock_path = entry / ".lock"
    if lock_path.is_symlink():
        return True
    if not lock_path.exists():
        return False
    try:
        handle = lock_path.open("rb")
    except OSError:
        return True
    try:
        filelock.lock_exclusive(handle.fileno(), blocking=False)
    except (BlockingIOError, OSError):
        return True
    else:
        with contextlib.suppress(OSError):
            filelock.unlock(handle.fileno())
        return False
    finally:
        handle.close()


def _release_worktrees(entry: Path, root: Path, residue: list[str]) -> bool:
    """Unregister every worktree `entry` recorded; True if none remains."""
    left = worktreeledger.release(worktreeledger.read(entry, root))
    residue.extend(f"{entry.name}: {item}" for item in left)
    return not left


def _gc(root: Path, residue: list[str] | None = None) -> tuple[int, list[str]]:
    """Remove worktrees and run directories left by abandoned runs.

    A run directory is abandoned when it holds no report.md -- every path
    out of cmd_run writes one, including the orchestrator halt and every
    failure mode, so its absence means the process died before finishing.
    A halted run therefore survives GC, which is the point: it is waiting
    for a RESPONSE.json, not abandoned.

    Worktrees are unregistered in their *source* repository first (see
    worktreeledger), so `git worktree list` stops naming them; deleting
    the directory alone left that registration behind. A run whose
    worktrees git would not release is kept, and named in `residue`, so a
    later GC can retry instead of losing the only record of where they are.

    A finished run keeps its report and record, but the worktrees it kept
    with --keep are released and its isolation directory removed: that is
    the cleanup rounds.py defers to this command.
    """
    removed: list[str] = []
    residue = [] if residue is None else residue
    if not root.is_dir():
        return 0, removed
    for entry in sorted(root.iterdir()):
        if entry.is_symlink() or not entry.is_dir() or not entry.name.startswith("run-"):
            continue
        if _is_run_locked(entry):
            continue
        released = _release_worktrees(entry, root, residue)
        if (entry / "report.md").is_file():
            if released:
                _drop_kept_isolation(entry)
            continue
        if not released:
            continue
        try:
            shutil.rmtree(entry)
        except OSError:
            continue
        removed.append(entry.name)
    return len(removed), removed


def _drop_kept_isolation(entry: Path) -> None:
    """Remove a finished run's kept isolation directory and its ledger."""
    isolation_dir = entry / "isolation"
    with contextlib.suppress(OSError):
        if isolation_dir.is_dir() and not isolation_dir.is_symlink():
            shutil.rmtree(isolation_dir)
        (entry / worktreeledger.LEDGER_NAME).unlink(missing_ok=True)


def _row(
    name: str,
    assessed: FriendReadiness,
    adapter: Adapter,
    cap: Capability,
    authority_policy: AuthorityPolicy,
) -> dict[str, Any]:
    return {
        "name": name,
        "status": _compact_status(assessed, adapter),
        "state": assessed.state.value,
        "reason": assessed.reason,
        "schema": cap.schema,
        "readonly": cap.readonly,
        "effort": cap.effort,
        **guarantees.declared(adapter),
        "external_tools": cap.external_tools,
        # The standing grant a plain run would carry, and where it is set.
        "external_tool_grant": authority_policy.grant_source(name),
        "where": assessed.where,
        "model": assessed.model,
        "auth_classifiable": adapter.auth.declared(),
    }


def _rows(
    registry: dict[str, Adapter],
    readiness: dict[str, FriendReadiness],
    tmp: Path,
    authority_policy: AuthorityPolicy,
) -> list[dict[str, Any]]:
    prompt_file = tmp / "prompt.txt"
    prompt_file.write_text("", encoding="utf-8")
    schema_file = schema_path(tmp)
    rows = []
    for name, adapter in sorted(registry.items()):
        assessed = readiness[name]
        if assessed.state in _DECLARATION_ONLY_STATES:
            # Readiness deliberately decides selection exclusions before
            # authority and availability. Preserve that decision:
            # constructing argv here would both contradict the state and
            # crash on an uncontrolled adapter. With no invocation there is
            # no enforced decision, so report the conservative declaration.
            cap = Capability(
                False,
                False,
                adapter.effort_kind,
                external_tools=adapter.external_tools,
                external_tool_sources=adapter.external_tool_sources,
                deny_external_tools_argv=adapter.deny_external_tools_argv,
            )
            rows.append(_row(name, assessed, adapter, cap, authority_policy))
            continue
        if assessed.state is ReadinessState.POLICY_BLOCKED:
            cap = Capability(False, False, adapter.effort_kind)
            rows.append(_row(name, assessed, adapter, cap, authority_policy))
            continue
        if adapter.transport == "http":
            # Capability comes from the same source real dispatch uses;
            # readiness was already assessed once before this projection.
            cap = http_transport.capability_for(
                adapter, enforce(adapter, authority_policy.for_provider(name))
            )
            rows.append(_row(name, assessed, adapter, cap, authority_policy))
            continue
        # capability is always what build_argv reports for a repo-scoped
        # probe spec, never re-derived by hand -- the same rule real
        # dispatch follows. doctor's whole point is to tell the operator
        # what a friend would actually receive.
        probe = FriendSpec(
            name=f"doctor-{name}",
            cli=name,
            lens="doctor",
            model=None,
            effort=None,
            scope="repo",
            timeout=1,
        )
        _, _, cap = build_argv(
            adapter, probe, prompt_file, schema_file, authority_policy.for_provider(name)
        )
        rows.append(_row(name, assessed, adapter, cap, authority_policy))
    return rows


def _network(policy: providerconfig.ProviderPolicy) -> dict[str, Any]:
    """How an OS-confined friend's egress would be filtered here, and the
    ports configured for it (`run --allow-port` adds more per run)."""
    return {
        "egress": netpolicy.egress_for(sandbox.detect()),
        # What the Linux launcher's seccomp filter does to non-TCP sockets of
        # a friend whose resolver can use TCP; null off bwrap.
        "non_tcp": netpolicy.non_tcp_for(sandbox.detect()),
        "base_ports": list(netpolicy.BASE_PORTS),
        "default_ports": list(policy.default_ports),
        "provider_ports": {
            name: list(setting.ports)
            for name, setting in sorted(policy.providers.items())
            if setting.ports
        },
    }


def _roster_blocks_host_only(host: str | None) -> str | None:
    """Why a run would NOT take the host-only fallback doctor would report.

    `run` reads the trusted user-level roster file on its own, and a roster
    is a deliberate selection: it falls back to the host's provider only when
    it names that provider. Reporting a fallback the configured roster will
    not use is a promise `run` then breaks with exit 3.
    """
    if host is None:
        return None
    path = rosterfile.discover()
    if path is None:
        return None
    try:
        entries = rosterfile.load(path)
    except (AfError, OSError) as exc:
        return f"the roster file {path} could not be read ({exc}); fix or remove it"
    if any(entry.get("cli") == host for entry in entries):
        return None
    return (
        f"the roster file {path} names no {host} entry, so runs use that roster rather "
        f"than the host's provider; pass --friend {host}:LENS --fresh-host-worker, or edit "
        f"or remove {path}"
    )


def _command_text(profile: str | None, mode: str | None) -> str:
    if profile is None and mode is None:
        return "a plain `afriend run`"
    flags = "".join(
        f" --{name} {value}" for name, value in (("profile", profile), ("mode", mode)) if value
    )
    return f"`afriend run{flags}`"


def _table_policy(
    registry: dict[str, Adapter],
    policy: providerconfig.ProviderPolicy,
    args: argparse.Namespace,
) -> AuthorityPolicy:
    """The standing grants of the run doctor answers for; the default
    profile's when the named one does not resolve, and the user
    configuration's alone when the default profile does not either (a
    malformed session file, or a profile granting a removed provider). The
    run check reports that refusal; the readiness table must still print."""
    profile = getattr(args, "profile", None)
    if profile is not None:
        run_args = _run_args(profile, getattr(args, "mode", None))
        try:
            _resolve_fresh_profile(run_args)
            return grants.effective_policy(run_args, registry, policy)
        except AfError:
            pass
    try:
        return grants.default_run_policy(registry, policy)
    except AfError:
        return AuthorityPolicy(standing_grants=grants.standing_grants(registry, policy, None, ()))


def _run_args(profile: str | None, mode: str | None) -> argparse.Namespace:
    """The parsed `afriend run` invocation doctor answers for."""
    argv = ["run", "doctor-roster-check.md"]
    if profile is not None:
        argv += ["--profile", profile]
    if mode is not None:
        argv += ["--mode", mode]
    return build_parser().parse_args(argv)


def _token_budget(
    args: argparse.Namespace, policy: providerconfig.ProviderPolicy
) -> dict[str, Any]:
    """The token budget the run would carry: flag, profile, then user config."""
    tokenbudget.resolve_run_budget(args, policy)
    caps = dict(getattr(args, "provider_max_tokens", None) or {})
    return {
        "max_tokens": args.max_tokens,
        "source": args.max_tokens_source,
        "provider_caps": caps,
        "summary": tokenbudget.describe_budget(args.max_tokens, args.max_tokens_source, caps),
    }


def _run_check(
    registry: dict[str, Adapter],
    profile: str | None = None,
    mode: str | None = None,
    policy: providerconfig.ProviderPolicy | None = None,
) -> dict[str, Any]:
    """What `afriend run ARTIFACT [--profile NAME] [--mode MODE]` would do
    with its roster here.

    The SAME resolution `run` performs -- the profile (the default one unless
    named) and its mode or the one given, the user-level roster file,
    enable/disable defaults, host exclusion and the host-only fallback,
    standing external-tool grants, and qualification -- stopped before
    anything is dispatched. Doctor's exit status follows it, so doctor cannot
    call a machine usable that `run` would refuse (a roster file naming only
    unavailable providers, beside some other ready one, used to get exit 0
    from doctor and exit 3 from run).
    """
    args = _run_args(profile, mode)
    downgrades: list[str] = []
    try:
        _resolve_fresh_profile(args)
        authority_policy = grants.effective_policy(args, registry)
        resolved, specs = roster_for_run(args, registry, None, downgrades, authority_policy)
    except AfError as exc:
        return {
            "ok": False,
            "exit_code": exc.exit_code,
            "mode": getattr(args, "mode", None),
            "profile": getattr(args, "profile", None),
            "roster_source": None,
            "friends": [],
            "refusal": str(exc),
            "downgrades": downgrades,
            "token_budget": None,
        }
    return {
        "ok": True,
        "exit_code": 0,
        "mode": args.mode,
        "profile": args.profile,
        "roster_source": resolved.source,
        "friends": [spec.name for spec in specs],
        "refusal": None,
        "downgrades": downgrades,
        "token_budget": _token_budget(args, policy or providerconfig.load(registry)),
    }


def survey(args: argparse.Namespace) -> dict[str, Any]:
    """Everything doctor reports, computed once: the detected host, the
    readiness rows, the host-only fallback, network policy and the run check.

    `afriend doctor` prints it and bare `afriend` summarises it, so both read
    one answer. `args` carries the optional `profile` and `mode` the run
    check answers for. No model is called.
    """
    registry = load_adapters(ADAPTER_DIR)
    policy = providerconfig.load(registry)
    # Standing grants only: what the run doctor answers for would carry.
    authority_policy = _table_policy(registry, policy, args)
    host = detect_host(os.environ)
    include_self = effective_host_inclusion(host)
    # Record only executable lookups that readiness actually authorizes.
    # A separate pass would probe disabled and policy-blocked providers.
    discovered: set[str] = set()

    def locate(binary: str) -> str | None:
        path = execresolve.safe_which(binary)
        if path:
            discovered.add(binary)
        return path

    readiness = assess_all(
        registry,
        policy,
        which=locate,
        include_self=include_self,
        authority_policy=authority_policy,
    )
    with tempfile.TemporaryDirectory(prefix="af-doctor-") as tmp_str:
        rows = _rows(registry, readiness, Path(tmp_str), authority_policy)
    usable = sum(row.ready for row in readiness.values())
    # The same host-only rule a run applies: with nothing else ready, a report
    # run still works through a fresh worker of the host's own provider, so
    # doctor must not call that machine unusable -- whichever host it is.
    host_only = (
        host
        if not usable
        and host_would_be_ready(
            registry,
            readiness,
            host,
            policy,
            env=os.environ,
            which=execresolve.safe_which,
            authority_policy=authority_policy,
        )
        else None
    )
    host_only_blocked = _roster_blocks_host_only(host_only)
    if host_only_blocked is not None:
        host_only = None
    return {
        "host": host,
        "friends": rows,
        "chat_hosts": [name for name in NOTICE_HOSTS if name in discovered],
        "usable": usable,
        "host_only_fallback": host_only,
        "host_only_fallback_blocked": host_only_blocked,
        "network": _network(policy),
        "run_check": _run_check(
            registry, getattr(args, "profile", None), getattr(args, "mode", None), policy
        ),
    }


def cmd_doctor(args: argparse.Namespace) -> int:
    found = survey(args)
    rows = found["friends"]
    usable = found["usable"]
    host_only = found["host_only_fallback"]
    host_only_blocked = found["host_only_fallback_blocked"]
    network = found["network"]
    run_check = found["run_check"]
    collected: list[str] = []
    residue: list[str] = []
    if getattr(args, "gc", False):
        root = Path(args.out) if getattr(args, "out", None) else default_root()
        _count, collected = _gc(root, residue)
    # Asks each host harness which afriend skills it loads (`afriend skills`);
    # None when AFRIEND_SKILLS_CHECK=0 or the check itself failed.
    skills_behind = skillsync.check_behind(os.environ)
    # Discovery only. A review must work even when Python lacks SQLite.
    chat_sqlite = all(importlib.util.find_spec(m) is not None for m in ("sqlite3", "_sqlite3"))
    chat_hosts = found.get("chat_hosts", [])
    chat_info: dict[str, object] = {"sqlite_detected": chat_sqlite, "hosts_on_path": chat_hosts}
    if getattr(args, "chat", False):
        from ..chat.diagnostics import display, inspect
        from .chat import _state_home

        # Chat does not depend on what reviews may use, so look for every host,
        # including the ones the survey skipped. This finds files, runs none.
        chat_hosts = [name for name in NOTICE_HOSTS if execresolve.safe_which(name)]
        chat_info["hosts_on_path"] = chat_hosts
        receivers = inspect(_state_home(), chat_hosts)
        chat_info["receivers"] = receivers

    probed: dict[str, Any] | None = None
    if getattr(args, "probe", False):
        probed = doctorprobe.probe(
            profile=getattr(args, "profile", None),
            timeout=getattr(args, "probe_timeout", doctorprobe.DEFAULT_TIMEOUT_S),
            pass_env=list(getattr(args, "pass_env", None) or []),
        )

    telemetry_info = telemetry.status(os.environ)

    if getattr(args, "json", False):
        print(
            json.dumps(
                {
                    "probe": probed,
                    "friends": rows,
                    "collected": collected,
                    "gc_residue": residue,
                    "usable": usable,
                    "host_only_fallback": host_only,
                    "host_only_fallback_blocked": host_only_blocked,
                    "network": network,
                    "run_check": run_check,
                    "skills_behind": skills_behind,
                    "chat": chat_info,
                    "telemetry": telemetry_info,
                },
                indent=2,
                sort_keys=True,
            )
        )
    else:
        for row in rows:
            print(
                f"{row['name']:10} {row['status']:12} state={row['state']} "
                f"schema={row['output_schema']} readonly={row['readonly']} "
                f"effort={row['effort']} usage={row['usage']} "
                f"external_tools={row['external_tools']} "
                f"grant={row['external_tool_grant'] or 'none'} "
                f"where={row['where']} "
                f"model={row['model']} reason={row['reason']}"
            )
        ports = ",".join(str(port) for port in network["base_ports"] + network["default_ports"])
        extra = "".join(
            f" {name}:+{','.join(map(str, value))}"
            for name, value in network["provider_ports"].items()
        )
        non_tcp = f" non_tcp={network['non_tcp']}" if network["non_tcp"] else ""
        print(f"network: egress={network['egress']}{non_tcp} ports={ports}{extra}")
        if chat_sqlite:
            label = "on PATH" if getattr(args, "chat", False) else "found"
            print(
                f"chat: SQLite detected, hosts {label}: {', '.join(chat_hosts) or 'none'}"
                " | inspect with afriend doctor --chat"
                " | check delivery with afriend chat checkin --session ID"
            )
        else:
            print("chat: unavailable (Python SQLite support missing)")
        if getattr(args, "chat", False):
            display(receivers)
        if host_only_blocked is not None:
            print(f"host-only: no fallback: {host_only_blocked}")
        if host_only is not None:
            print(
                f"host-only: {host_only} is the only ready provider and it is the host; "
                f"--mode report runs a fresh {host_only} worker as a recorded downgrade, "
                "and judging modes need another provider or two fresh host workers under "
                "--qualification-policy distinct-sessions"
            )
        where = f"mode {run_check['mode']}, profile {run_check['profile']}"
        command = _command_text(getattr(args, "profile", None), getattr(args, "mode", None))
        if run_check["ok"]:
            source = run_check["roster_source"] or "discovery"
            print(
                f"run: {command} here would dispatch "
                f"{', '.join(run_check['friends'])} ({where}, roster from {source})"
            )
        else:
            print(f"run: {command} here would refuse ({where}): {run_check['refusal']}")
        if run_check.get("token_budget"):
            print(f"budget: {run_check['token_budget']['summary']}")
        print(telemetry.summary_line(os.environ))
        if probed is not None:
            for line in doctorprobe.lines(probed):
                print(line)
        skills_line = skillsync.behind_line(skills_behind or [])
        if skills_line:
            print(skills_line)
        for name in collected:
            print(f"collected abandoned run: {name}", file=sys.stderr)
        for item in residue:
            print(f"worktree not released (kept for a later --gc): {item}", file=sys.stderr)

    # The readiness table is per provider; the exit status is the run's own.
    code = int(run_check["exit_code"])
    if code == 0 and probed is not None and doctorprobe.failed(probed):
        # The run would start, and a friend in it would not answer.
        return 1
    return code
