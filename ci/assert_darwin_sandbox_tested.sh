#!/usr/bin/env bash
# Require real per-node Seatbelt containment PASS evidence on macOS -- the
# counterpart of assert_sandbox_tested.sh. tests/test_sandbox_darwin.py is
# marked darwin_only, so anywhere else (or if sandbox-exec ever stops running
# there) these would skip, and a skip looks exactly like a pass.
set -euo pipefail

uv run python -m pytest -p ci.darwin_containment_gate \
  tests/test_sandbox_darwin.py tests/test_sandbox.py -q -rs

echo "macOS containment tests ran."
