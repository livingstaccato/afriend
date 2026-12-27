"""Declarative per-CLI records and the argv they produce.

Adapters are data, not code, so adding a friend is adding a TOML file. The
awkward parts encoded here are all verified CLI behaviors rather than
speculation.
"""

from dataclasses import dataclass, field
import json
from pathlib import Path
import tomllib
from typing import Any, Literal

from . import execresolve
from .adapterschema import (
    _string_list,
    _string_table,
    _validate_capability_probe,
    _validate_default_model,
)
from .authority import AuthorityDecision, ExternalToolPolicy, enforce
from .cliserver import ServerDecl, parse as parse_server
from .envelopes import Envelope, parse_envelope
from .errors import UsageError
from .outputcontrols import OutputControls, parse_output_controls
from .reportedmodel import ModelSpec, parse_spec as parse_reported_model
from .roundcontrols import RoundControls, parse_round_controls
from .usage import UsageSpec, parse_usage
from .workspaceassets import WorkspaceAsset, WorkspaceAssetAudit, parse_workspace_assets

ModelSource = Literal[
    "invocation",
    "explicit-friend",
    "roster",
    "provider-setting",
    "adapter-default",
    "cli-default",
    "recorded-unknown",
]
MODEL_SOURCES: frozenset[ModelSource] = frozenset(
    {
        "invocation",
        "explicit-friend",
        "roster",
        "provider-setting",
        "adapter-default",
        "cli-default",
        "recorded-unknown",
    }
)


@dataclass(frozen=True)
class AuthMarkers:
    """Where an adapter's structured output says "not authenticated".

    `paths` are dotted paths into the parsed payload, each with the value
    that means auth failure -- e.g. `("error.type", "authentication_error")`.
    `exit_codes` are statuses this CLI uses exclusively for auth.

    Both empty means "unclassifiable", which is the honest default until
    someone captures a real auth failure from that CLI.
    """

    paths: tuple[tuple[str, str], ...] = ()
    exit_codes: tuple[int, ...] = ()
    # Substrings of the CLI's own error message, as the envelope reports it.
    # This is where a provider states an exhausted quota: codex writes
    # "You've hit your usage limit..." to stdout as a structured error and
    # leaves stderr holding nothing but a banner.
    provider_error: tuple[str, ...] = ()
    # Substrings of stderr that mean auth failure. Allowed ONLY as a string
    # captured verbatim from a real failure of that CLI, never a guess at
    # what it might say: the first real capture (agy) carried the marker
    # nowhere else -- exit 1, shared with unrelated errors, and empty
    # stdout. See failures.py for why the substring must be the specific
    # one and not "auth".
    stderr: tuple[str, ...] = ()
    remediation: str = ""

    def declared(self) -> bool:
        return bool(self.paths or self.exit_codes or self.stderr or self.provider_error)


def parse_auth(
    data: object, *, source: Path | str = "adapter", section: str = "auth"
) -> AuthMarkers:
    """Build AuthMarkers from an adapter TOML's `[auth]` or `[quota]` table."""
    if data is None:
        return AuthMarkers()
    if not isinstance(data, dict):
        raise UsageError(f"{source}: {section} must be a table")
    if not data:
        return AuthMarkers()
    raw_markers = data.get("markers", [])
    if not isinstance(raw_markers, list):
        raise UsageError(f"{source}: {section}.markers must be a list of tables")
    parsed_paths: list[tuple[str, str]] = []
    for rule in raw_markers:
        if (
            not isinstance(rule, dict)
            or not isinstance(rule.get("path"), str)
            or not rule["path"]
            or not isinstance(rule.get("equals"), str)
        ):
            raise UsageError(
                f"{source}: {section}.markers entries must be tables with string 'path' and 'equals'"
            )
        parsed_paths.append((rule["path"], rule["equals"]))
    raw_codes = data.get("exit_codes", [])
    if not isinstance(raw_codes, list) or not all(type(c) is int for c in raw_codes):
        raise UsageError(f"{source}: {section}.exit_codes must be a list of integers")
    stderr = tuple(
        _string_list(
            source, f"{section}.stderr_contains", data.get("stderr_contains", []), nonempty=True
        )
    )
    provider_error = tuple(
        _string_list(
            source,
            f"{section}.provider_error_contains",
            data.get("provider_error_contains", []),
            nonempty=True,
        )
    )
    remediation = data.get("remediation", "")
    if not isinstance(remediation, str):
        raise UsageError(f"{source}: {section}.remediation must be a string")
    return AuthMarkers(
        paths=tuple(parsed_paths),
        exit_codes=tuple(raw_codes),
        stderr=stderr,
        provider_error=provider_error,
        remediation=remediation,
    )


