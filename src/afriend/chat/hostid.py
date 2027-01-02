"""Who is calling: the host harness and its own conversation, from the environment.

A host that exports an ID for the conversation it runs lets afriend tell one
conversation from the next without being handed a session ID. Only a hash of
that ID is stored. A host that exports none still works with an explicit
join and `--session`.
"""

from collections.abc import Mapping
import os

from .. import readiness
from .rooms import host_key

# host -> the variables that hold its conversation ID, first match wins.
CONVERSATION_ENV: dict[str, tuple[str, ...]] = {
    "claude": ("CLAUDE_CODE_SESSION_ID",),
    "codex": ("CODEX_THREAD_ID",),
    "agy": ("ANTIGRAVITY_CONVERSATION_ID",),
    "kimi": ("KIMI_CODE_SESSION_ID",),
    "opencode": ("OPENCODE_SESSION_ID",),
    # oh-my-pi kept Pi's name for it. Their own markers tell them apart.
    "omp": ("PI_SESSION_ID",),
    "pi": ("PI_SESSION_ID",),
}
_MAX_ID = 256


def binding(host: str, conversation: object) -> str | None:
    """The stored form of a host's conversation ID, or None for an unusable one."""
    if not isinstance(conversation, str):
        return None
    value = conversation.strip()
    if not value or len(value) > _MAX_ID or not value.isprintable():
        return None
    return host_key(host, value)


def _exported(host: str, env: Mapping[str, str]) -> str | None:
    for variable in CONVERSATION_ENV.get(host, ()):
        found = binding(host, env.get(variable))
        if found:
            return found
    return None


def identify(env: Mapping[str, str] | None = None) -> tuple[str | None, str | None]:
    """The detected harness and the binding for its conversation, either may be None."""
    source = os.environ if env is None else env
    host = readiness.detect_host(source)
    exported = {
        variable
        for name, variables in CONVERSATION_ENV.items()
        for variable in variables
        if binding(name, source.get(variable))
    }
    both_pis = bool(source.get("OMPCODE") and source.get("PI_CODING_AGENT"))
    if len(exported) > 1 or both_pis:
        # One agent started inside another inherits the outer one's variables.
        # Binding by them would let it act as the conversation that started it.
        return host, None
    return host, _exported(host, source) if host else None
