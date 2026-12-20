"""Provider-managed tool authority for every friend dispatch."""

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from .errors import UsageError


class AuthorityAdapter(Protocol):
    """Minimal adapter surface needed to enforce external-tool authority."""

    @property
    def name(self) -> str: ...

    @property
    def external_tools(self) -> str: ...

    @property
    def deny_external_tools_argv(self) -> tuple[str, ...]: ...

    @property
    def external_tool_sources(self) -> tuple[str, ...]: ...


class ExternalToolPolicy(StrEnum):
    DENY = "deny"
    ALLOW = "allow"


# Where an external-tool grant came from, recorded in run.json and report.md.
# Every source is the operator's own: this run's command line, the user-level
# provider configuration, or a user-level review profile. Nothing under the
# reviewed repository can grant, and no host agent grants on the user's behalf.
GRANT_SOURCE_RUN_FLAG = "run flag --allow-external-tools"
GRANT_SOURCE_USER_CONFIG = "user provider configuration"
GRANT_SOURCE_PROFILE_PREFIX = "review profile "


@dataclass(frozen=True)
class AuthorityPolicy:
    """Run-wide provider grants, normalized for comparison and audit."""

    allowed_providers: tuple[str, ...] = ()
    # Extra outbound TCP ports for OS-confined friends (see netpolicy), beyond
    # the base set and each friend's own proxy. `run_net_ports` is this run's
    # `--allow-port`; `user_net_ports` is the operator's user-level
    # configuration as (provider-or-"*", ports) pairs. Neither is ever read
    # from the repository under review.
    run_net_ports: tuple[int, ...] = ()
    user_net_ports: tuple[tuple[str, tuple[int, ...]], ...] = ()
    # Standing grants from the operator's user-level configuration, as
    # (provider, source) pairs: `afriend providers allow-external-tools NAME`
    # and a review profile's `allow_external_tools`. They widen this run's
    # flag grants; they never narrow them, and never carry '*'.
    standing_grants: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        values = tuple(self.allowed_providers)
        if not all(isinstance(value, str) and value for value in values):
            raise UsageError("--allow-external-tools provider grants must be nonempty strings")
        if len(values) != len(set(values)):
            raise UsageError("--allow-external-tools contains a duplicate provider grant")
        if "*" in values and values != ("*",):
            raise UsageError("--allow-external-tools='*' must be used alone")
        object.__setattr__(self, "allowed_providers", tuple(sorted(values)))
        standing: dict[str, str] = {}
        for provider, source in self.standing_grants:
            if not provider or provider == "*" or not source:
                raise UsageError("a standing external-tool grant must name one provider")
            standing.setdefault(provider, source)
        object.__setattr__(self, "standing_grants", tuple(sorted(standing.items())))

    @classmethod
    def deny_all(cls) -> "AuthorityPolicy":
        return cls()

    @classmethod
    def from_grants(
        cls, grants: Iterable[str] | None, known_providers: Iterable[str]
    ) -> "AuthorityPolicy":
        values = list(grants or ())
        known = set(known_providers)
        if len(values) != len(set(values)):
            raise UsageError("--allow-external-tools contains a duplicate provider grant")
        if "*" in values and values != ["*"]:
            raise UsageError("--allow-external-tools='*' must be used alone")
        unknown = set(values) - known - {"*"}
        if unknown:
            raise UsageError(
                f"unknown --allow-external-tools provider(s) {sorted(unknown)}; "
                f"known: {sorted(known)}"
            )
        return cls(tuple(sorted(values)))

    @property
    def grants(self) -> tuple[str, ...]:
        return self.allowed_providers

    @property
    def allowed(self) -> tuple[str, ...]:
        return self.allowed_providers

    @property
    def allows_all(self) -> bool:
        return self.allowed_providers == ("*",)

    @property
    def audit_summary(self) -> str:
        if self.allows_all:
            return "allow"
        if self.allowed_providers or self.standing_grants:
            return "scoped-allow"
        return "deny"

    def grant_source(self, name: str) -> str | None:
        """Where `name`'s grant comes from, the run flag first; None if denied."""
        if self.allows_all or name in self.allowed_providers:
            return GRANT_SOURCE_RUN_FLAG
        return dict(self.standing_grants).get(name)

    def grant_sources(self) -> dict[str, str]:
        """Every effective grant and its source; '*' stands for every provider,
        so it is recorded alone: a standing grant beside it adds nothing."""
        if self.allows_all:
            return {"*": GRANT_SOURCE_RUN_FLAG}
        sources = dict(self.standing_grants)
        sources.update(dict.fromkeys(self.allowed_providers, GRANT_SOURCE_RUN_FLAG))
        return dict(sorted(sources.items()))

    @property
    def effective_grants(self) -> tuple[str, ...]:
        return tuple(self.grant_sources())

    @property
    def summary(self) -> str:
        return self.audit_summary

    def provider_ports(self, provider: str) -> tuple[int, ...]:
        """Only the provider's own `providers set-ports` list -- what that
        command replaces -- without run flags or the all-provider default."""
        ports: set[int] = set()
        for name, configured in self.user_net_ports:
            if name == provider:
                ports.update(configured)
        return tuple(sorted(ports))

    def net_ports_for(self, provider: str) -> tuple[int, ...]:
        """Configured extra ports for one provider: run flags, global, its own."""
        ports = set(self.run_net_ports)
        for name, configured in self.user_net_ports:
            if name in {"*", provider}:
                ports.update(configured)
        return tuple(sorted(ports))

    def for_provider(self, name: str) -> ExternalToolPolicy:
        if self.grant_source(name) is not None:
            return ExternalToolPolicy.ALLOW
        return ExternalToolPolicy.DENY