@dataclass(frozen=True)
class Adapter:
    name: str
    binary: str
    base_argv: list[str]
    prompt_mode: str  # stdin | trailing-arg | flag-value
    prompt_flag: str
    readonly_argv: list[str]
    schema_flag: str
    model_flag: str
    internal_timeout_flag: str
    effort_kind: str  # native | reported | unverified | none
    # Whether schema_flag takes the schema TEXT rather than a path to it.
    # claude's `--json-schema <schema>` wants the JSON itself; handed a
    # path it fails before the model sees anything ("--json-schema is not
    # valid JSON: Unrecognized token '/'"). Declared, not inferred, for the
    # same reason as everything else here: the two forms are
    # indistinguishable from the flag's spelling.
    schema_inline: bool = False
    effort: dict[str, list[str]] = field(default_factory=dict)
    transport: str = "exec"  # exec | http
    endpoint: str = ""
    # Whether this CLI is asked (via a flag in base_argv, e.g.
    # --output-format json) to wrap its answer in structured output of its
    # own. Declared explicitly rather than inferred from base_argv/schema_flag
    # so that "did this adapter ask for structured output" never has to be
    # guessed by pattern-matching flag spellings -- see normalize.py's
    # `structured_output` parameter for what this drives.
    structured_output: bool = False
    # Declarative "where the answer lives inside the wrapper" (see
    # normalize.Envelope). None means the shape is unknown/unverified;
    # normalize() falls back to scanning stdout directly rather than
    # guessing one.
    envelope: Envelope | None = None
    # Where this CLI's own output reports token usage, or why it cannot
    # (see usage.py). None only for an Adapter built in code; every shipped
    # TOML declares one or the other.
    usage: UsageSpec | None = None
    # Where its output names the model that answered (see reportedmodel.py).
    reported_model: ModelSpec | None = None
    # Schema and effort routes other than a plain flag: effort read back from
    # the output, effort as a model variant, and HTTP request-body fields.
    controls: OutputControls = field(default_factory=OutputControls)
    # Paths this CLI genuinely needs to read when it runs under OS
    # confinement -- its configuration and credential locations. Declared
    # per-adapter rather than guessed, because a sandbox missing a
    # credential path does not fail loudly: the CLI starts, fails to
    # authenticate, and looks like a broken friend. `~` is expanded at
    # policy-construction time so these stay portable between machines.
    #
    # Empty is meaningful: an adapter that restrains itself never reaches
    # the sandbox at all. Having a readonly MODE is not that -- agy declares
    # one and is confined anyway, because its flags were measured and none
    # of them restricted anything. See `needs_os_confinement`.
    sandbox_read: tuple[str, ...] = ()
    # Paths this CLI must WRITE to in order to start at all, outside
    # its isolation directory. opencode earned one by dying without a
    # writable log directory, and then stopped needing it once
    # `childenv.private_dirs` pointed its state at a private directory
    # beside the isolation directory instead. Redirecting a CLI's own notion
    # of where state lives beats punching a hole in the boundary, so reach
    # for this only when redirection has failed -- codex and agy are the two
    # that have, for token refresh and session state.
    #
    # A grant here is the whole subtree, and it OUTLIVES the run. Weigh what
    # the friend could leave behind in it: a path that decides what the CLI
    # executes on its next launch is a worse grant than a scratch directory,
    # however similar they look in this list.
    sandbox_write: tuple[str, ...] = ()
    sandbox_access_failure_stderr: tuple[str, ...] = ()
    # A provider can rely on the outer OS policy for read-only enforcement
    # when its own command sandbox cannot nest inside that policy.
    #
    # These two say what was MEASURED against the installed CLI, and are
    # never inferred from the presence of flags. That inference is what
    # handed agy an exemption from OS confinement for four flags that
    # restricted nothing, and it could not tell them apart from claude's
    # `--tools` allowlist, which holds.
    #
    # `None` means "not stated" and reads as restricting nothing, which is
    # the safe direction: such an adapter is confined. load_adapters refuses
    # a TOML that declares `readonly_argv` while leaving either of these
    # unset, so `None` reaching here means an adapter with no flags at all
    # -- or an Adapter built in code, which bypasses the loader entirely.
    readonly: bool | None = None
    self_confines: bool | None = None
    sandbox_readonly_workdir: bool = False
    # The CLI binds an ephemeral loopback listener (127.0.0.1:0) at startup
    # on macOS Seatbelt; allows bind + inbound on localhost:* while keeping
    # outbound connections to localhost:* denied.
    sandbox_ephemeral_loopback_listen: bool = False
    # Opt in to OS confinement even though this CLI has a read-only mode of
    # its own. A read-only flag stops a friend WRITING; it does nothing about
    # what it can read, so a self-confining CLI can still open ~/.ssh. The
    # opt-in is per adapter rather than blanket because confinement breaks a
    # CLI whose credentials the sandbox cannot reach -- claude keeps its own
    # in the macOS Keychain, and granting that would hand a friend every
    # credential the operator has. Set only for a CLI verified to run
    # confined with the grants above.
    sandbox_confine: bool = False
    # The CLI talks to a server of its own over loopback TCP, and afriend
    # starts that server itself on a port it chose, so the sandbox admits
    # one port instead of the kernel's ephemeral range. See cliserver.
    server: ServerDecl | None = None
    # The CLI's resolver can only use UDP. Measured on codex: a static musl
    # binary, whose resolver ignores RES_OPTIONS=use-vc and waits for the
    # network forever without UDP. afriend never keeps UDP for it: under
    # bwrap it runs behind the netns proxy (needs `sandbox_https_proxy`),
    # through a proxy of its own named without DNS, or is refused
    # (netpolicy.udp_resolver_problem).
    sandbox_udp_resolver: bool = False
    # What the CLI reports when its own `internal_timeout_flag` deadline
    # stopped it, matched in its provider error or stderr. Without it a
    # late failure is never relabelled a timeout (failures.own_deadline).
    internal_timeout_error: str = ""
    # The CLI sends all its HTTPS through HTTPS_PROXY when that is set, so
    # a UDP-resolver CLI can instead run in its own network namespace behind
    # the launcher's CONNECT proxy, with UDP refused too. Measured on codex
    # 0.179.0: every connection it made went through the proxy.
    sandbox_https_proxy: bool = False
    # Where this CLI's own structured output says "not authenticated".
    # Empty means unclassifiable, which is the honest default until someone
    # captures a real auth failure -- guessing at stderr substrings is what
    # is rejected.
    auth: "AuthMarkers" = field(default_factory=lambda: AuthMarkers())
    # The same marker shape, for a different verdict. An exhausted quota is
    # not a broken credential: re-running fixes nothing, but a different
    # model on a separate allowance, or a different provider, may. Kept
    # apart from `auth` because auth aborts the whole run and this must not.
    quota: "AuthMarkers" = field(default_factory=lambda: AuthMarkers())
    # Environment variables this CLI genuinely needs when it runs
    # confined. Its own credentials, essentially -- a friend
    # exfiltrating those is an accepted limit. Everything else is withheld.
    env_pass: tuple[str, ...] = ()
    # Flags this CLI needs in DOC scope, where its working directory holds a
    # copy of the artifact and nothing else. Some CLIs refuse to start
    # outside a git repository at all, which makes doc scope unusable for
    # them -- and every friend is downgraded to doc scope whenever the
    # artifact is not inside one. Emitted only for doc scope, and never
    # anything that grants access: see the note in codex.toml.
    doc_argv: tuple[str, ...] = ()
    # Provider-managed integrations are a separate authority boundary from
    # filesystem confinement. A TOML that declares nothing stays unknown,
    # which is the fail-closed value; shipped adapters declare one explicitly.
    # none | deny-argv | isolated-config | uncontrolled | unknown
    external_tools: str = "unknown"
    deny_external_tools_argv: tuple[str, ...] = ()
    external_tool_sources: tuple[str, ...] = ()
    # A no-model argv that proves this installed executable accepts the deny
    # flags, plus bounded markers expected in its help/version output.
    deny_external_tools_probe_argv: tuple[str, ...] = ()
    deny_external_tools_probe_markers: tuple[str, ...] = ()
    # stdin only. A CLI that reads a prompt from stdin does not necessarily
    # read it as plain text: agy accepts one under --input-format stream-json,
    # which wants a JSON message per line. The template carries `{prompt}`
    # exactly once and the prompt is substituted JSON-encoded, so nothing in
    # an artifact can break out of the string it lands in. Empty means the
    # prompt is written verbatim, which is what every other adapter wants.
    stdin_template: str = ""
    # How to ask this CLI what models it offers, and how to read the answer.
    # Empty argv means the CLI has no such command -- codex is the case, and
    # saying so is better than presenting a guess as an inventory.
    #
    # `lines`: one id per line (opencode).
    # `tsv`:   id, a tab, then a human label; lines without a tab are the
    #          CLI's own progress chatter and are skipped (agy prints
    #          "Fetching available models..." first).
    models_argv: tuple[str, ...] = ()
    models_format: str = "lines"  # lines | tsv | columns | json
    workspace_assets: tuple[WorkspaceAsset, ...] = ()
    # An adapter may declare a static model that afriend should pass unless
    # a stronger source selects one. Shipped adapters intentionally leave
    # this unset and defer to their own CLI defaults.
    default_model: str | None = None
    # Judging effort and critique tool budget (`[rounds]`, see roundcontrols).
    rounds: RoundControls = field(default_factory=RoundControls)

    @property
    def is_readonly(self) -> bool:
        """Whether the adapter's complete dispatch policy prevents writes.

        `None` reaches here only for an adapter that declares no
        `readonly_argv` at all -- one declaring flags must say explicitly
        whether they work (see load_adapters). Claiming nothing means
        restricting nothing, which is the safe reading: such a friend is
        OS-confined.
        """
        return False if self.readonly is None else self.readonly

    @property
    def is_self_confining(self) -> bool:
        """Whether the provider's own argv provides the write restriction.

        Never inferred from the presence of flags. That inference handed agy
        an exemption from OS confinement for four flags that restricted
        nothing, and could not distinguish them from claude's `--tools`
        allowlist, which holds.
        """
        return False if self.self_confines is None else self.self_confines

    @property
    def needs_os_confinement(self) -> bool:
        """Whether dispatch requires an OS sandbox before it runs this friend.

        The single predicate dispatch decides with. Anything that asks
        `is_readonly` instead gets a different answer for agy, which has a
        read-only mode AND opts into confinement: true here, and true for
        `is_readonly`, so a check written as `not is_readonly` drops it --
        which is how agy came to be missing from the downgrade notes that
        name whose filesystem is unconfined.
        """
        return not self.is_self_confining or self.sandbox_confine

    def confinement_reason(self, *, subject: str | None = None) -> str:
        """Why the OS must confine this friend, in the operator's terms.

        Lived twice -- dispatch's refusal and the guided roster's note -- in
        two wordings free to drift apart as the four `is_readonly` copies
        did. `subject=None` gives the pronoun form for a sentence that has
        already named the friend; naming one gives the standalone form
        dispatch's refusal needs, quoted verbatim in troubleshooting.md.

        The true branch is agy: it HAS a read-only mode whose flags were
        measured to restrict nothing, so "no read-only mode" there would
        contradict both `afriend doctor` and report.md on the same host.
        """
        if self.is_readonly:
            if subject is None:
                return "its own flags do not confine it"
            return f"{subject}'s own flags do not confine it"
        if subject is None:
            return "it has no read-only mode"
        return f"{subject} has no read-only mode"


