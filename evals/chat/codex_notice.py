"""Compatibility entry point for the original Codex-only idle check."""

import sys

from notice import main

if __name__ == "__main__":
    if sys.argv[1:] != ["--live"]:
        raise SystemExit("Pass --live to open a new Codex thread and pay for two turns.")
    sys.exit(main(["--live", "codex"]))
