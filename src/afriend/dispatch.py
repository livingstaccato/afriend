"""Build argv for one friend and run it.

Split out of cli.py: this is the single place a friend's adapter-derived
argv meets spawn.run_process, and the place capability is trusted rather
than re-derived (see _dispatch's own docstring below).
"""

from collections.abc import Callable, Mapping
import dataclasses
from dataclasses import dataclass, field
import functools
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time

from . import (
    childenv,
    cli_homes as cli_homes,
    cliserver,
    egresshint,
    endpointport,
    execresolve,
    failures,
    http_transport,
    kimihome as kimihome,
    managedruntime as managedruntime,
    netpolicy,
    providerruntime,
    roundcontrols,
    sandbox,
    telemetry,
)
from .adapters import Adapter, Capability, FriendSpec, build_argv, place_extra_args
from .authority import (
    DENY_ALL,
    AuthorityPolicy,
    ExternalToolPolicy,
    enforce,
    enforce_extra_args,
)
from .claimschema import CLAIM_CONTRACT
from .contracts import PayloadContract
from .envelopes import Envelope
from .normalize import NormalizeResult
from .spawn import SpawnResult, _early_failure, run_process
from .trust import check_denied_values, strip_outer_readonly_argv

_DispatchResult = tuple[FriendSpec, Capability, SpawnResult, ExternalToolPolicy]

# The runner's own kill deadline must be strictly greater than a
# friend's configured --timeout, so a CLI with its own internal timeout
# (agy --print-timeout, set by build_argv to exactly `spec.timeout` -- see
# adapters.build_argv) gets the chance to report its own timeout cleanly and
# exit before this runner would otherwise kill it out from under a
# mid-write. Distinct from spawn.GRACE_SECONDS (the much shorter
# SIGTERM->SIGKILL escalation window used once a kill has already begun).
KILL_GRACE_S = 60

# A conservative threshold for warning that a friend's prompt may trigger
# E2BIG ("Argument list too long") when its adapter places the whole prompt
# in one argv element (prompt_mode != "stdin"). Linux caps a single argv
# element near 128KiB; other POSIX platforms this runner may run on (e.g.
# macOS) size the limit differently, so this threshold is deliberately well
# under the tightest of those rather than tuned to any one OS -- the
# downgrade message itself names Linux specifically as the platform this
# figure is verified against. Comfortably under that limit so the downgrade
# is visible before a real dispatch would fail, not only after.
PROMPT_ARGV_WARN_BYTES = 100_000
# Windows caps the whole CreateProcess command line at 32,767 characters, so
# an argv prompt fails there far sooner than on Linux.
PROMPT_ARGV_WARN_CHARS_WINDOWS = 30_000
STDERR_TAIL_CHARS = 200
# The HARD limits, past which an argv prompt cannot be exec'd at all, unlike
# the warning thresholds above (issue #12). Linux caps one argv element at
# MAX_ARG_STRLEN = 32 pages = 131072 bytes, counting its terminating NUL, and
# the kernel returns E2BIG for anything longer whatever the rest of argv
# holds. Windows caps the whole CreateProcess command line at 32,767 UTF-16
# units. Other POSIX systems (macOS) have no per-element cap, only ARG_MAX
# for argv and the environment together, so one element at least that large
# cannot fit either.
LINUX_MAX_ARG_STRLEN = 131_072
WINDOWS_MAX_COMMAND_LINE = 32_767


def argv_size_warning(spec_name: str, adapter: "Adapter", prompt_text: str) -> str | None:
    """The E2BIG warning for a prompt this CLI passes as one argv element.

    Shared because it was written once, in the critique round, under a
    docstring saying every friend prompt passes through it. Judging prompts
    never did -- and they are strictly larger, carrying the claims under
    review and the prior verdicts on top of the same artifact. The round most
    likely to trip the limit was the one round not measured.
    """
    if spec_name.startswith("fake") or adapter.prompt_mode == "stdin":
        return None
    if sys.platform == "win32":
        # CreateProcess counts UTF-16 code units of the serialized command
        # line: a non-BMP character is two, and quoting escapes every `"`.
        # The threshold leaves the rest of the cap for launcher and flags.
        units = len(subprocess.list2cmdline([prompt_text]).encode("utf-16-le")) // 2
        if units <= PROMPT_ARGV_WARN_CHARS_WINDOWS:
            return None
        return (
            f"{spec_name}: prompt is {units} UTF-16 characters and "
            f"{adapter.name} passes it as a single argv element "
            f"(prompt_mode={adapter.prompt_mode!r}); Windows caps the whole "
            "command line at 32,767 characters, so this friend's dispatch may "
            "fail with 'The filename or extension is too long' (WinError 206)."
        )
    prompt_bytes = len(prompt_text.encode("utf-8"))
    if prompt_bytes <= PROMPT_ARGV_WARN_BYTES:
        return None
    return (
        f"{spec_name}: prompt is {prompt_bytes} bytes and "
        f"{adapter.name} passes it as a single argv element "
        f"(prompt_mode={adapter.prompt_mode!r}); Linux commonly "
        "caps a single argument near 128KB (the limit varies by "
        "OS), so this friend's dispatch may fail with 'Argument "
        "list too long' (E2BIG)."
    )


def _hard_argv_overflow(prompt_text: str) -> tuple[int, str, int, str] | None:
    """(size, unit, cap, cap name) when one argv element cannot be exec'd here."""
    if sys.platform == "win32":
        units = len(subprocess.list2cmdline([prompt_text]).encode("utf-16-le")) // 2
        if units < WINDOWS_MAX_COMMAND_LINE:
            return None
        return units, "UTF-16 characters", WINDOWS_MAX_COMMAND_LINE, "the Windows command line"
    size = len(prompt_text.encode("utf-8"))
    if sys.platform.startswith("linux"):
        # strlen + 1 for the NUL is what the kernel compares with the cap.
        if size + 1 <= LINUX_MAX_ARG_STRLEN:
            return None
        return size, "bytes", LINUX_MAX_ARG_STRLEN, "Linux's per-argument cap (MAX_ARG_STRLEN)"
    try:
        arg_max = os.sysconf("SC_ARG_MAX")
    except (AttributeError, OSError, ValueError):
        return None
    if arg_max <= 0 or size + 1 <= arg_max:
        return None
    return size, "bytes", arg_max, "ARG_MAX, the limit on argv and environment together"


