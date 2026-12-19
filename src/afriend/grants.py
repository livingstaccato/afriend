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
user wrote. On resume the flags must be repeated exactly (runmeta_restore),
the user configuration is re-read, and the profile's grants are NOT
re-applied: a resumed run's profile is provenance read from run.json, which
must never confer authority.
"""

import argparse
from collections.abc import Iterable, Mapping
import dataclasses

from . import providerconfig, reviewprofiles, sessionconfig
from .authority import (
    GRANT_SOURCE_PROFILE_PREFIX,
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
    """Flags (or a resume's re-asserted flags) plus every standing grant."""
    base = getattr(args, "_resume_authority_policy", None)
    resumed = base is not None
    if base is None:
        base = AuthorityPolicy.from_grants(getattr(args, "allow_external_tools", []), registry)
    policy = provider_policy if provider_policy is not None else providerconfig.load(registry)
    profile_grants = () if resumed else getattr(args, "_profile_external_tools", ())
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
