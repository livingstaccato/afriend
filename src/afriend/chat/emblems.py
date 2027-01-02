"""The emoji a conversation is shown with, in front of its name.

It follows from the name where afriend knows one that fits. Any other name
gets one that is always the same for it. A conversation may choose its own,
as long as it shows a thing, a plant or an animal: a face, a hand, a person, a
heart or a flag would read as something the peer feels or means.
"""

import hashlib
import unicodedata

THEMES = {
    "aster": "🌼",
    "birch": "🌳",
    "cedar": "🌲",
    "clover": "🍀",
    "dune": "🐪",
    "ember": "🔥",
    "fern": "🌿",
    "finch": "🐤",
    "hazel": "🌰",
    "iris": "🌷",
    "jade": "💎",
    "juniper": "🫐",
    "kite": "🪁",
    "lark": "🎶",
    "maple": "🍁",
    "moss": "🐸",
    "olive": "🫒",
    "otter": "🦦",
    "pearl": "🦪",
    "pip": "🌱",
    "robin": "🐦",
    "sage": "🍃",
    "willow": "🎋",
    "wren": "🪶",
}
# For any other name. None of these is a theme above.
POOL = tuple(
    "🦊🐙🦉🐝🦋🐢🐳🦀🐌🦔🦫🦜🌵🌻🍄🍋🍒🥝🥥🌽🌙🪐🌊⚡🌈🧊🧭🔭🔔🧩🎲🎯🎻🥁🎨🧵🪴🏮🧲🔮🛶🚀⚓⏰🔑"
)

# Code points that show emotions, hands and bodies, people or hearts.
_REFUSED = (
    (0x1F385, 0x1F385),
    (0x1F3C2, 0x1F3C4),
    (0x1F3C7, 0x1F3C7),
    (0x1F3CA, 0x1F3CC),
    (0x1F3FB, 0x1F3FF),
    (0x1F440, 0x1F450),
    (0x1F464, 0x1F483),
    (0x1F485, 0x1F487),
    (0x1F48B, 0x1F48C),
    (0x1F48F, 0x1F48F),
    (0x1F491, 0x1F491),
    (0x1F493, 0x1F49F),
    (0x1F4A2, 0x1F4A2),
    (0x1F4A4, 0x1F4A4),
    (0x1F4AA, 0x1F4AA),
    (0x1F574, 0x1F575),
    (0x1F57A, 0x1F57A),
    (0x1F590, 0x1F596),
    (0x1F5A4, 0x1F5A4),
    (0x1F5E3, 0x1F5E3),
    (0x1F600, 0x1F64F),
    (0x1F6A3, 0x1F6A3),
    (0x1F6B4, 0x1F6B6),
    (0x1F6C0, 0x1F6C0),
    (0x1F6CC, 0x1F6CC),
    (0x1F90C, 0x1F93E),
    (0x1F970, 0x1F97A),
    (0x1F9B4, 0x1F9BB),
    (0x1F9CD, 0x1F9DF),
    (0x1F9E0, 0x1F9E1),
    (0x1FA75, 0x1FA77),
    (0x1FAC0, 0x1FAC5),
    (0x1FAE0, 0x1FAFF),
    (0x261D, 0x261D),
    (0x2639, 0x263A),
    (0x270A, 0x270D),
    (0x2763, 0x2764),
)
_FLAGS = "🏁🚩🎌🏴"


def allowed(value: object) -> bool:
    """One emoji, two columns wide in every terminal, that shows none of the above."""
    if not isinstance(value, str) or len(value) != 1 or value in _FLAGS:
        return False
    point = ord(value)
    return (
        unicodedata.category(value) == "So"
        and unicodedata.east_asian_width(value) == "W"
        and (point >= 0x1F300 or 0x231A <= point < 0x2E80)
        and not any(low <= point <= high for low, high in _REFUSED)
    )


def choose(name: str, taken: set[str] | None = None) -> str:
    """The emoji for a name, or the next free one when a peer in the room has it."""
    used = taken or set()
    theme = THEMES.get(name.casefold().rstrip("-0123456789"))
    if theme and theme not in used:
        return theme
    digest = hashlib.sha256(name.casefold().encode()).digest()
    start = int.from_bytes(digest[:8], "big") % len(POOL)
    ring = POOL[start:] + POOL[:start]
    return next((emoji for emoji in ring if emoji not in used), ring[0])
