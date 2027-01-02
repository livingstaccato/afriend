"""Canonical provider readiness assessment for discovery and diagnostics."""

from collections.abc import Callable, Mapping
import contextlib
from dataclasses import dataclass
from enum import StrEnum
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time

from . import childenv, execresolve, hostprocess, http_transport, sandbox
from .adapters import Adapter
from .authority import AuthorityPolicy, ExternalToolPolicy, enforce as enforce_authority
from .errors import UsageError
from .procio import _DRAIN_JOIN_S, _pump_output
from .providerconfig import ProviderPolicy, ProviderSetting
from .workspaceassets import validate_workspace_assets

# Ordered by specificity: real Claude Code sets CLAUDE_CODE_SESSION; oh-my-pi
# sets OMPCODE alongside the compatibility CLAUDECODE=1 marker, so OMPCODE must
# win over bare CLAUDECODE while CLAUDE_CODE_SESSION still identifies Claude
# Code launched inside an omp shell.
#
# Antigravity (agy 1.6.1, measured 2026-12-20 by having its agent run `env`)
# exports ANTIGRAVITY_CONVERSATION_ID and ANTIGRAVITY_TRAJECTORY_ID into every
# command its agent runs; both name an agent conversation, so neither is set
# in a plain IDE terminal. They come late: a harness started *from* an agy
# agent's shell is the nearer host and keeps its own marker. Pi (1.11) sets
# PI_CODING_AGENT for its whole process, so it comes last for the same reason;
# oh-my-pi does not set it. OpenCode (2.6) gives each command its session ID. Kimi Code (2.5.0)
# exports nothing of its own to child commands -- only HOME, PATH, SHELL and
# the like -- so it has no marker; detect_host finds it among the process's
# ancestors instead (hostprocess), after every marker.
HOST_ENV_MARKERS: dict[str, str] = {
    "CLAUDE_CODE_SESSION": "claude",
    "OMPCODE": "omp",
    "CLAUDECODE": "claude",
    "CODEX_SESSION_ID": "codex",
    "CODEX_THREAD_ID": "codex",
    "CODEX_SANDBOX": "codex",
    "CODEX_COMPANION_SESSION_ID": "codex",
    "OPENCODE_SERVER_PASSWORD": "opencode",
    "OPENCODE_SESSION_ID": "opencode",
    "ANTIGRAVITY_CONVERSATION_ID": "agy",
    "ANTIGRAVITY_TRAJECTORY_ID": "agy",
    "PI_CODING_AGENT": "pi",
}
NO_HTTP_DISCOVERY_ENV = "AF_NO_HTTP_DISCOVERY"
# Only a CLI that hangs waits this long. OMP needs 1.3-7s to print its help on
# a busy machine, and a limit it can miss refuses a working friend.
DENY_PROBE_TIMEOUT_S = 15.0
DENY_PROBE_OUTPUT_BYTES = 64 * 1024
# Bound for a killed probe's group to empty (POSIX), and for both the
# taskkill_tree fallback and the final process.wait() (Windows). Its own small fixed budget, not
# `timeout_s` (the probe's already-elapsed bound) -- reusing that would let
# the probe's stated total silently double whenever the kill path needed a
# wait of its own.
_PROBE_KILL_TIMEOUT_S = 3.0
# How long a pump may take to reach EOF once the probe's group is gone. Still
# blocked after that, something outside the group holds the pipe open.
_PROBE_DRAIN_JOIN_S = 1.0
_PROBE_POLL_S = 0.01


@dataclass(frozen=True)
class DenyProbeResult:
    supported: bool
    reason: str


_DENY_PROBE_CACHE: dict[tuple[object, ...], DenyProbeResult] = {}


def _probe_key(adapter: Adapter, executable: str) -> tuple[object, ...]:
    try:
        info = Path(executable).stat()
    except OSError as exc:
        return (adapter.name, executable, "unstatable", type(exc).__name__)
    return (
        adapter.name,
        executable,
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mtime_ns,
        adapter.deny_external_tools_probe_argv,
        adapter.deny_external_tools_probe_markers,
    )


