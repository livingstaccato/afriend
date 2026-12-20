import importlib.util
from pathlib import Path

import pytest


def _module():
    path = Path(__file__).resolve().parents[1] / "scripts" / "check_plugin_sync.py"
    spec = importlib.util.spec_from_file_location("plugin_sync", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_project_tree_rejects_canonical_symlinks(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "inside.md").write_text("inside")
    try:
        (source / "link.md").symlink_to(source / "inside.md")
    except OSError:
        pytest.skip("symlinks unsupported")
    with pytest.raises(ValueError, match="symlink"):
        _module().project_tree(source, Path())


def test_copy_rejects_literal_skills_symlink_without_touching_victim(tmp_path, monkeypatch):
    module = _module()
    plugin = tmp_path / "plugin"
    plugin.mkdir()
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep").write_text("safe")
    skills = plugin / "skills"
    try:
        skills.symlink_to(victim, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unsupported")
    monkeypatch.setattr(module, "PLUGIN_ROOT", plugin)
    monkeypatch.setattr(module, "SKILLS", skills)
    assert module.copy_expected({Path("afriend/SKILL.md"): b"new"}) == 2
    assert (victim / "keep").read_text() == "safe"


def test_copy_rolls_back_when_staged_replace_fails(tmp_path, monkeypatch):
    module = _module()
    plugin = tmp_path / "plugin"
    skills = plugin / "skills"
    (skills / "afriend").mkdir(parents=True)
    old = skills / "afriend" / "SKILL.md"
    old.write_text("old")
    monkeypatch.setattr(module, "PLUGIN_ROOT", plugin)
    monkeypatch.setattr(module, "SKILLS", skills)
    original_replace = Path.replace

    def fail_stage_replace(self, target):
        if self.name == "skills" and self.parent.name.startswith(".skills-stage-"):
            raise OSError("injected stage failure")
        return original_replace(self, target)

    monkeypatch.setattr(Path, "replace", fail_stage_replace)
    with pytest.raises(OSError, match="injected"):
        module.copy_expected({Path("afriend/SKILL.md"): b"new"})
    assert old.read_text() == "old"
    assert not list(plugin.glob(".skills-stage-*"))
    assert not list(plugin.glob(".skills-backup-*"))


def test_a_sync_copy_replaces_skills_and_leaves_a_sibling_manifest_alone(tmp_path, monkeypatch):
    """The success path of the destructive half of `make plugin-sync-copy`.

    Both surviving copy_expected tests exercise failures -- a refused
    symlink and a rollback -- so nothing asserted that a copy returns 0,
    that the expected bytes land, or that the wholesale replacement stops at
    the skills/ boundary. `.claude-plugin/` and `.codex-plugin/` are the
    hand-maintained manifests living beside it; if a refactor ever widened
    the staged replacement from SKILLS to PLUGIN_ROOT, copy would delete
    them, verify would still report 0 because it only diffs skills/, and the
    breakage would surface as a plugin that will not install.
    """
    module = _module()
    plugin = tmp_path / "plugin"
    manifest = plugin / ".claude-plugin" / "plugin.json"
    manifest.parent.mkdir(parents=True)
    manifest.write_text('{"name": "afriend"}')
    stale = plugin / "skills" / "review" / "gone.md"
    stale.parent.mkdir(parents=True)
    stale.write_text("stale")
    monkeypatch.setattr(module, "PLUGIN_ROOT", plugin)
    monkeypatch.setattr(module, "SKILLS", plugin / "skills")

    assert module.copy_expected({Path("review/SKILL.md"): b"new"}) == 0

    assert (plugin / "skills" / "review" / "SKILL.md").read_bytes() == b"new"
    assert not stale.exists(), "a copy replaces the tree wholesale"
    assert manifest.read_text() == '{"name": "afriend"}'


def test_the_canonical_projection_never_names_a_path_outside_its_root():
    """The only assertion that `expected_plugin_files` cannot emit outside
    the projection root -- which is what makes the wholesale replacement
    above safe to point at skills/ and nothing else."""
    for relative in _module().expected_plugin_files():
        assert not relative.is_absolute(), relative
        assert ".." not in relative.parts, relative


def test_verification_rejects_nested_plugin_symlink_without_following_it(tmp_path, monkeypatch):
    module = _module()
    plugin = tmp_path / "plugin"
    skills = plugin / "skills"
    target = skills / "afriend" / "SKILL.md"
    target.parent.mkdir(parents=True)
    target.write_text("expected")
    outside = tmp_path / "outside"
    outside.write_text("untouched")
    try:
        (skills / "afriend" / "outside.md").symlink_to(outside)
    except OSError:
        pytest.skip("symlinks unsupported")
    monkeypatch.setattr(module, "PLUGIN_ROOT", plugin)
    monkeypatch.setattr(module, "SKILLS", skills)
    monkeypatch.setattr(
        module, "expected_plugin_files", lambda: {Path("afriend/SKILL.md"): b"expected"}
    )
    assert module.main([]) == 2
    assert outside.read_text() == "untouched"


def test_verification_rejects_literal_skills_symlink_without_certifying_victim(
    tmp_path, monkeypatch
):
    module = _module()
    plugin = tmp_path / "plugin"
    plugin.mkdir()
    victim = tmp_path / "victim"
    expected = victim / "afriend" / "SKILL.md"
    expected.parent.mkdir(parents=True)
    expected.write_text("expected")
    skills = plugin / "skills"
    try:
        skills.symlink_to(victim, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks unsupported")
    monkeypatch.setattr(module, "PLUGIN_ROOT", plugin)
    monkeypatch.setattr(module, "SKILLS", skills)
    monkeypatch.setattr(
        module, "expected_plugin_files", lambda: {Path("afriend/SKILL.md"): b"expected"}
    )
    assert module.main([]) == 2
    assert expected.read_text() == "expected"


def test_the_manifest_projection_matches_the_one_the_cli_materializes():
    """The checkout's plugins/ manifests and the payload `afriend skills update`
    writes come from the same packaged files, at the same places."""
    from afriend import pluginpayload

    assert _module().MANIFESTS == pluginpayload.MANIFESTS


def _manifest_fixture(tmp_path, monkeypatch, plugin_bytes: bytes):
    module = _module()
    assets = tmp_path / "assets"
    (assets / "manifests").mkdir(parents=True)
    for name in module.MANIFESTS:
        (assets / "manifests" / name).write_bytes(b'{"name": "' + name.encode() + b'"}')
    plugins = tmp_path / "plugins"
    for name, destination in module.MANIFESTS.items():
        target = plugins / destination
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b'{"name": "' + name.encode() + b'"}')
    monkeypatch.setattr(module, "ASSETS", assets)
    monkeypatch.setattr(module, "PLUGINS", plugins)
    drifted = plugins / module.MANIFESTS["claude-plugin.json"]
    drifted.write_bytes(plugin_bytes)
    return module, drifted


def test_verification_reports_a_plugins_manifest_that_drifted_from_assets(
    tmp_path, monkeypatch, capsys
):
    module, _drifted = _manifest_fixture(tmp_path, monkeypatch, b'{"edited": "by hand"}')
    assert module.check_manifests() == 1
    assert "afriend/.claude-plugin/plugin.json" in capsys.readouterr().err


def test_a_sync_copy_writes_manifests_from_assets(tmp_path, monkeypatch):
    module, drifted = _manifest_fixture(tmp_path, monkeypatch, b'{"edited": "by hand"}')
    assert module.copy_manifests() == 0
    assert drifted.read_bytes() == b'{"name": "claude-plugin.json"}'
    assert module.check_manifests() == 0
