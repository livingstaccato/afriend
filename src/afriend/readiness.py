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

from . import childenv, execresolve, http_transport, sandbox
from .adapters import Adapter
from .authority import AuthorityPolicy, ExternalToolPolicy, enforce as enforce_authority
from .errors import UsageError
from .procio import _pump_output
from .providerconfig import ProviderPolicy, ProviderSetting
from .workspaceassets import validate_workspace_assets

# Ordered by specificity: real Claude Code sets CLAUDE_CODE_SESSION; oh-my-pi
# sets OMPCODE alongside the compatibility CLAUDECODE=1 marker, so OMPCODE must
# win over bare CLAUDECODE while CLAUDE_CODE_SESSION still identifies Claude
# Code launched inside an omp shell.
HOST_ENV_MARKERS: dict[str, str] = {
    "CLAUDE_CODE_SESSION": "claude",
    "OMPCODE": "omp",
    "CLAUDECODE": "claude",
    "CODEX_SESSION_ID": "codex",
    "CODEX_THREAD_ID": "codex",
    "CODEX_SANDBOX": "codex",
    "CODEX_COMPANION_SESSION_ID": "codex",
    "OPENCODE_SERVER_PASSWORD": "opencode",
}
NO_HTTP_DISCOVERY_ENV = "AF_NO_HTTP_DISCOVERY"
DENY_PROBE_TIMEOUT_S = 2.0
DENY_PROBE_OUTPUT_BYTES = 64 * 1024
# Windows-only: bound for both the taskkill_tree fallback and the final
# process.wait() after a probe timeout. Its own small fixed budget, not
# `timeout_s` (the probe's already-elapsed bound) -- reusing that would let
# the probe's stated total silently double whenever the kill path needed a
# wait of its own.
_PROBE_KILL_TIMEOUT_S = 3.0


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
        process = subprocess.Popen(
            [executable, *adapter.deny_external_tools_probe_argv],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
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
    survivor_suspected = False
    try:
        process.wait(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        timed_out = True
        if sys.platform == "win32":
            # Not a full Job Object -- it is never OS-confined and never a
            # friend dispatch, so that containment is not warranted here.
            # But process.kill() alone reaches only this one process, and
            # `executable` is routinely shutil.which()'s resolved PATHEXT
            # shim (a .cmd/.bat), which spawns the real CLI as a child --
            # exactly the case this port's binary-resolution fix exists for.
            # taskkill_tree reaches that child too; process.kill() stays as
            # a belt-and-braces fallback in case taskkill itself cannot run
            # (a code review found it previously ran unguarded here, unlike
            # its POSIX sibling below, so a PermissionError from an already-
            # gone process could escape assess_all as a raw traceback
            # instead of a plain "policy-blocked" row). Given its own small
            # fixed budget rather than `timeout_s`: this probe's own bound
            # already elapsed to get here, and its stated total should not
            # silently double just because the kill path needed its own wait.
            from . import wingroup

            survivor_suspected = wingroup.taskkill_tree(process.pid, timeout=_PROBE_KILL_TIMEOUT_S)
            with contextlib.suppress(OSError):
                process.kill()
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                process.kill()
        if sys.platform == "win32":
            # Bounded, unlike the plain `process.wait()` this used to share
            # with the POSIX branch: TerminateProcess/taskkill on Windows
            # only initiates termination, and a review found this wait had
            # no timeout at all -- an EDR refusing TerminateProcess on an
            # already-taskkill'd shim would otherwise hang assess_all (and
            # therefore `afriend run`'s whole readiness pass) indefinitely.
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(timeout=_PROBE_KILL_TIMEOUT_S)
            if process.returncode is None:
                survivor_suspected = True
        else:
            # A SIGKILL'd group member cannot decline to die, so this one
            # stays a plain, unbounded wait -- unlike the Windows branch
            # above, there is no rundown-outlives-the-timeout case here to
            # guard against.
            process.wait()
    finally:
        stop.set()
        for pump in pumps:
            pump.join(3.0)
    output = "".join(stdout_chunks + stderr_chunks)
    if timed_out:
        detail = f"deny-argv capability probe timed out after {timeout_s:g}s"
        if survivor_suspected:
            detail += "; the process tree may have survived cleanup"
        result = DenyProbeResult(False, detail)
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


def detect_host(env: Mapping[str, str], *, host_provider: str | None = None) -> str | None:
    if host_provider:
        return host_provider
    for marker, provider in HOST_ENV_MARKERS.items():
        if env.get(marker):
            return provider
    return None


def effective_host_inclusion(host: str | None, requested: bool | None = None) -> bool:
    """Apply the normal run default while preserving an explicit override."""
    return requested if requested is not None else host == "codex"


def can_be_host_provider(provider: object) -> bool:
    """Whether the host-detection contract can identify this real provider.

    Explicit host selection deliberately supports every provider in the
    registry, including providers such as Agy that have no automatic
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