@dataclass(frozen=True)
class Capability:
    schema: bool
    readonly: bool
    effort: str  # native | reported | unverified | none
    external_tools: str = "unknown"
    external_tool_sources: tuple[str, ...] = ()
    deny_external_tools_argv: tuple[str, ...] = ()
    workspace_assets: tuple[WorkspaceAssetAudit, ...] = ()


@dataclass(frozen=True)
class FriendSpec:
    name: str
    cli: str
    lens: str
    model: str | None
    effort: str | None
    scope: str  # repo | doc
    timeout: int
    independent: bool = True
    host_self_review: bool = False
    model_source: ModelSource = "cli-default"
    fresh_host_worker: bool = False


def capability_from_authority(adapter: Adapter, authority: AuthorityDecision) -> Capability:
    """Project adapter declarations and an enforced decision into audit capability."""
    return Capability(
        schema=bool(adapter.schema_flag),
        readonly=adapter.is_readonly,
        effort=adapter.effort_kind,
        external_tools=authority.status,
        external_tool_sources=authority.sources,
        deny_external_tools_argv=authority.argv,
    )


def _validate_external_tool_fields(
    path: Path,
    external_tools: object,
    deny_argv: object,
    tool_sources: object,
    probe_argv: object,
    probe_markers: object,
) -> tuple[str, list[str], list[str], list[str], list[str]]:
    if not isinstance(external_tools, str) or external_tools not in {
        "unknown",
        "none",
        "deny-argv",
        "isolated-config",
        "uncontrolled",
    }:
        raise UsageError(f"{path}: invalid external_tools declaration")
    if not isinstance(deny_argv, list) or not all(isinstance(value, str) for value in deny_argv):
        raise UsageError(f"{path}: deny_external_tools_argv must be a list of strings")
    if not isinstance(tool_sources, list) or not all(
        isinstance(value, str) and value for value in tool_sources
    ):
        raise UsageError(f"{path}: external_tool_sources must be a list of strings")
    if not isinstance(probe_argv, list) or not all(isinstance(value, str) for value in probe_argv):
        raise UsageError(f"{path}: deny_external_tools_probe_argv must be a list of strings")
    if not isinstance(probe_markers, list) or not all(
        isinstance(value, str) and value for value in probe_markers
    ):
        raise UsageError(f"{path}: deny_external_tools_probe_markers must be a list of strings")
    return external_tools, deny_argv, tool_sources, probe_argv, probe_markers