def argv_size_refusal(spec_name: str, adapter: "Adapter", prompt_text: str) -> str | None:
    """Why this friend must not be dispatched with this prompt, or None.

    `argv_size_warning` says a prompt MAY be too large; this says it IS. A
    prompt past the platform's hard limit fails at exec every time, in every
    round, and the judging prompts that follow are larger still. The run
    preflight refuses such a friend before a run directory exists, the way
    it refuses an unavailable provider, so `--require-friends` can stop the
    run before the other friends are paid for.

    Passing the prompt as a staged file instead (issue #12's second option)
    was rejected for kimi 2.5.0: its Read tool returns at most 100,000
    characters a call (`[read] maxChars`), so every prompt that needs the
    detour is one the reviewer would have to page through on its own, with
    nothing to show whether it read the instructions and schema at the end.
    """
    if spec_name.startswith("fake") or adapter.prompt_mode == "stdin":
        return None
    overflow = _hard_argv_overflow(prompt_text)
    if overflow is None:
        return None
    size, unit, cap, cap_name = overflow
    return (
        f"{spec_name}: refused before dispatch: its prompt is {size} {unit} and "
        f"{adapter.name} passes it as a single argv element "
        f"(prompt_mode={adapter.prompt_mode!r}), over {cap_name} of {cap} {unit}, "
        "so its launch would fail with 'Argument list too long' (E2BIG) in "
        "every round. Review a smaller artifact, or use a provider whose "
        "adapter reads the prompt on stdin."
    )


# A synthetic capability for the test-only "fake" cli (see _dispatch): it
# never touches adapters.py/build_argv at all, so there is no real
# Capability to surface. Always doc-scope, no schema enforcement, no
# verifiable effort -- reported honestly rather than guessed.
_FAKE_CAPABILITY = Capability(
    schema=False, readonly=False, effort="none", external_tools="not-applicable"
)

# A synthetic capability for a friend whose dispatch raised an unexpected
# exception (see commands.run.cmd_run's _run_one, defined inline in its
# dispatch section) before -- or instead of -- ever reaching a real
# Capability. Same values as _FAKE_CAPABILITY, but a separate name/docstring:
# this one means "unknown, because dispatch never got far enough to know,"
# not "this is the test-only cli."
_UNKNOWN_CAPABILITY = Capability(
    schema=False, readonly=False, effort="none", external_tools="unknown"
)

# Whole-branch re-review, Regression 3: the stderr tail is untrusted text
# (a friend's own stderr) on a path into report.md's friend table that
# report._escape_cell alone does not fully cover -- _escape_cell neutralizes
# only `\`, `|`, and newlines (enough to keep the TABLE STRUCTURE intact),
# not the inline Markdown/HTML constructs (`**bold**`, `[text](url)`,
# `` `code` ``, a raw `<script>`/autolink) that still render as real
# emphasis, a real clickable link, or raw HTML once inside a cell. Milder
# than C2 (the table can't be broken and no finding can be forged or
# hidden), but the same class of hole one file over. Stripped outright
# rather than backslash-escaped: this string is folded into `status` and
# THEN passed through _escape_cell, which itself backslash-escapes `\` --
# escaping here first would double-escape and could reintroduce exactly the
# construct being neutralized; a short diagnostic snippet loses nothing
# essential by simply not containing these characters.
_INLINE_MARKDOWN_STRIP = str.maketrans("", "", "`*_[]<>~")

