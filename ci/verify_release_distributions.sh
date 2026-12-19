#!/usr/bin/env bash
# Build every distribution released from this repository and prove that the
# compatibility projects are dependency-only aliases of the real package.
set -euo pipefail

repo="$(cd "$(dirname "$0")/.." && pwd)"
version="$(tr -d '[:space:]' < "$repo/VERSION")"
scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT
if [ "$#" -eq 0 ]; then
    dist="$scratch/dist"
    mkdir -p "$dist"
elif [ "$#" -eq 1 ]; then
    mkdir -p "$1"
    dist="$(cd "$1" && pwd)"
else
    echo "usage: $0 [artifact-directory]" >&2
    exit 2
fi

# setuptools builds a wheel through <project>/build, a directory shared by every
# build of that project, so two concurrent runs (the test suite under
# `pytest -n auto`) delete files out from under each other. Each wheel is
# built in its own directory under $scratch instead, and the checkout's build/
# is never read or written.
build_dist() {
    local project="$1" name="$2"
    uv build --sdist --out-dir "$dist" "$project"
    uv build --wheel --out-dir "$dist" \
        -C--global-option=build -C--global-option="--build-base=$scratch/build/$name" "$project"
}
build_dist "$repo" afriend
build_dist "$repo/aliases/adversarial-friends" adversarial-friends
build_dist "$repo/aliases/afriends" afriends

test -f "$dist/afriend-${version}-py3-none-any.whl"
test -f "$dist/afriend-${version}.tar.gz"
test -f "$dist/adversarial_friends-${version}-py3-none-any.whl"
test -f "$dist/adversarial_friends-${version}.tar.gz"
test -f "$dist/afriends-${version}-py3-none-any.whl"
test -f "$dist/afriends-${version}.tar.gz"
count="$(find "$dist" -maxdepth 1 -type f \( -name '*.whl' -o -name '*.tar.gz' \) | wc -l | tr -d '[:space:]')"
test "$count" -eq 6

uvx --from twine==7.0.0 twine check --strict "$dist"/*

python3 - "$dist" "$version" <<'PY'
from __future__ import annotations

from email.parser import BytesParser
from pathlib import Path
import sys
import tarfile
import zipfile

dist = Path(sys.argv[1])
version = sys.argv[2]
for normalized_name in ("adversarial_friends", "afriends"):
    wheel = dist / f"{normalized_name}-{version}-py3-none-any.whl"
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        unexpected = [name for name in names if ".dist-info/" not in name]
        if unexpected:
            print(f"error: {wheel.name} contains runtime members: {unexpected}", file=sys.stderr)
            raise SystemExit(1)
        metadata_name = f"{normalized_name}-{version}.dist-info/METADATA"
        metadata = BytesParser().parsebytes(archive.read(metadata_name))
        license_name = f"{normalized_name}-{version}.dist-info/licenses/LICENSE"
        if license_name not in names:
            print(f"error: {wheel.name} does not ship {license_name}", file=sys.stderr)
            raise SystemExit(1)
    sdist = dist / f"{normalized_name}-{version}.tar.gz"
    with tarfile.open(sdist) as archive:
        if f"{normalized_name}-{version}/LICENSE" not in archive.getnames():
            print(f"error: {sdist.name} does not ship LICENSE", file=sys.stderr)
            raise SystemExit(1)
    if metadata.get_all("Requires-Dist") != [f"afriend=={version}"]:
        print(
            f"error: {wheel.name} must require exactly afriend=={version}; "
            f"got {metadata.get_all('Requires-Dist')}",
            file=sys.stderr,
        )
        raise SystemExit(1)
PY

smoke="$scratch/smoke"
mkdir -p "$smoke"
for distribution in afriend adversarial_friends afriends; do
    venv="$smoke/$distribution"
    uv venv "$venv"
    wheel="$dist/${distribution}-${version}-py3-none-any.whl"
    if [ "$distribution" = "afriend" ]; then
        uv pip install --python "$venv/bin/python" "$wheel"
    else
        uv pip install --python "$venv/bin/python" --no-index --find-links "$dist" "$wheel"
    fi
    reported="$(cd /tmp && "$venv/bin/afriend" --version)"
    test "$reported" = "afriend $version"
    (cd /tmp && "$venv/bin/python" - <<'PY'
import importlib.util

import afriend

assert afriend is not None
assert importlib.util.find_spec("afriends") is None
assert importlib.util.find_spec("adversarial_friends") is None
PY
    )
    test ! -e "$venv/bin/afriends"
    test ! -e "$venv/bin/adversarial-friends"
done

echo "ok: verified afriend, adversarial-friends, and afriends"