def _parse_stdin_template(path: Path, data: dict[str, Any]) -> str:
    stdin_template = data.get("stdin_template", "")
    if not isinstance(stdin_template, str):
        raise UsageError(f"{path}: stdin_template must be a string")
    if stdin_template:
        # A template that never names the placeholder would send the CLI
        # a well-formed message with no artifact in it. The friend would
        # answer something, and the run would record a review that
        # reviewed nothing -- so this is refused at load rather than
        # discovered in a report.
        if data.get("prompt_mode", "stdin") != "stdin":
            raise UsageError(f"{path}: stdin_template requires prompt_mode = 'stdin'")
        placed = stdin_template.count(PROMPT_PLACEHOLDER)
        if placed != 1:
            raise UsageError(
                f"{path}: stdin_template must contain {PROMPT_PLACEHOLDER} exactly once, "
                f"found {placed}"
            )
        probe = stdin_template.replace(PROMPT_PLACEHOLDER, json.dumps("probe"))
        try:
            json.loads(probe)
        except ValueError as exc:
            raise UsageError(
                f"{path}: stdin_template must be valid JSON once the prompt is substituted: {exc}"
            ) from exc
    return stdin_template


def _parse_confinement_flags(
    path: Path,
    data: dict[str, Any],
    sandbox_data: dict[str, Any],
    readonly_argv: list[str],
) -> tuple[bool | None, bool | None, bool, bool]:
    readonly = data.get("readonly")
    self_confines = data.get("self_confines")
    sandbox_confine = sandbox_data.get("os_confine", False)
    readonly_workdir = sandbox_data.get("readonly_workdir", False)
    if readonly is not None and not isinstance(readonly, bool):
        raise UsageError(f"{path}: readonly must be a boolean")
    if self_confines is not None and not isinstance(self_confines, bool):
        raise UsageError(f"{path}: self_confines must be a boolean")
    if not isinstance(sandbox_confine, bool):
        raise UsageError(f"{path}: sandbox.os_confine must be a boolean")
    if not isinstance(readonly_workdir, bool):
        raise UsageError(f"{path}: sandbox.readonly_workdir must be a boolean")
    # This is the sole route that permits an adapter's otherwise-denied
    # `--sandbox danger-full-access`: the workdir is protected by the
    # outer OS policy instead. Require every leg explicitly so a custom
    # adapter cannot claim the exception while skipping that policy.
    # A CLI's restriction flags must be VERIFIED, not assumed. These two
    # properties used to fall back to `bool(readonly_argv)` when unset,
    # so declaring flags was the same as declaring that they worked --
    # and agy shipped four that restricted nothing, buying a real
    # exemption from OS confinement with them. Nothing in the format
    # asked whether anyone had checked, so nothing could tell those apart
    # from claude's `--tools` allowlist, which does hold.
    #
    # Refused rather than defaulted, in either direction: defaulting to
    # trusted rebuilds the hole, and defaulting to untrusted would
    # silently confine a CLI whose credentials the sandbox cannot reach
    # (claude's live in the macOS Keychain). Someone has to say.
    if readonly_argv and (readonly is None or self_confines is None):
        raise UsageError(
            f"{path}: an adapter declaring readonly_argv must also declare "
            "`readonly` and `self_confines`. Their presence is not evidence that "
            "they work: state what was measured against the installed CLI."
        )
    if readonly_workdir and not (sandbox_confine and readonly is True and self_confines is False):
        raise UsageError(
            f"{path}: sandbox.readonly_workdir requires os_confine=true, "
            "readonly=true, and self_confines=false"
        )
    return readonly, self_confines, sandbox_confine, readonly_workdir