# Stripping delimiters cannot reach a construct that has none. GFM autolinks
# a bare `scheme://host` and a bare `www.host` with no surrounding syntax at
# all, so the character strip above left an attacker-controlled clickable
# link in the status column while claiming to have neutralized links. A
# friend's stderr is attacker-influenced text: the artifact under review can
# steer what a CLI prints.
#
# Defanged rather than removed, and visibly so. `https: //host` is still
# readable as the diagnostic it belongs to, and is not a link in any
# renderer, because an autolink needs the scheme punctuation contiguous.
# Removing the URL entirely would delete the most useful part of an auth or
# proxy error.
_AUTOLINK_SCHEME_RE = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*)://")
_AUTOLINK_WWW_RE = re.compile(r"(?i)\bwww\.")
_ACTIVE_URI_SCHEME_RE = re.compile(r"(?i)\b(javascript|vbscript|data):")
_ANSI_ESCAPE_RE = re.compile(
    r"(?:\x1b\]|\x9d)[^\x07\x1b\x9c]*(?:\x07|\x1b\\|\x9c)"
    r"|(?:\x1b\[|\x9b)[0-?]*[ -/]*[@-~]"
    r"|\x1b[@-_]",
    re.DOTALL,
)
# CR/LF remain until splitlines chooses the last useful diagnostics; every
# other C0/C1 control becomes inert spacing rather than a terminal action.
_TERMINAL_CONTROL_RE = re.compile(r"[\x00-\x09\x0b\x0c\x0e-\x1f\x7f-\x9f]")
_BIDI_CONTROL_RE = re.compile("[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def _defang_autolinks(text: str) -> str:
    text = _AUTOLINK_SCHEME_RE.sub(r"\1: //", text)
    text = _AUTOLINK_WWW_RE.sub("www .", text)
    return _ACTIVE_URI_SCHEME_RE.sub(r"\1 :", text)


def _strip_terminal_controls(text: str) -> str:
    """Remove ANSI escapes and neutralize remaining C0/C1 terminal controls."""
    return _TERMINAL_CONTROL_RE.sub(" ", _ANSI_ESCAPE_RE.sub("", text))


def sanitize_display(text: str) -> str:
    """Remove terminal and bidirectional controls from bounded display text."""
    return _BIDI_CONTROL_RE.sub("", _strip_terminal_controls(text))


def _exception_outcome(argv: list[str], exc: BaseException) -> SpawnResult:
    """Build a SpawnResult for a friend whose dispatch raised something
    spawn.run_process's own OSError handling did not already turn into a
    clean result -- e.g. a bug in adapter wiring, or an OSError that still
    somehow escaped Popen(). Mirrors spawn._early_failure's shape so
    commands.run.cmd_run's single per-friend result-processing loop needs no
    special case for "this friend never actually ran a process at all."""
    return SpawnResult(
        argv=argv,
        exit_code=None,
        stdout="",
        stderr="",
        duration_s=0.0,
        timed_out=False,
        result=NormalizeResult(None, [str(exc)], False),
        failure_reason=f"unexpected error: {exc}",
        orphans_suspected=False,
    )


def _refused(
    spec: FriendSpec,
    capability: Capability,
    outcome: SpawnResult,
    provider_policy: ExternalToolPolicy,
) -> _DispatchResult:
    """Record a launch the runner refused, then return it as that friend's result.

    No process started, so nothing else will report this friend: without
    this a refused friend is invisible to telemetry until its row is read.
    Both callers refused because the friend could not be confined, so the
    stage is that one. The reason itself is free text and stays out of the
    metric.
    """
    telemetry.record_friend_refused(
        friend=spec.name,
        provider=spec.cli,
        lens=spec.lens,
        stage="confinement",
    )
    return spec, capability, outcome, provider_policy


def _refused_unsandboxed(argv: list[str], spec: FriendSpec, adapter: Adapter) -> SpawnResult:
    """The refusal: this friend cannot confine itself and the OS offers
    no way to confine it.

    Refused as a FAILED FRIEND rather than a raised error, deliberately. One
    unconfinable friend must not end a run that has three usable ones -- the
    same rule every other per-friend problem follows. The security property
    is unchanged either way: the process is never started. The report shows
    it as failed, with the reason and the override.
    """
    return SpawnResult(
        argv=argv,
        exit_code=None,
        stdout="",
        stderr="",
        duration_s=0.0,
        timed_out=False,
        result=NormalizeResult(None, [], False),
        failure_reason=(
            # The refusal is keyed on whether the CLI restrains ITSELF, not
            # on whether it has a read-only mode -- agy declares one and is
            # refused here anyway, because its flags were measured and none
            # of them restricted anything. Saying "no read-only mode" for
            # agy contradicts both `afriend doctor` and report.md on the
            # same host.
            f"refused: {adapter.confinement_reason(subject=adapter.name)}, and no OS sandbox "
            f"({sandbox.SANDBOX_EXEC} on macOS, {sandbox.BWRAP} on Linux) is "
            "available to confine it. An artifact under review is untrusted "
            "text and could tell it to read anything this user can. Install "
            "one, or pass --allow-unsandboxed-friend to accept the risk."
        ),
        orphans_suspected=False,
    )


def _stderr_tail(stderr: str, max_lines: int = 2, max_chars: int = STDERR_TAIL_CHARS) -> str:
    """A short, status-column-sized excerpt of a friend's stderr -- not the
    whole capture, which lives in `round-1/<friend>.err` (see
    commands.run.cmd_run). Takes the LAST non-empty lines: the actionable
    diagnostic (an auth error, a missing env var) is usually near the end of
    a CLI's stderr, after any banner/progress noise, not the first line.
    Inline Markdown/HTML-significant characters are stripped and bare
    autolinks are defanged (see _INLINE_MARKDOWN_STRIP and
    _defang_autolinks above) before the length cap is applied, so
    `max_chars` bounds what a reader actually sees."""
    cleaned = sanitize_display(stderr)
    lines = [ln.strip() for ln in cleaned.splitlines() if ln.strip()]
    tail = " | ".join(lines[-max_lines:])
    tail = _defang_autolinks(tail.translate(_INLINE_MARKDOWN_STRIP))
    if len(tail) > max_chars:
        tail = tail[: max_chars - 1].rstrip() + "…"
    return tail


def failure_summary(reason: str) -> str:
    """Sanitize a failure label while preserving its leading transport classification."""
    sanitized = _stderr_tail(reason, max_chars=max(STDERR_TAIL_CHARS, len(reason)))
    if len(sanitized) <= STDERR_TAIL_CHARS:
        return sanitized
    return sanitized[: STDERR_TAIL_CHARS - 1].rstrip() + "…"


def observe_session_log(
    runtime: providerruntime.ProviderRuntime,
    setup: providerruntime.ConfinedSetup | None,
    stdout: str,
    env: Mapping[str, str],
) -> tuple[str, str | None]:
    """The runtime's session log, and why reading it failed, if it did.

    Observational, read after the friend has answered: a reader that raises
    for any reason -- an unexpected event shape is the known one -- must cost
    the row its usage and reported model, never the answer.
    """
    try:
        return runtime.usage_log(setup, stdout, env), None
    except Exception as exc:
        return "", f"reading this run's session log failed ({type(exc).__name__})"


def _own_deadline(adapter: Adapter | None) -> tuple[str, str]:
    """The CLI's own deadline flag and the message it reports when that
    fires. The fake cli has no adapter, so no deadline of its own."""
    if adapter is None:
        return "", ""
    return adapter.internal_timeout_flag, adapter.internal_timeout_error


def _screen_argv(argv: list[str], adapter: Adapter, mechanism: str | None) -> list[str]:
    """The argv with its outer read-only flag dropped where no OS sandbox
    will bind it, after the denied-value screen."""
    declares_outer_readonly = (
        adapter.sandbox_readonly_workdir
        and adapter.sandbox_confine
        and not adapter.is_self_confining
    )
    if declares_outer_readonly and mechanism is None:
        # Stripped rather than refused here: the refusal in _dispatch is
        # keyed on whether the CLI restrains ITSELF, and this is only about
        # not emitting a flag whose precondition is absent. A friend the
        # operator allowed through with --allow-unsandboxed-friend runs
        # without the weakening flag instead of with it.
        argv = strip_outer_readonly_argv(argv)
    check_denied_values(
        argv,
        allow_outer_readonly=declares_outer_readonly and mechanism is not None,
    )
    return argv


def _confined_policy(
    cwd: Path,
    adapter: Adapter,
    setup: providerruntime.ConfinedSetup,
    child_env: dict[str, str],
    inputs: tuple[str, ...],
    private_root: Path,
    configured_ports: tuple[int, ...],
    server_port: int | None = None,
) -> sandbox.SandboxPolicy:
    """The OS sandbox policy for one confined launch -- the friend's and,
    for an adapter with a `[server]`, its server's: the one port afriend
    chose for that server is admitted for connect, re-allowed on loopback
    for macOS, and listenable there."""
    # The friend's OWN environment decides its proxy port, so this is
    # computed from what it will receive.
    friend_env = {**child_env, **setup.env_overrides}
    server_ports = () if server_port is None else (server_port,)
    return sandbox.policy_for(
        cwd,
        adapter.binary,
        setup.adapter_reads,
        adapter.sandbox_write,
        workdir_writable=not adapter.sandbox_readonly_workdir,
        runtime_read=inputs + setup.extra_reads,
        runtime_write=(str(private_root),),
        net_ports=netpolicy.allowed_ports(friend_env, (*configured_ports, *server_ports)),
        net_loopback_ports=netpolicy.loopback_ports(friend_env, (*configured_ports, *server_ports)),
        net_listen_ports=server_ports,
        net_listen_ephemeral=adapter.sandbox_ephemeral_loopback_listen,
        mask_paths=setup.mask_paths,
        mask_keep=setup.mask_keep,
        # UDP is never kept: a UDP-resolver CLI runs behind the netns proxy,
        # through a proxy it needs no DNS for, or is refused before this
        # (netpolicy.udp_resolver_problem).
        netns_proxy=adapter.sandbox_udp_resolver
        and netpolicy.wants_netns_proxy(adapter.sandbox_https_proxy, friend_env),
    )


# How a friend's network was filtered: egress, TCP ports, port ranges, and
# what happened to non-TCP sockets. All empty for a friend not OS-confined.
_Network = tuple[str | None, tuple[int, ...], tuple[tuple[int, int], ...], str | None]
_NO_NETWORK: _Network = (None, (), (), None)


def _network_of(mechanism: str, policy: sandbox.SandboxPolicy) -> _Network:
    return (
        netpolicy.egress_for(mechanism),
        policy.net_ports,
        policy.net_port_ranges,
        netpolicy.non_tcp_for(
            mechanism, allow_udp=policy.allow_udp, netns_proxy=policy.netns_proxy
        ),
    )


def _execute_and_annotate(
    runtime: providerruntime.ProviderRuntime,
    confined_setup: providerruntime.ConfinedSetup | None,
    server: cliserver.Plan | None,
    placement: "_Placement",
    stdin_text: str | None,
    spec: FriendSpec,
    adapter: Adapter | None,
    argv_spec: FriendSpec,
    cwd: Path,
    child_env: dict[str, str] | None,
    abort_event: threading.Event | None,
    envelope: Envelope | None,
    structured_output: bool,
    contract: PayloadContract,
    authority_policy: AuthorityPolicy,
    *,
    os_confined: bool,
    own_deadline: tuple[str, str],
) -> SpawnResult:
    transport = adapter.transport if adapter is not None else "exec"
    with telemetry.trace_span(
        "afriend.friend.dispatch",
        friend=spec.name,
        provider=spec.cli,
        lens=telemetry.safe_lens(spec.lens),
        model=spec.model,
        transport=transport,
    ) as sp:
        outcome, network = _launch(
            runtime,
            confined_setup,
            server,
            placement,
            stdin_text,
            spec,
            cwd,
            child_env,
            abort_event,
            envelope,
            structured_output,
            contract,
            own_deadline,
        )
        if os_confined and adapter is not None:
            marker = sandbox.access_failure(outcome.stderr, adapter.sandbox_access_failure_stderr)
            if marker is not None:
                outcome = dataclasses.replace(
                    outcome, failure_reason=f"review access failure: {marker}"
                )
        outcome.os_confined = os_confined
        if spec.cli != "fake":
            outcome.dispatched_effort = argv_spec.effort
        _record_network(outcome, network)
        endpoint = (
            endpointport.configured_port(spec.cli, spec.model, os.environ)
            if outcome.failure_reason is not None and network[0] in egresshint.FILTERED_EGRESS
            else None
        )
        egresshint.annotate(outcome, authority_policy.provider_ports(spec.cli), endpoint)
        _record_dispatch_telemetry(
            sp, spec, adapter, outcome, os_confined=os_confined, prompt_file=placement.prompt_file
        )
        return outcome


def _record_dispatch_telemetry(
    sp: object,
    spec: FriendSpec,
    adapter: Adapter | None,
    outcome: SpawnResult,
    *,
    os_confined: bool,
    prompt_file: Path | None = None,
) -> None:
    transport = adapter.transport if adapter is not None else "exec"
    succeeded = outcome.failure_reason is None
    response_bytes = len(outcome.stdout.encode("utf-8", errors="replace"))
    stderr_bytes = len(outcome.stderr.encode("utf-8", errors="replace"))
    # The prompt is the runner's own text; its size is a cost signal, never
    # recorded as content. Read once here, after the friend consumed it.
    prompt_bytes = _prompt_bytes(prompt_file)
    category = telemetry.failure_category(
        failure_reason=outcome.failure_reason,
        timed_out=outcome.timed_out,
        output_truncated=outcome.output_truncated,
        exit_code=outcome.exit_code,
    )
    telemetry.set_span_attrs(
        sp,
        os_confined=os_confined,
        duration_s=round(outcome.duration_s, 3),
        exit_code=outcome.exit_code,
        succeeded=succeeded,
        response_bytes=response_bytes,
        prompt_bytes=prompt_bytes,
        failure_category=category,
    )
    if not succeeded:
        # The span's status is what a backend alerts on; the attributes alone
        # left a failed dispatch stored as a clean span.
        telemetry.mark_span_error(sp, f"dispatch failed ({category}): {spec.name}")
    telemetry.record_friend_dispatch(
        friend=spec.name,
        provider=spec.cli,
        lens=spec.lens,
        model=spec.model,
        transport=transport,
        os_confined=os_confined,
        duration_s=outcome.duration_s,
        exit_code=outcome.exit_code,
        succeeded=succeeded,
        timed_out=outcome.timed_out,
        output_truncated=outcome.output_truncated,
        response_bytes=response_bytes,
        stderr_bytes=stderr_bytes,
        failure_reason=outcome.failure_reason,
        prompt_bytes=prompt_bytes,
    )


def _prompt_bytes(prompt_file: Path | None) -> int | None:
    if prompt_file is None:
        return None
    try:
        return prompt_file.stat().st_size
    except OSError:
        return None


def _record_network(outcome: SpawnResult, network: _Network) -> None:
    (
        outcome.network_egress,
        outcome.allowed_ports,
        outcome.allowed_port_ranges,
        outcome.non_tcp_egress,
    ) = network


def _isolates_external_tools(adapter: Adapter, capability: Capability) -> bool:
    """Whether this launch must run on the runtime's private configuration.

    `isolated-config` is a denial afriend carries out itself, so it has to
    hold whether or not an OS sandbox wraps the launch.
    """
    return adapter.external_tools == "isolated-config" and capability.external_tools == "denied"


def _apply_runtime_setup(
    runtime: providerruntime.ProviderRuntime,
    adapter: Adapter,
    child_env: dict[str, str],
    cwd: Path,
    executable: str | None,
    confined_setup: providerruntime.ConfinedSetup | None,
    *,
    isolate: bool,
) -> providerruntime.ConfinedSetup | None:
    """Apply the runtime's environment, building it first if unconfined.

    Unconfined (--allow-unsandboxed-friend on a host with no sandbox) there
    is no filesystem policy to build, but an isolating runtime's private
    configuration is still what makes the external-tool denial true.
    """
    if isolate and confined_setup is None:
        confined_setup = runtime.prepare_confined(
            adapter,
            child_env,
            cwd,
            executable,
            childenv.private_root_for(cwd),
            isolate_external_tools=True,
        )
    if confined_setup is not None:
        child_env.update(confined_setup.env_overrides)
        for name in confined_setup.env_remove:
            child_env.pop(name, None)
    return confined_setup


def _dispatch_http(
    spec: FriendSpec,
    adapter: Adapter,
    prompt_file: Path,
    schema_file: Path,
    abort_event: threading.Event | None,
    contract: PayloadContract,
    provider_policy: ExternalToolPolicy,
) -> _DispatchResult:
    """No process to spawn, so none of spawn.py's machinery applies -- see
    http_transport's module docstring. It returns the same SpawnResult shape,
    so everything downstream stays transport-agnostic."""
    authority = enforce(adapter, provider_policy)
    with telemetry.trace_span(
        "afriend.friend.dispatch",
        friend=spec.name,
        provider=spec.cli,
        lens=telemetry.safe_lens(spec.lens),
        model=spec.model,
        transport=adapter.transport,
    ) as sp:
        outcome = http_transport.run_request(
            adapter,
            spec,
            prompt_file,
            spec.timeout,
            contract,
            abort_event=abort_event,
            schema_file=schema_file,
        )
        _record_dispatch_telemetry(
            sp, spec, adapter, outcome, os_confined=False, prompt_file=prompt_file
        )
    return (
        spec,
        http_transport.capability_for(adapter, authority),
        outcome,
        provider_policy,
    )


@dataclass
class _Placement:
    """What a launch's argv and network depend on, finished per server port.

    An adapter with a `[server]` gets its port only when the server starts,
    and may get a second or third one if the first was taken (cliserver.
    launch). The sandbox policy names that port, so it -- and both wrapped
    argvs and the recorded network -- are rebuilt for each port rather than
    widened to cover every port tried.
    """

    prompt_file: Path
    argv: list[str] = field(default_factory=list)
    adapter: Adapter | None = None
    mechanism: str | None = None
    policy_for: Callable[[int | None], sandbox.SandboxPolicy] | None = None
    extra_args: list[str] = field(default_factory=list)

    def _wrap(self, argv: list[str], port: int | None, suffix: str) -> tuple[list[str], _Network]:
        if self.policy_for is None or self.mechanism is None:
            return argv, _NO_NETWORK
        policy = self.policy_for(port)
        wrapped = sandbox.wrap(argv, self.mechanism, policy, self.prompt_file.with_suffix(suffix))
        return wrapped, _network_of(self.mechanism, policy)

    def server_argv(self, server: cliserver.Plan, port: int) -> list[str]:
        return self._wrap(server.argv(port), port, ".server.sandbox")[0]

    def friend(self, server: cliserver.Plan | None, port: int | None) -> tuple[list[str], _Network]:
        argv = [*self.argv, *(server.attach(port) if server and port is not None else [])]
        argv, network = self._wrap(argv, port, ".sandbox")
        if self.extra_args and self.adapter is not None:
            argv = place_extra_args(argv, self.adapter, self.extra_args)
        return argv, network


def _launch(
    runtime: providerruntime.ProviderRuntime,
    confined_setup: providerruntime.ConfinedSetup | None,
    server: cliserver.Plan | None,
    placement: "_Placement",
    stdin_text: str | None,
    spec: FriendSpec,
    cwd: Path,
    child_env: dict[str, str] | None,
    abort_event: threading.Event | None,
    envelope: Envelope | None,
    structured_output: bool,
    contract: PayloadContract,
    deadline: tuple[str, str],
) -> tuple[SpawnResult, _Network]:
    """Seed, start the adapter's own server if it has one, run the friend,
    then stop the server and remove what was seeded -- in that order, and
    whatever happened in between. Returns the outcome and the network the
    friend actually ran under (its server's port, if any, included)."""
    cleanup_error: str | None = None
    running: cliserver.RunningServer | cliserver.StartFailure | None = None
    server_leaked = False
    try:
        if confined_setup is not None:
            runtime.seed_before_launch(confined_setup, os.environ)
        running, port = cliserver.launch(
            server,
            functools.partial(placement.server_argv, server) if server else lambda _p: [],
            cwd,
            child_env or {},
            timeout_s=spec.timeout,
            abort_event=abort_event,
        )
        argv, network = placement.friend(server, port)
        if isinstance(running, cliserver.StartFailure):
            outcome = _early_failure(argv, 0.0, running.reason)
            server_leaked = running.leaked
        else:
            outcome = run_process(
                argv,
                stdin_text,
                spec.timeout + KILL_GRACE_S,
                cwd,
                abort_event=abort_event,
                envelope=envelope,
                structured_output=structured_output,
                contract=contract,
                env=child_env,
            )
            # Before cleanup: a confined kimi's session log is in the home that
            # cleanup removes. Observational; the runtime never raises from it.
            outcome.usage_log, outcome.usage_log_error = observe_session_log(
                runtime, confined_setup, outcome.stdout, os.environ
            )
            note = cliserver.exit_note(running) if running is not None else None
            if note is not None and outcome.failure_reason is not None:
                outcome.failure_reason += f"; {note}"
    finally:
        # Before the runtime cleanup: the server reads the private
        # configuration that cleanup removes.
        if isinstance(running, cliserver.RunningServer):
            server_leaked = cliserver.stop(running)
        # Any seeded home holds copied provider keys and tokens, and anything
        # in the sandbox could have copied them anywhere it may write -- which
        # is the whole private root. Removed now, not with the round, so
        # --keep never retains them; a failure is reported, never swallowed.
        if confined_setup is not None:
            cleanup_error = runtime.cleanup_after_launch(confined_setup)
    outcome.orphans_suspected = outcome.orphans_suspected or server_leaked
    outcome = failures.own_deadline(outcome, deadline[0], spec.timeout, deadline[1])
    if cleanup_error is not None:
        outcome = dataclasses.replace(outcome, failure_reason=cleanup_error)
    return outcome, network


def _dispatch(
    spec: FriendSpec,
    cwd: Path,
    registry: dict[str, Adapter],
    fake_cmd: list[str] | None,
    prompt_file: Path,
    schema_file: Path,
    abort_event: threading.Event | None = None,
    contract: PayloadContract = CLAIM_CONTRACT,
    allow_unsandboxed: bool = False,
    extra_args: list[str] | None = None,
    pass_env: tuple[str, ...] = (),
    authority_policy: AuthorityPolicy = DENY_ALL,
) -> _DispatchResult:
    """Build argv for one friend and return its exact adapter-local policy.

    Capability is always the adapter-declared, enforced control for THIS
    call -- never re-derived from the finished argv or requested scope.
    Re-deriving it (e.g. `readonly = spec.scope == "repo"`) would silently
    drift from reality for an adapter like opencode, which has no read-only
    control at all. Codex is the measured inverse: its outer read-only OS
    policy is the enforcement even though its inner command argv is not a
    read-only sandbox. The prompt itself is untrusted document text and must
    never influence this value.

    `abort_event`, if given, is passed straight through to
    spawn.run_process so a signal handler in commands.run.cmd_run can stop
    this friend (and reap its whole process group) without waiting out its
    full --timeout -- see cmd_run's signal handling for why this matters: a
    cancelled run must not leave a metered agent CLI process running
    unbounded.

    The kill deadline handed to run_process is `spec.timeout + KILL_GRACE_S`,
    strictly greater than `spec.timeout` itself. Adapters with
    an internal_timeout_flag (agy) have that CLI's OWN timeout set to
    exactly `spec.timeout` by build_argv (see adapters.build_argv), so the
    two deadlines can never collide: the CLI gets the chance to report its
    own timeout cleanly and exit before this runner would otherwise kill it
    out from under a mid-write.

    `envelope`/`structured_output` come from the adapter (None/False for the
    test-only "fake" cli, which never touches adapters.py at all -- see
    _FAKE_CAPABILITY's own docstring) and are passed straight through to
    spawn.run_process/normalize; see normalize.normalize's docstring.

    `contract` selects which payload kind this friend's output is read as.
    It defaults to claims, so a critique round needs no argument; a
    cross-examination round passes the verdict contract, and the choice
    reaches both transports identically.
    """
    # Arbitrary argv can reverse an adapter's denial flags (for example,
    # re-enable Codex apps or replace Claude's tool/MCP configuration).
    # Guard again at the dispatch boundary so library callers cannot bypass
    # prepare_run's earlier, pre-run-directory refusal.
    enforce_extra_args(authority_policy, extra_args)
    provider_policy = authority_policy.for_provider(spec.cli)
    # None means "inherit", which is what every friend gets unless it is
    # being confined. Initialised before the branches because the fake and
    # http paths never reach the exec branch that sets it.
    child_env: dict[str, str] | None = None
    os_confined = False
    runtime = providerruntime.runtime_for(spec.cli)
    confined_setup: providerruntime.ConfinedSetup | None = None
    server: cliserver.Plan | None = None
    adapter: Adapter | None = None
    argv_spec = spec
    placement = _Placement(prompt_file)
    if spec.cli == "fake":
        # A spec with cli == "fake" only ever comes from
        # cliargs._specs_from_flags, which refuses to build one unless
        # AF_FAKE_FRIEND (and therefore fake_cmd) is set -- see its
        # fake_enabled check. fake_cmd is None here only if that invariant
        # was broken by a caller constructing a FriendSpec directly.
        assert fake_cmd is not None
        # The prompt file is passed so a fake friend can actually READ what
        # it was asked. Most modes ignore it and print a canned payload, but
        # a judging round's fake has to respond to the real claim ids the
        # runner generated -- ids it cannot know in advance. Without this the
        # crossexam path could only be tested against hard-coded ids, which
        # tests the fixture rather than the runner.
        #
        # Passed as a NAMED flag, not a positional: fake_friend.py's other
        # modes already take positional pidfile arguments when a test invokes
        # them directly (see tests/test_spawn.py), and appending a positional
        # here would silently turn the prompt path into one of those.
        argv = [*fake_cmd, spec.lens, f"--prompt={prompt_file}"]
        stdin_text = None
        capability = _FAKE_CAPABILITY
        envelope = None
        structured_output = False
    elif registry[spec.cli].transport == "http":
        argv_spec = roundcontrols.round_spec(spec, registry[spec.cli], contract.name)
        _spec, http_capability, http_outcome, http_policy = _dispatch_http(
            argv_spec,
            registry[spec.cli],
            prompt_file,
            schema_file,
            abort_event,
            contract,
            provider_policy,
        )
        http_outcome.dispatched_effort = argv_spec.effort
        return spec, http_capability, http_outcome, http_policy
    else:
        adapter = registry[spec.cli]
        # A judging round may run at its own effort (roundcontrols). Only
        # argv sees it: `spec`, returned below, keeps the friend's identity.
        argv_spec = roundcontrols.round_spec(spec, adapter, contract.name)
        argv, stdin_text, capability = build_argv(
            adapter, argv_spec, prompt_file, schema_file, provider_policy
        )
        executable = execresolve.safe_which(adapter.binary) if adapter.binary else None
        binary_present = bool(executable)
        # Probed BEFORE the argv is screened, and once. `allow_outer_readonly`
        # used to be computed purely from adapter declarations, so the one
        # route that permits an otherwise-denied `danger-full-access` was
        # granted on exactly the host where the outer policy never engages.
        # The exception is about a policy that BINDS, so the screen has to
        # know whether it will.
        mechanism = sandbox.detect() if binary_present and adapter.needs_os_confinement else None
        argv = _screen_argv(argv, adapter, mechanism)
        envelope = adapter.envelope
        structured_output = adapter.structured_output
        # A friend whose binary is not installed is not sandboxed. Wrapping
        # a command that does not exist confines nothing, and it destroys the
        # diagnosis: spawn.run_process reports "binary not found" from
        # Popen's own FileNotFoundError, but once the argv starts with
        # `sandbox-exec` Popen succeeds and the real error becomes an opaque
        # exit 71 from the wrapper. A missing agent CLI is the single most
        # common setup problem this tool has; its message must not degrade
        # because the friend happened to need confinement.
        # Applies to EVERY exec friend and not only the confined ones. A
        # read-only flag stops a CLI writing files; it does nothing about
        # what it can read out of its own environment, and an artifact that
        # talks a friend into echoing `env` exfiltrates every token the
        # operator exported. Filtering was gated on the same condition as
        # filesystem confinement, so codex, claude and agy -- the three that
        # confine themselves -- inherited the whole environment, and the
        # allowlist 0.1.1 introduced only ever applied to opencode.
        #
        # Verified against all three before the coupling was cut: each
        # authenticates under this allowlist, because their credentials are
        # files under HOME rather than variables.
        child_env = childenv.build(adapter.env_pass, pass_env)
        child_env[childenv.FRIEND_MARK] = "1"
        runtime.prepare_unconfined_env(child_env, os.environ)
        if adapter.server is not None and binary_present:
            # Its own server on a port chosen here, so a sandbox admits that
            # one port; see cliserver. Same environment and policy as the
            # friend, because the server is what runs the model's tools.
            launcher = execresolve.launch_prefix(adapter.binary) or [adapter.binary]
            server = cliserver.plan(adapter.name, launcher, adapter.server)
        # A read-only mode of its own stops a friend WRITING and says
        # nothing about what it may READ, so a self-confining CLI can still
        # open ~/.ssh. `sandbox_confine` is how an adapter opts into OS
        # confinement anyway, once someone has verified that CLI actually
        # runs under it -- see the field's comment for why this is per
        # adapter and not blanket.
        self_confines = adapter.is_self_confining
        isolate = binary_present and _isolates_external_tools(adapter, capability)
        if binary_present and adapter.needs_os_confinement:
            # Two ways in, and they carry different consequences.
            #
            # A CLI with NO read-only mode enforces nothing on its own, and
            # cwd is not containment -- an artifact telling it to read
            # ~/.ssh/id_ed25519 would simply work. Confined by the OS, or
            # refused.
            #
            # A CLI that opted in via `sandbox_confine` already restrains its
            # own writes; what it lacks is read protection, since a read-only
            # flag says nothing about what may be opened. Measured, not
            # assumed: codex under `--sandbox read-only` alone, asked to list
            # ~/.ssh, listed it.
            #
            # **Deliberately keyed on the ADAPTER, not the capability.**
            # Every friend is downgraded to doc scope whenever the artifact
            # is not inside a git repository, and a doc-scope friend reports
            # `readonly=False`, so keying on the capability would put CLIs whose
            # credential paths this project has NOT verified under a sandbox
            # that silently breaks their authentication. claude is the live
            # example: its credentials are in the macOS Keychain, and
            # granting that would hand a friend every credential the operator
            # has. So opting in stays a per-adapter statement that someone
            # ran that CLI confined and watched it work.
            #
            # `mechanism` was probed above, before the argv screen, because
            # the denied-value exception is about a policy that BINDS and the
            # screen has to know whether it will.
            if mechanism is None:
                # Refusal is only right for a CLI that enforces NOTHING on
                # its own. One that opted in still has its own read-only
                # mode to fall back on, so a host without sandbox-exec or
                # bwrap costs it read protection, not all protection --
                # refusing it there would ground a friend that is no worse
                # off than it was before the opt-in existed.
                if not self_confines and not allow_unsandboxed:
                    return _refused(
                        spec, capability, _refused_unsandboxed(argv, spec, adapter), provider_policy
                    )
            else:
                # The prompt and schema are written to the RUN directory,
                # not the friend's isolation directory, so a confined friend
                # cannot read its own inputs without a grant. Granted as the
                # two exact files rather than their directory: that directory
                # also holds every other friend's prompt and captured output,
                # and handing one friend the round's whole working area is
                # the same mistake the $TMPDIR grant made.
                #
                # Found the first time codex ran confined: it died with
                # "Failed to read output schema file". opencode never hit it
                # because it declares no schema flag.
                udp_problem = netpolicy.udp_resolver_problem(
                    mechanism,
                    adapter.sandbox_udp_resolver,
                    adapter.sandbox_https_proxy,
                    child_env,
                )
                if udp_problem is not None:
                    return _refused(
                        spec, capability, _early_failure(argv, 0.0, udp_problem), provider_policy
                    )
                inputs = tuple(str(f) for f in (prompt_file, schema_file) if f and Path(f).exists())
                # Created before the policy is built: the write grant below
                # resolves the path, and on macOS an isolation directory is
                # reached through a symlink -- resolving a path whose leaf
                # does not exist yet would grant the unresolved form the
                # kernel never sees.
                private_root = childenv.private_root_for(cwd)
                sandbox_started = time.monotonic()
                confined_setup = runtime.prepare_confined(
                    adapter,
                    child_env,
                    cwd,
                    executable,
                    private_root,
                    isolate_external_tools=isolate,
                )
                telemetry.record_setup_duration(
                    stage="sandbox",
                    duration_s=time.monotonic() - sandbox_started,
                    scope=spec.scope,
                )
                # Built per server port (see _Placement), from the
                # environment as it is now.
                placement.policy_for = functools.partial(
                    _confined_policy,
                    cwd,
                    adapter,
                    confined_setup,
                    dict(child_env),
                    inputs,
                    private_root,
                    authority_policy.net_ports_for(spec.cli),
                )
                placement.mechanism = mechanism
                placement.adapter = adapter
                os_confined = True
                # Confining the filesystem while handing over every exported
                # secret would leave the boundary open straight through the
                # middle: a friend could read another service's token
                # without touching a forbidden path.
                # Scratch and state inside the round's isolation root, not
                # the user's. Without this opencode needed a read grant over
                # the whole of $TMPDIR -- which holds every other friend's
                # isolation tree -- and a write grant over its own home
                # state directory, which outlives the run.
                #
                # BESIDE the working directory, not inside it: for a
                # repo-scope friend the working directory is the git
                # worktree of the code under review, and writing scratch
                # there dirties the tree the snapshot exists to keep clean.
                # Granted as the one directory rather than its parent -- the
                # parent is the isolation root, which holds every other
                # friend's tree, and that is the mistake the $TMPDIR grant
                # already made once.
                #
                # Applied to every friend reaching this branch, including one
                # that also confines itself: redirecting the generic scratch
                # and state variables does not touch where a CLI keeps its
                # credentials, which is either its own declared config path
                # (codex reads CODEX_HOME, granted above) or somewhere the
                # sandbox cannot reach at all. An earlier version of this
                # comment said self-confining CLIs were excluded here, which
                # stopped being true the moment one of them opted in.
                child_env.update(childenv.private_dirs(private_root))
        confined_setup = _apply_runtime_setup(
            runtime, adapter, child_env, cwd, executable, confined_setup, isolate=isolate
        )
        if server is not None:
            child_env.update(server.env())
        # Two things withdraw read-only, and both used to test `spec.cli !=
        # "fake"` and perform the same `dataclasses.replace` separately --
        # while the first also re-looked-up an `adapter` already bound on
        # every path that reaches here.
        #
        # A skipped sandbox: `readonly_workdir` is the adapter saying "my own
        # flags do not restrict writes; the outer policy does", so with no
        # wrapper there is nothing holding and the capability has to say so.
        # Without this a run that skipped confinement still recorded
        # `write_protected: true`, and report.md described the friend as
        # write-protected but not OS-confined -- the audit artifact asserting
        # the exact property the run had just lost.
        #
        # Extra args: the runner cannot know what an unvalidated flag
        # does, and it may well have re-enabled writes, so the honest report
        # is that read-only was not verified rather than that the flag the
        # adapter emitted is still in force.
        skipped_sandbox = adapter.sandbox_readonly_workdir and not os_confined
        if extra_args:
            placement.adapter = adapter
            placement.extra_args = list(extra_args)
            # Re-screened, because the argv checked earlier is not the argv
            # that runs. `parse_unsafe_extra_args` refuses a DENIED_FLAG, but
            # nothing looked at denied VALUES on these tokens -- so
            # `--unsafe-extra-args "--sandbox danger-full-access"` passed the
            # flag-name screen and reached the CLI, re-enabling exactly the
            # write access `check_denied_values` exists to refuse. The escape
            # hatch is for "I need one more option", never for "run with no
            # guardrails", which is the line its own docstring already draws.
            check_denied_values(extra_args)
        if skipped_sandbox or extra_args:
            capability = dataclasses.replace(capability, readonly=False)
    placement.argv = argv
    outcome = _execute_and_annotate(
        runtime,
        confined_setup,
        server,
        placement,
        stdin_text,
        spec,
        adapter,
        argv_spec,
        cwd,
        child_env,
        abort_event,
        envelope,
        structured_output,
        contract,
        authority_policy,
        os_confined=os_confined,
        own_deadline=_own_deadline(registry.get(spec.cli)),
    )
    return spec, capability, outcome, provider_policy
