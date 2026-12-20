#!/usr/bin/env python3
"""Verify or safely materialize the composite afriend plugin skills and manifests.

Both come from package data under src/afriend/assets/: the skills from the
entrypoint/runtime projection below, the host manifests from
assets/manifests/. The installed CLI rebuilds the same tree for
`afriend skills update` (src/afriend/pluginpayload.py), so the checkout's
plugins/ and what a wheel ships cannot drift apart.
"""

from __future__ import annotations

from pathlib import Path
import shutil
import sys
import tempfile

REPO = Path(__file__).resolve().parents[1]
ASSETS = REPO / "src" / "afriend" / "assets"
PLUGINS = REPO / "plugins"
PLUGIN_ROOT = PLUGINS / "afriend"
SKILLS = PLUGIN_ROOT / "skills"
# Packaged manifest -> its place under plugins/. Must equal
# afriend.pluginpayload.MANIFESTS (tests/test_plugin_sync.py checks).
MANIFESTS: dict[str, str] = {
    "claude-marketplace.json": ".claude-plugin/marketplace.json",
    "claude-plugin.json": "afriend/.claude-plugin/plugin.json",
    "codex-plugin.json": "afriend/.codex-plugin/plugin.json",
    "kimi-plugin.json": "afriend/.kimi-plugin/plugin.json",
}


def project_tree(source: Path, destination: Path) -> dict[Path, bytes]:
    """Return source bytes mapped under a relative plugin destination.

    Canonical packaging data must be regular files and directories: following a
    symlink here could copy material outside the reviewed source tree.
    """
    if source.is_symlink():
        raise ValueError(f"canonical source is a symlink: {source}")
    files: dict[Path, bytes] = {}
    for path in source.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"canonical source contains a symlink: {path}")
        if path.is_file() and path.name != "__init__.py" and "__pycache__" not in path.parts:
            files[destination / path.relative_to(source)] = path.read_bytes()
    return files


def expected_plugin_files() -> dict[Path, bytes]:
    expected = project_tree(ASSETS / "entrypoints", Path())
    # Shared review material lands under the skill that dispatches reviews.
    # It used to land under an `afriend` skill whose name doubled the plugin's,
    # producing `/afriend:afriend`; that skill is gone and `review` is the
    # primary entry, so the lenses, adapters and harness prompts live with it.
    expected |= project_tree(ASSETS / "adapters", Path("review/adapters"))
    expected |= project_tree(ASSETS / "harnesses", Path("review/harnesses"))
    expected |= project_tree(ASSETS / "lenses", Path("review/lenses"))
    return expected


def collect(root: Path) -> dict[Path, bytes]:
    if not root.is_dir():
        return {}
    files: dict[Path, bytes] = {}
    for path in root.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"plugin skills tree contains a symlink: {path}")
        if path.is_file() and path.name != "__init__.py":
            files[path.relative_to(root)] = path.read_bytes()
    return files


def report_difference(actual: dict[Path, bytes], expected: dict[Path, bytes]) -> int:
    missing = sorted(expected.keys() - actual.keys())
    unexpected = sorted(actual.keys() - expected.keys())
    differing = sorted(
        path for path in expected.keys() & actual.keys() if expected[path] != actual[path]
    )
    if not (missing or unexpected or differing):
        return 0
    print("plugin skills are out of sync:", file=sys.stderr)
    for heading, paths in (
        ("missing", missing),
        ("unexpected", unexpected),
        ("content differs", differing),
    ):
        if paths:
            print(f"  {heading}:", file=sys.stderr)
            print(*(f"    {path}" for path in paths), sep="\n", file=sys.stderr)
    return 1


def copy_expected(expected: dict[Path, bytes]) -> int:
    """Stage and validate, then replace skills with rollback on rename failure."""
    plugin_root = PLUGIN_ROOT.resolve()
    if not plugin_root.is_dir() or SKILLS.is_symlink():
        print("error: plugin skills target is unsafe", file=sys.stderr)
        return 2
    if SKILLS.exists() and not SKILLS.is_dir():
        print("error: plugin skills target is not a directory", file=sys.stderr)
        return 2
    stage_parent = Path(tempfile.mkdtemp(prefix=".skills-stage-", dir=plugin_root))
    backup: Path | None = None
    try:
        staged = stage_parent / "skills"
        for relative, payload in expected.items():
            target = staged / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(payload)
        if report_difference(collect(staged), expected):
            return 2
        if SKILLS.exists():
            backup = Path(tempfile.mkdtemp(prefix=".skills-backup-", dir=plugin_root))
            backup.rmdir()
            SKILLS.replace(backup)
        try:
            staged.replace(SKILLS)
        except OSError:
            if backup is not None and backup.exists() and not SKILLS.exists():
                backup.replace(SKILLS)
            raise
        if backup is not None:
            shutil.rmtree(backup)
        return report_difference(collect(SKILLS), expected)
    finally:
        shutil.rmtree(stage_parent, ignore_errors=True)


def _manifest_pairs() -> list[tuple[Path, Path]]:
    return [
        (ASSETS / "manifests" / name, PLUGINS / destination)
        for name, destination in MANIFESTS.items()
    ]


def check_manifests() -> int:
    """1 when a plugins/ manifest differs from its packaged source."""
    drifted = []
    for source, target in _manifest_pairs():
        if target.is_symlink():
            raise ValueError(f"plugin manifest is a symlink: {target}")
        if not target.is_file() or target.read_bytes() != source.read_bytes():
            drifted.append(target.relative_to(PLUGINS))
    if not drifted:
        return 0
    print("plugin manifests differ from src/afriend/assets/manifests/:", file=sys.stderr)
    print(*(f"    {path.as_posix()}" for path in drifted), sep="\n", file=sys.stderr)
    return 1


def copy_manifests() -> int:
    """Write each packaged manifest to its plugins/ place, atomically."""
    for source, target in _manifest_pairs():
        if target.is_symlink():
            raise ValueError(f"plugin manifest is a symlink: {target}")
        target.parent.mkdir(parents=True, exist_ok=True)
        staged = target.with_name(f".{target.name}.stage")
        staged.write_bytes(source.read_bytes())
        staged.replace(target)
    return check_manifests()


def main(argv: list[str]) -> int:
    if argv not in ([], ["--copy"]):
        print("usage: check_plugin_sync.py [--copy]", file=sys.stderr)
        return 2
    try:
        expected = expected_plugin_files()
        if not argv and SKILLS.is_symlink():
            raise ValueError(f"plugin skills target is a symlink: {SKILLS}")
        if argv:
            return copy_expected(expected) or copy_manifests()
        return max(report_difference(collect(SKILLS), expected), check_manifests())
    except (OSError, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