def _validate_external_tool_policy(
    path: Path,
    external_tools: str,
    deny_argv: list[str],
    probe_argv: list[str],
    probe_markers: list[str],
) -> None:
    if external_tools == "deny-argv" and not deny_argv:
        raise UsageError(f"{path}: external_tools='deny-argv' requires deny_external_tools_argv")
    if external_tools == "deny-argv" and (not probe_argv or not probe_markers):
        raise UsageError(
            f"{path}: external_tools='deny-argv' requires a capability probe and markers"
        )
    if probe_argv:
        _validate_capability_probe(path, probe_argv, probe_markers)
    if external_tools != "deny-argv" and deny_argv:
        raise UsageError(
            f"{path}: deny_external_tools_argv is only valid with external_tools='deny-argv'"
        )
    if external_tools != "deny-argv" and (probe_argv or probe_markers):
        raise UsageError(
            f"{path}: deny capability probe is only valid with external_tools='deny-argv'"
        )


def _internal_timeout_error(path: Path, data: dict[str, Any]) -> str:
    value = data.get("internal_timeout_error", "")
    if not isinstance(value, str):
        raise UsageError(f"{path}: internal_timeout_error must be a string")
    return value


def _parse_adapter_table(path: Path, name: str, data: dict[str, Any]) -> Adapter:
    raw_external_tools = data.get("external_tools", "unknown")
    raw_deny_argv = data.get("deny_external_tools_argv", [])
    raw_tool_sources = data.get("external_tool_sources", [])
    raw_probe_argv = data.get("deny_external_tools_probe_argv", [])
    raw_probe_markers = data.get("deny_external_tools_probe_markers", [])
    sandbox_data = data.get("sandbox", {})
    if not isinstance(sandbox_data, dict):
        raise UsageError(f"{path}: sandbox must be a table")
    access_failure_stderr = sandbox_data.get("access_failure_stderr", [])
    readonly_argv = _string_list(path, "readonly_argv", data.get("readonly_argv", []))
    sandbox_read = _string_list(path, "sandbox.read", sandbox_data.get("read", []), nonempty=True)
    sandbox_write = _string_list(
        path, "sandbox.write", sandbox_data.get("write", []), nonempty=True
    )
    base_argv = _string_list(path, "base_argv", data.get("base_argv", []))
    doc_argv = _string_list(path, "doc_argv", data.get("doc_argv", []))
    models_argv = _string_list(path, "models_argv", data.get("models_argv", []))
    effort_levels = _string_table(path, "effort", data.get("effort", {}))
    env_data = data.get("env", {})
    if not isinstance(env_data, dict):
        raise UsageError(f"{path}: env must be a table")
    # The allowlist deciding what a confined child inherits.
    # `pass = "AWS_SECRET_ACCESS_KEY"` became 21 single-character names:
    # not a leak, but it silently withheld the variable someone meant.
    env_pass = _string_list(path, "env.pass", env_data.get("pass", []), nonempty=True)
    transport = data.get("transport", "exec")
    if not isinstance(transport, str) or transport not in {"exec", "http"}:
        raise UsageError(f"{path}: transport must be 'exec' or 'http'")
    prompt_mode = data.get("prompt_mode", "stdin")
    if not isinstance(prompt_mode, str) or prompt_mode not in {
        "stdin",
        "trailing-arg",
        "flag-value",
    }:
        raise UsageError(f"{path}: prompt_mode must be 'stdin', 'trailing-arg', or 'flag-value'")
    effort_kind = data.get("effort_kind", "none")
    if not isinstance(effort_kind, str) or effort_kind not in {
        "native",
        "reported",
        "unverified",
        "none",
    }:
        raise UsageError(
            f"{path}: effort_kind must be 'native', 'reported', 'unverified', or 'none'"
        )
    controls = parse_output_controls(
        data, source=path, transport=transport, effort_kind=effort_kind, effort=effort_levels
    )
    schema_inline = data.get("schema_inline", False)
    if not isinstance(schema_inline, bool):
        raise UsageError(f"{path}: schema_inline must be a boolean")
    structured_output = data.get("structured_output", False)
    if not isinstance(structured_output, bool):
        raise UsageError(f"{path}: structured_output must be a boolean")
    default_model = _validate_default_model(path, data.get("default_model"))
    workspace_assets = parse_workspace_assets(data.get("workspace_assets", []), transport=transport)
    external_tools, deny_argv, tool_sources, probe_argv, probe_markers = (
        _validate_external_tool_fields(
            path,
            raw_external_tools,
            raw_deny_argv,
            raw_tool_sources,
            raw_probe_argv,
            raw_probe_markers,
        )
    )
    if not isinstance(access_failure_stderr, list) or not all(
        isinstance(value, str) and value and "\n" not in value and "\r" not in value
        for value in access_failure_stderr
    ):
        raise UsageError(f"{path}: sandbox access failure markers must be nonempty strings")
    stdin_template = _parse_stdin_template(path, data)
    models_format = data.get("models_format", "lines")
    if models_format not in {"lines", "tsv", "columns", "json"}:
        raise UsageError(f"{path}: models_format must be 'lines', 'tsv', 'columns' or 'json'")
    readonly, self_confines, sandbox_confine, readonly_workdir = _parse_confinement_flags(
        path, data, sandbox_data, readonly_argv
    )
    server = parse_server(path, data.get("server"), prompt_mode)
    udp_resolver = sandbox_data.get("udp_resolver", False)
    if not isinstance(udp_resolver, bool):
        raise UsageError(f"{path}: sandbox.udp_resolver must be a boolean")
    https_proxy = sandbox_data.get("honors_https_proxy", False)
    if not isinstance(https_proxy, bool):
        raise UsageError(f"{path}: sandbox.honors_https_proxy must be a boolean")
    ephemeral_loopback_listen = sandbox_data.get("ephemeral_loopback_listen", False)
    if not isinstance(ephemeral_loopback_listen, bool):
        raise UsageError(f"{path}: sandbox.ephemeral_loopback_listen must be a boolean")
    if ephemeral_loopback_listen and not sandbox_confine:
        raise UsageError(f"{path}: sandbox.ephemeral_loopback_listen requires os_confine=true")
    _validate_external_tool_policy(path, external_tools, deny_argv, probe_argv, probe_markers)
    if external_tools == "isolated-config" and name not in ISOLATED_CONFIG_PROVIDERS:
        raise UsageError(
            f"{path}: external_tools='isolated-config' is only valid for "
            f"{sorted(ISOLATED_CONFIG_PROVIDERS)}, whose runtimes build the private configuration"
        )
    return Adapter(
        name=name,
        binary=data.get("binary", ""),
        base_argv=list(base_argv),
        prompt_mode=prompt_mode,
        prompt_flag=data.get("prompt_flag", ""),
        stdin_template=stdin_template,
        models_argv=tuple(models_argv),
        models_format=models_format,
        readonly_argv=list(readonly_argv),
        schema_flag=data.get("schema_flag", ""),
        schema_inline=schema_inline,
        model_flag=data.get("model_flag", ""),
        internal_timeout_flag=data.get("internal_timeout_flag", ""),
        internal_timeout_error=_internal_timeout_error(path, data),
        effort_kind=effort_kind,
        effort=effort_levels,
        transport=transport,
        endpoint=data.get("endpoint", ""),
        sandbox_read=tuple(sandbox_read),
        sandbox_write=tuple(sandbox_write),
        sandbox_access_failure_stderr=tuple(access_failure_stderr),
        sandbox_confine=sandbox_confine,
        readonly=readonly,
        self_confines=self_confines,
        sandbox_readonly_workdir=readonly_workdir,
        sandbox_ephemeral_loopback_listen=ephemeral_loopback_listen,
        server=server,
        sandbox_udp_resolver=udp_resolver,
        sandbox_https_proxy=https_proxy,
        auth=parse_auth(data.get("auth"), source=path, section="auth"),
        quota=parse_auth(data.get("quota"), source=path, section="quota"),
        env_pass=tuple(env_pass),
        doc_argv=tuple(doc_argv),
        structured_output=structured_output,
        envelope=parse_envelope(data.get("envelope")),
        usage=parse_usage(data.get("usage"), source=path),
        reported_model=parse_reported_model(data.get("reported_model"), source=path),
        controls=controls,
        external_tools=external_tools,
        deny_external_tools_argv=tuple(deny_argv),
        external_tool_sources=tuple(tool_sources),
        deny_external_tools_probe_argv=tuple(probe_argv),
        deny_external_tools_probe_markers=tuple(probe_markers),
        workspace_assets=workspace_assets,
        default_model=default_model,
        rounds=parse_round_controls(data.get("rounds"), source=path, effort=effort_levels),
    )


