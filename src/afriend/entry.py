"""Where the `afriend` command starts.

A host runs the chat hook after every tool call. Loading the whole command
line for it takes several times as long as the work, so it is handled first.
"""

import sys


def main() -> int:
    argv = sys.argv[1:]
    if argv[:3] == ["chat", "notice", "--hook"] and len(argv) == 4:
        from .chat import hook

        if argv[3] in hook.EVENTS:
            return hook.main(argv[3])
    from .cli import main as command_line

    return command_line(argv)