def _bounded_probe_detail(text: str) -> str:
    compact = " ".join(text.split())
    return compact[-240:] if compact else "no diagnostic output"


def _launch_probe(
    argv: list[str], *, env: Mapping[str, str]
) -> tuple["subprocess.Popen[bytes]", int | None]:
    """Start the probe in its own POSIX session, or suspended in a Windows Job Object."""
    if sys.platform != "win32":
        process = subprocess.Popen(
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            env=env,
        )
        return process, None
    from . import wingroup

    process = subprocess.Popen(
        argv,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP | wingroup.CREATE_SUSPENDED,
        env=env,
    )
    job: int | None = None
    try:
        # Mirrors spawn.run_process: assign before resume so nothing the
        # probe (often a .cmd shim) spawns can start outside the job.
        try:
            job = wingroup.create_job()
            wingroup.assign(job, process.pid)
        except OSError:
            if job is not None:
                wingroup.close(job)
            job = None
        wingroup.resume(process.pid)
    except BaseException:
        _sweep_probe(process, job)
        for stream in (process.stdout, process.stderr):
            if stream is not None:
                stream.close()
        raise
    return process, job


def _await_probe(process: "subprocess.Popen[bytes]", timeout_s: float) -> bool:
    """Wait for the probe to exit; True if it timed out.

    On POSIX the direct child stays an unreaped zombie (see
    `spawn._child_exited`) so its pid -- the group id -- cannot be recycled
    before `_sweep_probe` signals the group.
    """
    if sys.platform == "win32":
        try:
            process.wait(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            return True
        return False
    from .spawn import _child_exited

    deadline = time.monotonic() + timeout_s
    while not _child_exited(process):
        if time.monotonic() >= deadline:
            return True
        time.sleep(_PROBE_POLL_S)
    return False


def _sweep_probe(process: "subprocess.Popen[bytes]", job: int | None) -> bool:
    """Kill whatever is left of the probe's group/tree; True if a survivor is suspected.

    A help/version probe has nothing to flush, so POSIX goes straight to
    SIGKILL rather than `_terminate_group`'s 10s SIGTERM grace.
    """
    if sys.platform == "win32":
        from . import wingroup

        if job is not None:
            survivor = wingroup.terminate(job, grace_seconds=_PROBE_KILL_TIMEOUT_S)
            wingroup.close(job)
        else:
            # Job setup failed: the weaker documented fallback. A tree whose
            # root already exited cannot be found by taskkill /T.
            survivor = wingroup.taskkill_tree(process.pid, timeout=_PROBE_KILL_TIMEOUT_S)
        with contextlib.suppress(OSError):
            process.kill()
        # Bounded: TerminateProcess only initiates termination, and an EDR
        # refusing it must not hang assess_all.
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.wait(timeout=_PROBE_KILL_TIMEOUT_S)
        return survivor or process.returncode is None
    from . import procgroup

    pgid = process.pid
    outcome = procgroup._signal_group(pgid, signal.SIGKILL)
    if outcome == procgroup.GONE:
        return procgroup._reap_direct_child(process)
    if outcome == procgroup.DENIED:
        # Not proof of a survivor: macOS refuses to signal a group whose last
        # member is still exiting, as a helper `claude --help` starts often
        # is. Fall through and see whether the group empties.
        procgroup._reap_direct_child(process)
    procgroup._reap_after_signal(process, pgid, _PROBE_KILL_TIMEOUT_S)
    still_alive = procgroup._group_alive(pgid)
    return procgroup._reap_direct_child(process) or still_alive


def _drain_probe_pumps(pumps: list[threading.Thread], stop: threading.Event) -> bool:
    """Join the output pumps; False if one is still blocked after the sweep."""
    for pump in pumps:
        pump.join(_PROBE_DRAIN_JOIN_S)
    drained = not any(pump.is_alive() for pump in pumps)
    stop.set()
    for pump in pumps:
        pump.join(_PROBE_DRAIN_JOIN_S + _DRAIN_JOIN_S)
    return drained


def probe_deny_argv(
    adapter: Adapter, executable: str, *, timeout_s: float = DENY_PROBE_TIMEOUT_S
) -> DenyProbeResult:
    """Verify deny flags with a bounded, declarative help/version invocation."""
    key = _probe_key(adapter, executable)
    cached = _DENY_PROBE_CACHE.get(key)
    if cached is not None:
        return cached
    if not adapter.deny_external_tools_probe_argv or not adapter.deny_external_tools_probe_markers:
        result = DenyProbeResult(False, "deny-argv capability probe is not declared")
        _DENY_PROBE_CACHE[key] = result
        return result
    try:
        process, job = _launch_probe(
            [executable, *adapter.deny_external_tools_probe_argv],
            env=childenv.build(adapter.env_pass),
        )
    except OSError as exc:
        result = DenyProbeResult(False, f"deny-argv capability probe could not start: {exc}")
        _DENY_PROBE_CACHE[key] = result
        return result
    assert process.stdout is not None and process.stderr is not None
    stop = threading.Event()
    overflow = threading.Event()
    stdout_chunks: list[str] = []
    stderr_chunks: list[str] = []
    pumps = [
        threading.Thread(
            target=_pump_output,
            args=(stream, chunks, stop, DENY_PROBE_OUTPUT_BYTES // 2, overflow),
            daemon=True,
        )
        for stream, chunks in (
            (process.stdout, stdout_chunks),
            (process.stderr, stderr_chunks),
        )
    ]
    for pump in pumps:
        pump.start()
    timed_out = False
    survivor_suspected = True
    drained = False
    try:
        timed_out = _await_probe(process, timeout_s)
    finally:
        # Always, not only on timeout: a provider that exits 0 can leave an
        # updater or MCP helper alive in its group, and reporting it ready
        # while that descendant runs on is the leak this sweep closes.
        survivor_suspected = _sweep_probe(process, job)
        drained = _drain_probe_pumps(pumps, stop)
    output = "".join(stdout_chunks + stderr_chunks)
    if timed_out:
        detail = f"deny-argv capability probe timed out after {timeout_s:g}s"
        if survivor_suspected or not drained:
            detail += "; the process tree may have survived cleanup"
        result = DenyProbeResult(False, detail)
    elif survivor_suspected or not drained:
        # A pump still blocked after the sweep means something outside the
        # group (a setsid() escapee) holds the probe's pipe open.
        where = "outside its process group" if not drained else "after cleanup"
        result = DenyProbeResult(
            False,
            f"deny-argv capability probe left a descendant running {where}; "
            "refusing to report the provider ready",
        )
    elif overflow.is_set():
        result = DenyProbeResult(False, "deny-argv capability probe output exceeded 65536 bytes")
    elif process.returncode != 0:
        result = DenyProbeResult(
            False,
            f"deny-argv capability probe exited {process.returncode}: {_bounded_probe_detail(output)}",
        )
    else:
        missing = [
            marker for marker in adapter.deny_external_tools_probe_markers if marker not in output
        ]
        result = (
            DenyProbeResult(False, f"deny-argv capability probe omitted marker {missing[0]!r}")
            if missing
            else DenyProbeResult(True, "deny-argv capability verified")
        )
    _DENY_PROBE_CACHE[key] = result
    return result


class ReadinessState(StrEnum):
    READY = "ready"
    REACHABLE_UNCONFIGURED = "reachable-unconfigured"
    UNAVAILABLE = "unavailable"
    DISABLED = "disabled"
    HOST_EXCLUDED = "host-excluded"
    POLICY_BLOCKED = "policy-blocked"


@dataclass(frozen=True)
class FriendReadiness:
    provider: str
    state: ReadinessState
    reason: str
    where: str
    model: str | None

    @property
    def ready(self) -> bool:
        return self.state is ReadinessState.READY


def detect_host(
    env: Mapping[str, str],
    *,
    host_provider: str | None = None,
    ancestry: Callable[[], str | None] | None = None,
) -> str | None:
    """The host harness: `--host-provider`, else an environment marker, else
    a marker-less host found among this process's ancestors (hostprocess).

    `ancestry` defaults to the real process chain only when `env` IS the live
    environment; a caller passing any other mapping is asking about that
    mapping alone, and the chain of the process answering would not match it.
    """
    if host_provider:
        return host_provider
    for marker, provider in HOST_ENV_MARKERS.items():
        if env.get(marker):
            return provider
    if ancestry is None and env is os.environ:
        ancestry = hostprocess.detect
    return ancestry() if ancestry is not None else None


def effective_host_inclusion(host: str | None, requested: bool | None = None) -> bool:
    """Apply the normal run default while preserving an explicit override.

    One rule for every host: the invoking harness is excluded from its own
    roster unless `--include-self` asks for it as an advisory friend. No host
    is special -- Codex used to be included by default and every other host
    excluded, which made afriend behave differently depending on which agent
    happened to be driving it. `host` stays in the signature so callers keep
    stating whose inclusion they are deciding.
    """
    del host
    return requested is True


def can_be_host_provider(provider: object) -> bool:
    """Whether the host-detection contract can identify this real provider.

    Explicit host selection deliberately supports every provider in the
    registry, including providers such as Kimi that have no automatic
    environment marker. ``fake`` is test-only and cannot be selected through
    the validated ``--host-provider`` path.
    """
    return (
        type(provider) is str
        and bool(provider)
        and provider != "fake"
        and detect_host({}, host_provider=provider) == provider
    )


def _row(
    provider: str,
    state: ReadinessState,
    reason: str,
    where: str,
    model: str | None,
) -> FriendReadiness:
    return FriendReadiness(provider, state, reason, where, model)


def _batch_launcher_refusal(adapter: Adapter, which: Callable[[str], str | None]) -> str | None:
    """Why dispatch would refuse this argv-prompt friend's batch launcher.

    `build_argv` raises that refusal mid-round, where it aborts every peer
    friend already running. Reporting it here keeps doctor honest and lets the
    run preflight refuse before a run directory exists. Only with the real
    resolver: an injected `which` names an imaginary executable.
    """
    if (
        sys.platform != "win32"
        or which is not execresolve.safe_which
        or adapter.prompt_mode == "stdin"
    ):
        return None
    try:
        execresolve.friend_launcher(adapter.name, adapter.binary, prompt_in_argv=True)
    except UsageError as exc:
        return str(exc)
    return None


def _check_provider_selection(
    name: str,
    adapter: Adapter,
    setting: ProviderSetting,
    *,
    declared_where: str,
    environ: Mapping[str, str],
    which: Callable[[str], str | None],
    include_self: bool,
    host: str | None,
) -> FriendReadiness | None:
    if not setting.enabled:
        return _row(
            name,
            ReadinessState.DISABLED,
            "disabled by provider policy",
            declared_where,
            setting.model,
        )
    if adapter.transport == "http" and environ.get(NO_HTTP_DISCOVERY_ENV):
        return _row(
            name,
            ReadinessState.DISABLED,
            f"disabled by {NO_HTTP_DISCOVERY_ENV}",
            adapter.endpoint,
            setting.model,
        )
    if not include_self and name == host:
        where = declared_where
        if adapter.transport != "http" and adapter.binary:
            where = which(adapter.binary) or declared_where
        return _row(
            name,
            ReadinessState.HOST_EXCLUDED,
            "excluded because it is the detected host provider; reversible per"
            " run: --include-self adds it as advisory host review, and an explicit"
            " --friend NAME:LENS with --fresh-host-worker makes it an independent"
            " fresh worker",
            where,
            setting.model,
        )
    return None


def _ready_reason(
    adapter: Adapter,
    confinement_mechanism: Callable[[], str | None],
) -> str:
    reason = "endpoint is reachable" if adapter.transport == "http" else "executable is available"
    if (
        adapter.transport != "http"
        and adapter.needs_os_confinement
        and confinement_mechanism() is None
    ):
        # Still READY: the executable is there, and
        # --allow-unsandboxed-friend runs it. Qualified, not withheld.
        #
        # Two legs, because dispatch has two. It refuses on
        # `not is_self_confining` (dispatch.py's mechanism-is-None
        # branch), NOT on `needs_os_confinement` -- which is also true
        # for a friend that has a working read-only mode AND opted into
        # OS confinement anyway, the combination claude.toml's comment
        # weighs and the loader permits. That friend is not refused: it
        # falls back to its own flags and loses READ protection only.
        # Predicting a refusal for it would be this release's own defect
        # -- one statement, two predicates -- in the row that reports it.
        if adapter.is_self_confining:
            reason += (
                "; it opts into OS confinement and no OS sandbox is available here, so "
                "runs fall back to its own read-only mode without read protection"
            )
        else:
            reason += (
                "; it requires OS confinement and no OS sandbox is available here, so "
                "runs are refused without --allow-unsandboxed-friend"
            )
    return reason


def _assess_single_provider(
    name: str,
    adapter: Adapter,
    setting: ProviderSetting,
    *,
    environ: Mapping[str, str],
    which: Callable[[str], str | None],
    probe_fn: Callable[[str], bool],
    include_self: bool,
    host: str | None,
    enforce: Callable[[Adapter], object] | None,
    authority_policy: AuthorityPolicy | None,
    selection_policy: bool,
    capability_probe: Callable[[Adapter, str], DenyProbeResult] | None,
    confinement_mechanism: Callable[[], str | None],
) -> FriendReadiness:
    declared_where = adapter.endpoint if adapter.transport == "http" else adapter.binary
    if selection_policy:
        selection_row = _check_provider_selection(
            name,
            adapter,
            setting,
            declared_where=declared_where,
            environ=environ,
            which=which,
            include_self=include_self,
            host=host,
        )
        if selection_row is not None:
            return selection_row

    # Authority is decidable from the repository-controlled adapter
    # declaration alone. Refuse before testing an executable or endpoint:
    # a provider the policy forbids must never be contacted as a probe.
    try:
        validate_workspace_assets(
            adapter.workspace_assets,
            transport=adapter.transport,
        )
        if authority_policy is not None:
            enforce_authority(adapter, authority_policy.for_provider(name))
    except UsageError as exc:
        return _row(
            name,
            ReadinessState.POLICY_BLOCKED,
            str(exc),
            declared_where,
            setting.model,
        )

    if adapter.transport == "http":
        endpoint = adapter.endpoint
        if not endpoint or not probe_fn(endpoint):
            return _row(
                name,
                ReadinessState.UNAVAILABLE,
                "endpoint is unreachable",
                endpoint,
                setting.model,
            )
        where = endpoint
    else:
        executable = which(adapter.binary) if adapter.binary else None
        if not executable:
            binary = adapter.binary or name
            return _row(
                name,
                ReadinessState.UNAVAILABLE,
                f"executable {binary!r} was not found",
                "",
                setting.model,
            )
        where = executable
        refusal = _batch_launcher_refusal(adapter, which)
        if refusal is not None:
            return _row(name, ReadinessState.UNAVAILABLE, refusal, where, setting.model)

    if (
        authority_policy is not None
        and authority_policy.for_provider(name) is ExternalToolPolicy.DENY
        and adapter.external_tools == "deny-argv"
    ):
        probe_deny = probe_deny_argv if capability_probe is None else capability_probe
        capability = probe_deny(adapter, where)
        if not capability.supported:
            return _row(
                name,
                ReadinessState.POLICY_BLOCKED,
                capability.reason,
                where,
                setting.model,
            )
    if enforce is not None:
        try:
            enforce(adapter)
        except UsageError as exc:
            return _row(
                name,
                ReadinessState.POLICY_BLOCKED,
                str(exc),
                where,
                setting.model,
            )
    if adapter.transport == "http" and setting.model is None:
        return _row(
            name,
            ReadinessState.REACHABLE_UNCONFIGURED,
            "endpoint is reachable but no model is configured",
            where,
            None,
        )
    reason = _ready_reason(adapter, confinement_mechanism)
    return _row(name, ReadinessState.READY, reason, where, setting.model)


def assess_all(
    registry: Mapping[str, Adapter],
    provider_policy: ProviderPolicy,
    *,
    env: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] = execresolve.safe_which,
    probe: Callable[[str], bool] | None = None,
    include_self: bool = False,
    host_provider: str | None = None,
    enforce: Callable[[Adapter], object] | None = None,
    authority_policy: AuthorityPolicy | None = None,
    selection_policy: bool = True,
    capability_probe: Callable[[Adapter, str], DenyProbeResult] | None = None,
    detect_confinement: Callable[[], str | None] | None = None,
) -> dict[str, FriendReadiness]:
    """Assess providers once, optionally ignoring automatic-selection policy.

    Only ``--friend`` sets ``selection_policy=False``, not a roster file --
    not even one named with ``--roster``. A flag is an instruction from this
    invocation; a file is configuration, and configuration must not be able to
    re-enable a provider the operator disabled on the command line or pull in
    a host they excluded. See
    test_run_end_to_end_roster.test_roster_files_filter_disabled_providers_before_dispatch,
    which pins both halves.

    Explicitly named friends set ``selection_policy=False``: naming a friend
    overrides enabled/host/discovery selection, but never availability,
    configuration, adapter validation, or authority.

    ``detect_confinement`` is its own seam rather than a reuse of ``which``.
    ``which`` answers "is this ADAPTER's binary installed", and every test
    injects one that names a single adapter, so answering the confinement
    question with it would report every mechanism absent on a host that has
    one -- and calling ``sandbox.detect()`` with no argument at all, as this
    did, makes the row depend on the machine running the suite rather than on
    the inputs it was given.
    """
    environ = os.environ if env is None else env
    probe_fn = http_transport.probe if probe is None else probe
    host = detect_host(environ, host_provider=host_provider) if selection_policy else None
    # Readiness had no notion of confinement at all, so a friend dispatch
    # will refuse for want of a sandbox still reported an unqualified
    # "ready" and doctor exited 0 -- an upgrade could turn every run of a
    # working friend into a refusal with the documented readiness check
    # still green.
    #
    # Probed lazily and at most once: a disabled or excluded provider must
    # not cause any probing at all, which is a property the end-to-end
    # doctor tests assert by recording every executable lookup.
    mechanism: str | None = None
    mechanism_probed = False
    detect_fn = sandbox.detect if detect_confinement is None else detect_confinement

    def confinement_mechanism() -> str | None:
        nonlocal mechanism, mechanism_probed
        if not mechanism_probed:
            mechanism = detect_fn()
            mechanism_probed = True
        return mechanism

    return {
        name: _assess_single_provider(
            name,
            adapter,
            provider_policy.setting(name),
            environ=environ,
            which=which,
            probe_fn=probe_fn,
            include_self=include_self,
            host=host,
            enforce=enforce,
            authority_policy=authority_policy,
            selection_policy=selection_policy,
            capability_probe=capability_probe,
            confinement_mechanism=confinement_mechanism,
        )
        for name, adapter in sorted(registry.items())
    }