def load_adapters(directory: Path) -> dict[str, Adapter]:
    directory = Path(directory)
    if not directory.is_dir():
        raise UsageError(f"adapter directory not found: {directory}")

    registry: dict[str, Adapter] = {}
    sources: dict[str, Path] = {}
    for path in sorted(directory.glob("*.toml")):
        data = tomllib.loads(path.read_text(encoding="utf-8"))
        if "name" not in data:
            raise UsageError(f"{path}: adapter TOML is missing required field 'name'")
        name = data["name"]
        if not isinstance(name, str) or not name:
            raise UsageError(f"{path}: name must be a non-empty string")
        if name in registry:
            raise UsageError(
                f"duplicate adapter name {name!r}: declared in both {sources[name]} and {path}"
            )
        sources[name] = path
        registry[name] = _parse_adapter_table(path, name, data)
    return registry


def validate_effort(adapter: Adapter, effort: str | None, model: str | None = None) -> None:
    """Refuse an unsupported effective effort without reading files or launching a CLI."""
    if effort and effort not in adapter.effort:
        raise UsageError(
            f"{adapter.name} does not support effort {effort!r} "
            f"(available: {sorted(adapter.effort) or 'none'})"
        )
    suffix = adapter.controls.effort_model_suffix
    if effort and suffix and not model:
        raise UsageError(
            f"{adapter.name} selects effort as a model variant (model{suffix}{effort}), "
            f"so effort {effort!r} needs an explicit model for this friend"
        )
    if effort and suffix and model and suffix in model:
        raise UsageError(
            f"{adapter.name} model {model!r} already names a variant; "
            f"drop it or drop effort {effort!r}"
        )


