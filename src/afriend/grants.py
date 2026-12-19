"""The effective external-tool authority for one run, and where it came from.

Three sources can grant a provider its own MCP servers, plugins and tools,
all of them the operator's:

1. this run's `--allow-external-tools` flags (including '*');
2. a standing grant in the user-level provider configuration
   (`afriend providers allow-external-tools NAME`);
3. the selected custom review profile's `allow_external_tools` list.

They are unioned; a grant's recorded source is the first of those that names
it. None of them is ever read from the repository under review, and a host
agent never grants on the user's behalf -- it can only pass on a flag the
user wrote.

A resume uses exactly the grants the run recorded, whatever their source, and
nothing granted since (`resumed_grants`): the flags must be repeated on the
resume command line (runmeta_restore), and each recorded standing grant must
still be held by the source it names. run.json is the record, never the
authority: a grant the user configuration or the profile has since withdrawn
refuses the resume rather than being restored from the file.
"""

import argparse
from collections.abc import Iterable, Mapping
import dataclasses

from . import providerconfig, reviewprofiles, sessionconfig
from .authority import (
    GRANT_SOURCE_PROFILE_PREFIX,
    GRANT_SOURCE_RUN_FLAG,
    GRANT_SOURCE_USER_CONFIG,
    AuthorityPolicy,
)
from .errors import UsageError


def standing_grants(
    known: Iterable[str],
    provider_policy: providerconfig.ProviderPolicy,
    profile_name: str | None,
    profile_grants: Iterable[str],
) -> tuple[tuple[str, str], ...]:
    """(provider, source) pairs from user configuration, then the profile."""
    known_names = set(known)
    pairs = [(name, GRANT_SOURCE_USER_CONFIG) for name in provider_policy.external_tool_grants()]
    profile_list = list(profile_grants)
    unknown = sorted(set(profile_list) - known_names)
    if unknown:
        raise UsageError(
            f"review profile {profile_name!r} grants external tools to unknown "
            f"provider(s) {unknown}; known: {sorted(known_names)}"
        )
    source = f"{GRANT_SOURCE_PROFILE_PREFIX}{profile_name}"
    pairs += [(name, source) for name in profile_list]
    return tuple(pairs)


def effective_policy(
    args: argparse.Namespace,
    registry: Mapping[str, object],
    provider_policy: providerconfig.ProviderPolicy | None = None,
) -> AuthorityPolicy:
    """Flags plus every standing grant -- or, on a resume, exactly the grants
    the run recorded (runmeta_restore built that policy)."""
    resumed = getattr(args, "_resume_authority_policy", None)
    if isinstance(resumed, AuthorityPolicy):
        return resumed
    base = AuthorityPolicy.from_grants(getattr(args, "allow_external_tools", []), registry)
    policy = provider_policy if provider_policy is not None else providerconfig.load(registry)
    profile_grants = getattr(args, "_profile_external_tools", ())
    standing = standing_grants(registry, policy, getattr(args, "profile", None), profile_grants)
    return dataclasses.replace(base, standing_grants=standing)


def default_profile_grants() -> tuple[str | None, tuple[str, ...]]:
    """The default profile's name and grants: what a run with no --profile uses."""
    config = sessionconfig.load()
    profile = reviewprofiles.resolve(config.default_profile, config.profiles)
    if profile is None:
        return config.default_profile, ()
    raw = profile.settings.get("allow_external_tools", ())
    grants = tuple(raw) if isinstance(raw, (list, tuple)) else ()
    return profile.name, tuple(str(name) for name in grants)


def default_run_policy(
    registry: Mapping[str, object],
    provider_policy: providerconfig.ProviderPolicy,
) -> AuthorityPolicy:
    """The authority a plain `afriend run` would have here: standing grants only."""
    profile_name, grants = default_profile_grants()
    return AuthorityPolicy(
        standing_grants=standing_grants(registry, provider_policy, profile_name, grants)
    )


def _profile_grants(profile_name: str) -> tuple[str, ...] | None:
    """A user-level profile's current grants, or None if it no longer exists."""
    config = sessionconfig.load()
    profile = reviewprofiles.resolve(profile_name, config.profiles)
    if profile is None:
        return None
    raw = profile.settings.get("allow_external_tools", ())
    return tuple(str(name) for name in raw) if isinstance(raw, (list, tuple)) else ()


def resumed_grants(
    recorded: Mapping[str, str],
    registry: Mapping[str, object],
) -> tuple[tuple[str, str], ...]:
    """The standing grants a resume restores: the run's recorded ones, each
    still held by its source. Run-flag grants are checked separately (they
    must be repeated); anything granted since the run started is left out."""
    current_user = set(providerconfig.load(registry).external_tool_grants())
    pairs: list[tuple[str, str]] = []
    for name, source in sorted(recorded.items()):
        if source == GRANT_SOURCE_RUN_FLAG:
            continue
        if source == GRANT_SOURCE_USER_CONFIG:
            held = name in current_user
        elif source.startswith(GRANT_SOURCE_PROFILE_PREFIX):
            profile = _profile_grants(source.removeprefix(GRANT_SOURCE_PROFILE_PREFIX))
            held = profile is not None and name in profile
        else:
            raise UsageError(f"cannot resume: unknown external-tool grant source {source!r}")
        if not held:
            raise UsageError(
                f"cannot resume: this run's external-tool grant for {name} came from "
                f"the {source}, which no longer grants it; restore that grant, or "
                "start a new run"
            )
        pairs.append((name, source))
    return tuple(pairs)


def resume_notice(policy: AuthorityPolicy) -> str:
    """What a resumed run says about its grants."""
    sources = policy.grant_sources()
    if not sources:
        return "resume: no external-tool grants, as recorded in this run"
    named = ", ".join(f"{name} ({source})" for name, source in sources.items())
    return (
        f"resume: external-tool grants exactly as recorded in this run: {named}; "
        "grants made since the run started are not applied"
    )