DENY_ALL = AuthorityPolicy()


@dataclass(frozen=True)
class AuthorityDecision:
    policy: ExternalToolPolicy
    status: str
    argv: tuple[str, ...]
    sources: tuple[str, ...]
    reason: str = ""


class PolicyError(UsageError):
    """The requested provider cannot meet the run's authority policy."""


def enforce_extra_args(policy: AuthorityPolicy, extra_args: list[str] | None) -> None:
    """Require global authority because extra argv targets every provider."""
    if not policy.allows_all and extra_args:
        raise PolicyError(
            "--unsafe-extra-args targets every friend and requires an explicit global '*' "
            "grant via --allow-external-tools='*'"
        )


def isolation_gap(adapter: AuthorityAdapter) -> str | None:
    """Why an `isolated-config` provider's private configuration would not
    hold on this host, or None. Only opencode has such a gap: a system-wide
    configuration directory no variable turns off, which only an OS sandbox
    can hide (see opencodehome.isolation_gap)."""
    if adapter.name != "opencode":
        return None
    from . import opencodehome, sandbox

    return opencodehome.isolation_gap(confined=sandbox.detect() is not None)


def enforce(adapter: AuthorityAdapter, policy: ExternalToolPolicy) -> AuthorityDecision:
    """Decide authority before probing or dispatching an adapter."""
    if policy is ExternalToolPolicy.ALLOW:
        return AuthorityDecision(policy, "explicitly-allowed", (), adapter.external_tool_sources)
    gap = isolation_gap(adapter) if adapter.external_tools == "isolated-config" else None
    if adapter.external_tools in {"none", "isolated-config"} and gap is None:
        # "isolated-config": the provider runtime launches the CLI with a
        # private configuration carrying none of the operator's or the
        # repository's tool sources (see providerruntime and dispatch).
        return AuthorityDecision(policy, "denied", (), adapter.external_tool_sources)
    if adapter.external_tools == "deny-argv" and adapter.deny_external_tools_argv:
        return AuthorityDecision(
            policy,
            "denied",
            adapter.deny_external_tools_argv,
            adapter.external_tool_sources,
        )
    cause = gap or f"{adapter.name} cannot deny external tools with this installed adapter"
    reason = (
        f"{cause}; "
        f"pass --allow-external-tools={adapter.name} to allow this provider for one run, "
        "--allow-external-tools='*' to allow every provider, or record a standing grant "
        f"with `afriend providers allow-external-tools {adapter.name}`"
    )
    raise PolicyError(reason)
