#!/usr/bin/env bash
# Install the built wheel and run it. Building a wheel proves it packs;
# installing it proves it works -- and the two are not the same check. The
# version the CLI reports drifted two releases behind VERSION while the
# wheel metadata, the plugin manifests and VERSION itself all agreed,
# because nothing here ever ran the installed console script.
#
# Runs from a directory that is not the checkout, so an asset resolved by
# accident from the source tree cannot pass for one that shipped.
set -euo pipefail

repo=$(cd "$(dirname "$0")/.." && pwd)
EXPECTED_VERSION="$(tr -d '[:space:]' < "$repo/VERSION")"

scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT

# Always build without stale setuptools build/lib state: the build directory is
# our own, not the checkout's shared build/. Reusing dist/*.whl can silently
# test a stale release after VERSION changes.
uv build --wheel --out-dir "$scratch/dist" \
    -C--global-option=build -C--global-option="--build-base=$scratch/build" "$repo"

venv="$scratch/venv"
uv venv "$venv"
VIRTUAL_ENV="$venv" uv pip install --quiet "$scratch"/dist/*.whl

reported="$(cd /tmp && "$venv/bin/afriend" --version)"
if [ "$reported" != "afriend $EXPECTED_VERSION" ]; then
  echo "error: installed CLI reports '$reported', VERSION says '$EXPECTED_VERSION'" >&2
  exit 1
fi

# Doctor reads the packaged adapters. From /tmp there is no checkout to fall
# back on, so a missing adapter file shows up here rather than at a user's
# first run.
#
# Its exit code is deliberately NOT the assertion: `doctor` returns 3 when
# no agent CLI is installed, which is correct and is exactly what a CI
# runner reports. What proves the package data shipped is that it can name
# every adapter -- those names exist only in the packaged .toml files.
adapters=()
for adapter_file in "$repo"/src/afriend/assets/adapters/*.toml; do
  adapters+=("$(basename "$adapter_file" .toml)")
done
if [ "${#adapters[@]}" -eq 0 ]; then
  echo "error: no adapter manifests found under $repo/src/afriend/assets/adapters" >&2
  exit 1
fi

doctor_out="$(cd /tmp && "$venv/bin/afriend" doctor || true)"
for adapter in "${adapters[@]}"; do
  if ! grep -q "^$adapter " <<<"$doctor_out"; then
    echo "error: 'afriend doctor' did not report adapter '$adapter' from outside the checkout" >&2
    echo "$doctor_out" >&2
    exit 1
  fi
done

# `afriend skills update` refreshes host harnesses from the installed CLI's own
# package data. Materialize it from outside the checkout and require exactly
# the plugins/ tree host loaders read, so a manifest or skill file the wheel
# forgot fails here rather than in a user's harness.
payload_home="$scratch/payload-data"
(cd /tmp && XDG_DATA_HOME="$payload_home" AFRIEND_SKILLS_CHECK=0 \
  "$venv/bin/python" -I - "$repo/plugins" <<'PY'
import os
from pathlib import Path
import sys

from afriend import pluginpayload

payload = pluginpayload.describe(os.environ)
pluginpayload.materialize(payload)
plugins = Path(sys.argv[1])

def tree(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}

shipped = tree(payload.current)
shipped.pop(".agents/plugins/marketplace.json")
expected = tree(plugins)
if shipped != expected:
    print("error: the installed wheel's skill payload differs from plugins/:", file=sys.stderr)
    for name in sorted(shipped.keys() ^ expected.keys()):
        print(f"  only in {'wheel' if name in shipped else 'plugins/'}: {name}", file=sys.stderr)
    for name in sorted(n for n in shipped.keys() & expected.keys() if shipped[n] != expected[n]):
        print(f"  content differs: {name}", file=sys.stderr)
    sys.exit(1)
PY
)

# The no-install entry point, which the README documents separately.
(cd /tmp && "$venv/bin/python" -m afriend --help >/dev/null)

echo "ok: installed wheel reports $reported and runs outside the checkout"
