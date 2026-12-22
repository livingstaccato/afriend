"""The skill payload the installed CLI carries, and its managed copy on disk.

`afriend skills update` refreshes host harnesses from the CLI's own package
data, never from a checkout. These tests pin that the package data alone
rebuilds exactly the `plugins/` tree host loaders read, and that the managed
copy under `$XDG_DATA_HOME/afriend/plugins/` is versioned and switched
atomically.
"""

import json
from pathlib import Path

import pytest

from afriend import __version__, pluginpayload

REPO = Path(__file__).resolve().parents[1]


def _tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def test_the_packaged_payload_is_exactly_the_plugins_tree_plus_a_codex_marketplace():
    files = pluginpayload.payload_files()
    expected = _tree(REPO / "plugins")
    codex = files.pop(".agents/plugins/marketplace.json")
    assert files == expected
    marketplace = json.loads(codex)
    assert marketplace["name"] == pluginpayload.MARKETPLACE_NAME
    assert marketplace["plugins"][0]["source"] == {"source": "local", "path": "./afriend"}


def test_every_packaged_manifest_carries_the_cli_version():
    files = pluginpayload.payload_files()
    for name in (
        ".claude-plugin/marketplace.json",
        "afriend/.claude-plugin/plugin.json",
        "afriend/.codex-plugin/plugin.json",
        "afriend/.kimi-plugin/plugin.json",
    ):
        assert json.loads(files[name])["version"] == __version__, name


def test_the_data_root_follows_xdg_data_home(tmp_path):
    env = {"XDG_DATA_HOME": str(tmp_path / "data")}
    assert pluginpayload.data_root(env) == tmp_path / "data" / "afriend" / "plugins"


def test_the_data_root_defaults_under_local_share(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))  # what Path.home() reads on Windows
    assert pluginpayload.data_root({}) == tmp_path / ".local/share/afriend/plugins"


def test_materialize_writes_a_versioned_copy_and_points_current_at_it(tmp_path):
    payload = pluginpayload.describe({"XDG_DATA_HOME": str(tmp_path)})
    assert not payload.version_dir.exists(), "describing writes nothing"

    assert pluginpayload.materialize(payload) is True

    assert payload.version_dir.name.startswith(f"{__version__}-")
    assert _tree(payload.version_dir) == pluginpayload.payload_files()
    assert payload.current.resolve() == payload.version_dir.resolve()
    assert (payload.current / "afriend" / "skills" / "review" / "SKILL.md").is_file()
    assert not [p for p in payload.root.iterdir() if p.name.startswith(".tmp")]


def test_materialize_is_idempotent(tmp_path):
    payload = pluginpayload.describe({"XDG_DATA_HOME": str(tmp_path)})
    assert pluginpayload.materialize(payload) is True
    assert pluginpayload.materialize(payload) is False
    assert sorted(p.name for p in (payload.root / "versions").iterdir()) == [
        payload.version_dir.name
    ]


def test_a_new_payload_repoints_current_and_keeps_the_old_version(tmp_path, monkeypatch):
    env = {"XDG_DATA_HOME": str(tmp_path)}
    old = pluginpayload.describe(env)
    pluginpayload.materialize(old)
    original = pluginpayload.payload_files

    def changed():
        files = original()
        files["afriend/skills/review/SKILL.md"] += b"\nchanged\n"
        return files

    monkeypatch.setattr(pluginpayload, "payload_files", changed)
    new = pluginpayload.describe(env)
    assert new.version_dir != old.version_dir
    assert pluginpayload.materialize(new) is True
    assert new.current.resolve() == new.version_dir.resolve()
    assert old.version_dir.is_dir(), "a host may still be loading the old copy"


def test_current_is_repointed_where_a_directory_symlink_cannot_be_replaced(tmp_path, monkeypatch):
    """Windows refuses `os.replace` onto a directory symlink (WinError 5)."""
    env = {"XDG_DATA_HOME": str(tmp_path)}
    old = pluginpayload.describe(env)
    pluginpayload.materialize(old)
    original_files, original_replace = pluginpayload.payload_files, Path.replace

    def changed():
        files = original_files()
        files["afriend/skills/review/SKILL.md"] += b"\nchanged\n"
        return files

    def windows_replace(self, target):
        if Path(target).is_symlink():
            raise PermissionError(5, "Access is denied")
        return original_replace(self, target)

    monkeypatch.setattr(pluginpayload, "payload_files", changed)
    monkeypatch.setattr(Path, "replace", windows_replace)
    new = pluginpayload.describe(env)
    assert pluginpayload.materialize(new) is True
    assert new.current.is_symlink()
    assert new.current.resolve() == new.version_dir.resolve()
    assert not [p for p in new.root.iterdir() if p.name.startswith(".tmp")]


@pytest.mark.posix_only(reason="exercises the symlink-free fallback on a POSIX filesystem")
def test_without_symlinks_current_is_a_swapped_real_directory(tmp_path, monkeypatch):
    def no_symlinks(*_args, **_kwargs):
        raise OSError("symlinks unsupported")

    monkeypatch.setattr(Path, "symlink_to", no_symlinks)
    payload = pluginpayload.describe({"XDG_DATA_HOME": str(tmp_path)})
    pluginpayload.materialize(payload)
    assert payload.current.is_dir() and not payload.current.is_symlink()
    assert _tree(payload.current) == pluginpayload.payload_files()


@pytest.mark.posix_only(reason="exercises the symlink-free fallback on a POSIX filesystem")
def test_a_failed_directory_swap_puts_the_old_current_back(tmp_path, monkeypatch):
    """The old `current` is moved aside first; if the new one then cannot be
    renamed in, the old one must come back rather than be deleted."""

    def no_symlinks(*_args, **_kwargs):
        raise OSError("symlinks unsupported")

    monkeypatch.setattr(Path, "symlink_to", no_symlinks)
    env = {"XDG_DATA_HOME": str(tmp_path)}
    old = pluginpayload.describe(env)
    pluginpayload.materialize(old)
    before = _tree(old.current)
    original_files, original_rename = pluginpayload.payload_files, Path.rename

    def changed():
        files = original_files()
        files["afriend/skills/review/SKILL.md"] += b"\nchanged\n"
        return files

    def failing_rename(self, target):
        if self.name.startswith(".tmp-current-") and Path(target) == old.current:
            raise PermissionError(5, "Access is denied")
        return original_rename(self, target)

    monkeypatch.setattr(pluginpayload, "payload_files", changed)
    monkeypatch.setattr(Path, "rename", failing_rename)
    with pytest.raises(PermissionError):
        pluginpayload.materialize(pluginpayload.describe(env))
    assert _tree(old.current) == before, "the old working copy is back in place"
    assert [p.name for p in old.root.iterdir() if p.name.startswith(".")] == [".lock"]