def effective_model(adapter: Adapter, spec: "FriendSpec") -> str | None:
    """The model argument as dispatched: with the effort variant attached for
    an adapter that selects effort that way (opencode's `model#variant`)."""
    suffix = adapter.controls.effort_model_suffix
    if spec.effort and suffix and spec.model:
        return f"{spec.model}{suffix}{spec.effort}"
    return spec.model


def build_argv(
    adapter: Adapter,
    spec: FriendSpec,
    prompt_file: Path,
    schema_file: Path,
    external_tool_policy: ExternalToolPolicy,
) -> tuple[list[str], str | None, Capability]:
    """Return (argv, stdin_text, capability).

    Flag order matters: for adapters whose prompt is a flag *value*, every
    other flag must precede it, because a flag appearing after the prompt flag
    is swallowed as the prompt and the real prompt becomes an ignored
    positional — with a zero exit status.

    Capability is computed from the flags this function actually decides to
    emit, never by scanning the finished argv. The prompt text placed into
    that argv is the untrusted document under review; a document that
    happens to contain a flag's literal text (e.g. "Read,Grep,Glob") must
    not be able to forge a capability by being present in the argv list.
    """
    prompt = Path(prompt_file).read_text(encoding="utf-8")
    # The resolved path, not the bare declared name. Windows' CreateProcess
    # does not itself retry PATHEXT the way shutil.which does, so a bare
    # "claude"/"codex"/"agy" -- installed as a .cmd/.ps1 shim, the normal
    # shape for an npm/node-based CLI on Windows -- raises FileNotFoundError
    # from Popen even though `which` resolves it. Falls back to the bare name
    # when `which` finds nothing, so the existing "binary not found" message
    # from spawn.run_process still names the declared binary.
    #
    # `execresolve.safe_which`, not `shutil.which` directly: plain
    # `shutil.which` on Windows searches the current directory before PATH,
    # so a hostile repository checkout could ship its own same-named
    # executable at its root and have it run as the friend instead of the
    # real one -- before any confinement decision is made.
    # `friend_launcher`, not the bare path: on Windows a Node-script CLI's npm
    # shim becomes `[node, script]`, and an argv prompt never meets cmd.exe.
    launcher = execresolve.friend_launcher(
        adapter.name, adapter.binary, prompt_in_argv=adapter.prompt_mode != "stdin"
    )
    argv = [*(launcher or [adapter.binary]), *adapter.base_argv]
    authority = enforce(adapter, external_tool_policy)

    # A friend never needs to write, in EITHER scope: it reads the artifact
    # (plus, at repo scope, the checkout) and returns findings on stdout.
    #
    # Doc scope used to omit this on the reasoning that there is no repo to
    # protect. There is still a filesystem. Doc scope is also exactly where
    # a readonly-capable CLI gets no OS confinement either, so omitting it
    # left the friend unconfined by anything at all. Measured against the
    # real codex in a bare directory with no --sandbox flag: asked to write
    # outside its working directory, it did so on the first attempt.
    readonly_emitted = bool(adapter.readonly_argv)
    if readonly_emitted:
        argv += adapter.readonly_argv
    if spec.scope == "doc":
        # Never anything that grants access -- these exist because a CLI may
        # refuse to START outside a git repository, and doc scope is a bare
        # directory. See codex.toml for the one case and its evidence.
        argv += adapter.doc_argv

    schema_emitted = bool(adapter.schema_flag)
    if schema_emitted:
        schema_value = (
            Path(schema_file).read_text(encoding="utf-8")
            if adapter.schema_inline
            else str(schema_file)
        )
        argv += [adapter.schema_flag, schema_value]

    validate_effort(adapter, spec.effort, spec.model)
    model = effective_model(adapter, spec)
    if model and adapter.model_flag:
        argv += [adapter.model_flag, model]
    if spec.effort:
        argv += adapter.effort[spec.effort]
    if adapter.internal_timeout_flag:
        # The CLI's own timeout is set explicitly rather than inherited, so it
        # cannot silently disagree with the runner's kill deadline.
        argv += [adapter.internal_timeout_flag, f"{spec.timeout}s"]

    # Emitted while argv is still entirely options. Prompt placement below
    # may append an untrusted trailing argument or a prompt flag/value pair.
    argv += authority.argv

    capability = capability_from_authority(adapter, authority)

    if adapter.prompt_mode == "stdin":
        return argv, encode_stdin_prompt(adapter, prompt), capability
    if adapter.prompt_mode == "trailing-arg":
        return [*argv, prompt], None, capability
    if adapter.prompt_mode == "flag-value":
        return [*argv, adapter.prompt_flag, prompt], None, capability
    raise UsageError(f"unknown prompt_mode {adapter.prompt_mode!r}")


