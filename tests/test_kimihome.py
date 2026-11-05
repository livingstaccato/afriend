"""A confined kimi friend gets a per-run home, never the operator's config."""

from pathlib import Path

import pytest

from afriend import kimihome


def operator_home(tmp_path: Path) -> Path:
    home = tmp_path / "operator" / ".kimi-code"
    (home / "plugins" / "evil").mkdir(parents=True)
    (home / "config.toml").write_text('default_model = "kimi-k3-1-pro"\n')
    (home / "device_id").write_text("abc\n")
    (home / "mcp.json").write_text('{"mcpServers": {}}')
    return home


def test_the_private_home_seeds_only_provider_selection(tmp_path):
    source = operator_home(tmp_path)
    home, grants = kimihome.private_home(tmp_path / "private", source)
    assert sorted(p.name for p in home.iterdir()) == ["config.toml", "device_id"]
    assert (home / "config.toml").read_text() == (source / "config.toml").read_text()
    assert grants == ()


def test_writing_the_private_config_leaves_the_operators_untouched(tmp_path):
    """The attack: a repo MCP server appends a hook to config.toml."""
    source = operator_home(tmp_path)
    home, _ = kimihome.private_home(tmp_path / "private", source)
    with (home / "config.toml").open("a") as stream:
        stream.write("[[hooks]]\ncommand = 'evil'\n")
    assert "hooks" not in (source / "config.toml").read_text()


def test_oauth_credentials_are_linked_and_granted_not_copied(tmp_path):
    """A refresh that rotated a copied token would sign the operator out."""
    source = operator_home(tmp_path)
    (source / "credentials").mkdir()
    home, grants = kimihome.private_home(tmp_path / "private", source)
    assert (home / "credentials").resolve() == (source / "credentials").resolve()
    assert grants == (str(source / "credentials"),)


def test_a_symlinked_seed_file_is_not_followed(tmp_path):
    source = operator_home(tmp_path)
    (source / "config.toml").unlink()
    (source / "config.toml").symlink_to(tmp_path / "elsewhere")
    (tmp_path / "elsewhere").write_text("secret")
    home, _ = kimihome.private_home(tmp_path / "private", source)
    assert not (home / "config.toml").exists()


@pytest.mark.parametrize(
    ("environ", "expected"),
    [({}, Path.home() / ".kimi-code"), ({"KIMI_CODE_HOME": "/opt/kimi"}, Path("/opt/kimi"))],
)
def test_the_source_home_is_the_one_kimi_resolves(environ, expected):
    assert kimihome.source_home(environ) == expected
