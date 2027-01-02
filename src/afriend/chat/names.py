"""Words a conversation answers to when it chose no name.

The pool is the user's own: a `chat-names` file in afriend's user
configuration directory, one word per line. It is never read from a
repository, so a checkout under review cannot steer what a peer is called.
"""

import hashlib
from pathlib import Path
import re
import secrets

from ..configstore import user_config_dir

DEFAULT = (
    "aster",
    "birch",
    "cedar",
    "clover",
    "dune",
    "ember",
    "fern",
    "finch",
    "hazel",
    "iris",
    "jade",
    "juniper",
    "kite",
    "lark",
    "maple",
    "moss",
    "olive",
    "otter",
    "pearl",
    "pip",
    "robin",
    "sage",
    "willow",
    "wren",
)
_WORD = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,63}")
_ID = re.compile(r"[ps]_[a-f0-9]{32}")
_MAX_BYTES = 64 * 1024


def pool(path: Path | None = None) -> tuple[str, ...]:
    """The user's words, or the built-in ones when there is no usable file."""
    source = path if path is not None else user_config_dir() / "chat-names"
    try:
        with source.open("rb") as stream:
            text = stream.read(_MAX_BYTES).decode("utf-8")
    except (OSError, UnicodeError):
        return DEFAULT
    words = dict.fromkeys(
        word
        for line in text.splitlines()
        if (word := line.strip()) and _WORD.fullmatch(word) and not _ID.fullmatch(word)
    )
    return tuple(words) or DEFAULT


def pick(words: tuple[str, ...], taken: set[str], seed: str | None) -> str:
    """A free word. The same seed starts at the same word every time.

    The seed is a conversation's private binding. Only its position in the
    pool leaves this function, which says nothing about the binding itself.
    """
    used = {name.casefold() for name in taken}
    if seed is None:
        start = secrets.randbelow(len(words))
    else:
        digest = hashlib.sha256(("afriend chat name:" + seed).encode()).digest()
        start = int.from_bytes(digest[:8], "big") % len(words)
    for offset in range(len(words)):
        word = words[(start + offset) % len(words)]
        if word.casefold() not in used:
            return word
    index = 2
    while f"{words[start]}-{index}".casefold() in used:
        index += 1
    return f"{words[start]}-{index}"