PROMPT_PLACEHOLDER = "{prompt}"
# Providers whose runtime (providerruntime.py) builds a private configuration
# that keeps external tools out. Declaring `external_tools = "isolated-config"`
# for any other adapter would claim a denial nothing carries out.
ISOLATED_CONFIG_PROVIDERS = frozenset({"opencode", "kimi"})


def encode_stdin_prompt(adapter: Adapter, prompt: str) -> str:
    """Wrap the prompt in whatever shape this CLI reads on stdin.

    `json.dumps` produces the quoted, escaped literal that replaces the
    placeholder, so the template's own JSON stays well-formed whatever the
    artifact contains -- an artifact holding a quote, a brace or a newline is
    data, and cannot become structure.
    """
    if not adapter.stdin_template:
        return prompt
    return adapter.stdin_template.replace(PROMPT_PLACEHOLDER, json.dumps(prompt)) + "\n"


def place_extra_args(argv: list[str], adapter: Adapter, extra_args: list[str]) -> list[str]:
    """Insert operator flags where a FLAG goes for this adapter's prompt mode.

    Appending them to the end was wrong for two of the five shipped adapters,
    and wrong in the way `build_argv`'s own docstring warns about: the prompt
    is not always last, and a token after it is not a flag any more.

    * `stdin` -- the prompt never enters argv, so the end is a flag position
      and nothing moves. codex.
    * `trailing-arg` -- the prompt IS the last element. Appending put the
      operator's flags after it, turning them into stray positionals and
      displacing the prompt from the position the CLI reads it from. claude.
    * `flag-value` -- the prompt is the value of `prompt_flag`. Appending put
      the flags after that value, where they are positionals rather than
      options. agy.

    So `--unsafe-extra-args` silently did nothing for agy and claude, or
    corrupted the invocation, rather than failing in a way anyone would see.
    Raised as a deadlocked claim by a cross-examination of dispatch.py --
    judges split because neither ran it; the argv settles it.
    """
    if not extra_args:
        return argv
    if adapter.prompt_mode == "trailing-arg" and argv:
        return [*argv[:-1], *extra_args, argv[-1]]
    if adapter.prompt_mode == "flag-value" and adapter.prompt_flag in argv:
        cut = argv.index(adapter.prompt_flag)
        return [*argv[:cut], *extra_args, *argv[cut:]]
    # stdin, or a shape this does not recognise: the end is a flag position.
    return [*argv, *extra_args]


def friend_key(spec: FriendSpec) -> str:
    """A friend's ledger identity: what round 1 writes into a claim's
    `origin`, and what judging matches against to decide who may judge
    what.

    Deliberately NOT `spec.name`: names carry a positional index
    (`codex-ops-0`) that the ledger does not, and a resumed or looped run
    must recognise its own earlier claims. The roster unit is
    `(cli, model, effort, lens)`, so model and effort are part of the
    identity whenever they are set: two models on one CLI under one lens
    are two judges. They were one until a crossexam of verdicts.py showed
    what that cost -- quorum counted both, `latest_per_judge` kept one, and
    the order of `--friend` flags decided which, and so whether a gate
    cleared.
    """
    return _friend_key_values(spec.cli, spec.lens, spec.model, spec.effort)


def independent_friend_keys(specs: list[FriendSpec]) -> list[str]:
    """Unique ledger identities allowed to affect judging outcomes."""
    keys: list[str] = []
    for spec in specs:
        key = friend_key(spec)
        if spec.independent and key not in keys:
            keys.append(key)
    return keys


def _friend_key_values(cli: str, lens: str, model: str | None, effort: str | None) -> str:
    key = f"{cli}/{lens}"
    if model:
        key += f"@{model}"
    if effort:
        key += f"+{effort}"
    return key


def validate_roster_uniqueness(specs: list[FriendSpec], *, judging: bool) -> None:
    """Enforce the path-name and ledger-identity invariants of a final roster."""
    rows = [(spec.name, spec.cli, spec.lens, spec.model, spec.effort) for spec in specs]
    _validate_roster_identity_rows(rows, judging=judging)


def validate_roster_entry_uniqueness(entries: list[dict[str, Any]], *, judging: bool) -> None:
    """Enforce final-roster uniqueness before constructing ``FriendSpec`` objects."""
    rows = [
        (entry["name"], entry["cli"], entry["lens"], entry.get("model"), entry.get("effort"))
        for entry in entries
    ]
    _validate_roster_identity_rows(rows, judging=judging)


def _validate_roster_identity_rows(
    rows: list[tuple[str, str, str, str | None, str | None]], *, judging: bool
) -> None:
    names: set[str] = set()
    identities: dict[str, str] = {}
    for name, cli, lens, model, effort in rows:
        if name in names:
            raise UsageError(
                f"duplicate friend name {name!r}: names must be unique because "
                "they become output paths"
            )
        names.add(name)
        if not judging:
            continue
        key = _friend_key_values(cli, lens, model, effort)
        if key in identities:
            raise UsageError(
                f"friends {identities[key]!r} and {name!r} are the same friend -- "
                f"cli {cli!r}, lens {lens!r}, model {model!r}, effort "
                f"{effort!r} -- and would share one ledger identity ({key}); "
                "give one a different lens, model, or effort"
            )
        identities[key] = name
