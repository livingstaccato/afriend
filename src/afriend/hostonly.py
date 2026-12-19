"""The host's own provider as the only ready one -- the same rule for every host.

The invoking harness is excluded from the roster by default under every host
(Claude Code, Codex, OpenCode, oh-my-pi, Kimi Code, Antigravity, ...). On a
machine where the host's provider is the *only* one ready, that default left
nothing to run and a plain report dead-ended with "no usable friends".

`report` applies no evidence rule, so it runs a fresh worker of the host's
provider instead -- the existing `--fresh-host-worker` semantics: a separately
launched execution, never the invoking session, with its shared provider
family disclosed -- and records that as a downgrade naming why. Judging modes
still refuse before a run directory exists, but the refusal names the ways
out that actually work for that host.
"""

from collections.abc import Callable, Mapping
from dataclasses import replace

from .adapters import Adapter, FriendSpec
from .authority import AuthorityPolicy
from .errors import NoFriendsError
from .providerconfig import ProviderPolicy
from .readiness import FriendReadiness, ReadinessState, assess_all

SAME_PROVIDER_POLICY = "distinct-sessions"


class HostOnlyError(NoFriendsError):
    """Nothing is ready except the host's own provider, which was excluded.

    A `NoFriendsError` so every caller that does not handle the case still
    refuses with exit 3 rather than crashing.
    """

    def __init__(self, message: str, host: str) -> None:
        super().__init__(message)
        self.host = host


def host_would_be_ready(
    registry: Mapping[str, Adapter],
    readiness: Mapping[str, FriendReadiness],
    host: str | None,
    provider_policy: ProviderPolicy,
    *,
    env: Mapping[str, str],
    which: Callable[[str], str | None],
    probe: Callable[[str], bool] | None = None,
    enforce: Callable[[Adapter], object] | None = None,
    authority_policy: AuthorityPolicy | None = None,
) -> bool:
    """Whether the host's provider was excluded only for being the host.

    Re-assesses that one provider with self-inclusion, so a host provider that
    is excluded *and* also missing, disabled or policy-blocked is not offered
    as a fallback it could never satisfy.
    """
    if host is None or host not in registry:
        return False
    row = readiness.get(host)
    if row is None or row.state is not ReadinessState.HOST_EXCLUDED:
        return False
    return host_provider_ready(
        registry,
        host,
        provider_policy,
        env=env,
        which=which,
        probe=probe,
        enforce=enforce,
        authority_policy=authority_policy,
    )


def host_provider_ready(
    registry: Mapping[str, Adapter],
    host: str | None,
    provider_policy: ProviderPolicy,
    *,
    env: Mapping[str, str],
    which: Callable[[str], str | None],
    probe: Callable[[str], bool] | None = None,
    enforce: Callable[[Adapter], object] | None = None,
    authority_policy: AuthorityPolicy | None = None,
) -> bool:
    """Whether the host's own provider could run as a fresh worker here."""
    if host is None or host not in registry:
        return False
    rows = assess_all(
        {host: registry[host]},
        provider_policy,
        env=env,
        which=which,
        probe=probe,
        include_self=True,
        host_provider=host,
        enforce=enforce,
        authority_policy=authority_policy,
    )
    assessed = rows[host]
    return assessed.ready or (
        assessed.state is ReadinessState.REACHABLE_UNCONFIGURED
        and registry[host].default_model is not None
    )


def host_only_message(host: str) -> str:
    return (
        f"no usable friends found: the only ready provider is {host}, the host "
        "running afriend, and afriend leaves the host out of its own roster unless "
        "--include-self is given"
    )


def promote_to_fresh_workers(specs: list[FriendSpec], host: str) -> list[FriendSpec]:
    """Mark the host-provider specs as separately launched fresh workers."""
    return [
        (
            replace(spec, fresh_host_worker=True, independent=True, host_self_review=False)
            if spec.cli == host
            else spec
        )
        for spec in specs
    ]


def fallback_note(host: str, *, named: bool = False) -> str:
    why = (
        f"every --friend named {host}, the host running afriend, without --include-self"
        if named
        else f"{host} is the only ready provider and it is the host running afriend"
    )
    return (
        f"host-only fallback: {why}, so report mode ran a fresh {host} worker (a separately "
        "launched execution, not the invoking session) instead of stopping with no "
        f"friends. It shares the host's provider family, so its findings are correlated "
        f"with the host's own view; install or enable a provider other than {host} for "
        "an independent review."
    )


def judging_refusal(host: str, mode: str, lenses: list[str], *, named: bool = False) -> str:
    """Name every way out that changes the outcome for this host."""
    lead = (
        f"no usable friends: every --friend named {host}, the host running afriend, which "
        "afriend leaves out of its own roster unless --include-self is given"
        if named
        else host_only_message(host)
    )
    first = lenses[0] if lenses else "LENS"
    second = lenses[1] if len(lenses) > 1 else "LENS2"
    sessions = (
        f"run two fresh {host} workers with `--host-provider {host} --friend "
        f"{host}:{first} --friend {host}:{second} --fresh-host-worker "
        f"--qualification-policy {SAME_PROVIDER_POLICY}` (weaker: both share the "
        "host's account, model and failure mode)"
    )
    return (
        f"{lead}. Mode {mode!r} judges claims and needs at least two "
        "independent friends, and the current harness never qualifies as one. Options: "
        f"install or enable a provider other than {host}; {sessions}; or use --mode "
        f"report, which runs one fresh {host} worker as a recorded downgrade."
    )


def selection_remedy(host: str, mode: str, lenses: list[str], *, source: str, fix: str) -> str:
    """The way out when a deliberate selection has no ready member but the
    host's own provider is ready.

    A configured roster or an explicit `--friend` list is the operator's
    choice, so it is never silently replaced by the host; the refusal names
    the command that would use the host's provider instead.
    """
    first = lenses[0] if lenses else "LENS"
    second = lenses[1] if len(lenses) > 1 else "LENS2"
    if mode == "report":
        command = (
            f"`--host-provider {host} --friend {host}:{first} --fresh-host-worker` for one "
            f"fresh {host} worker (a recorded downgrade: it shares the host's provider family)"
        )
    else:
        command = (
            f"`--host-provider {host} --friend {host}:{first} --friend {host}:{second} "
            f"--fresh-host-worker --qualification-policy {SAME_PROVIDER_POLICY}` for two "
            f"fresh {host} workers (weaker: both share the host's account, model and "
            "failure mode)"
        )
    return (
        f"The host's own provider, {host}, is ready but {source} does not use it. "
        f"Options: {command}; or {fix}."
    )
