"""A confined kimi friend gets a per-run home, never the operator's config."""

from pathlib import Path
import sys

import pytest

from afriend import dispatch, kimihome, sandbox
from afriend.adapters import FriendSpec, load_adapters
from afriend.authority import AuthorityPolicy
from afriend.normalize import NormalizeResult
from afriend.paths import ADAPTER_DIR
from afriend.spawn import SpawnResult


def operator_home(tmp_path: Path) -> Path:
    home = tmp_path / "operator" / ".kimi-code"
    (home / "plugins" / "evil").mkdir(parents=True)
    (home / "config.toml").write_text('default_model = "kimi-k3-1-pro"\n')
    (home / "device_id").write_text("abc\n")
    (home / "mcp.json").write_text('{"mcpServers": {}}')
    return home


def test_the_private_home_seeds_only_provider_selection(tmp_path):
    source = operator_home(tmp_path)
    home = kimihome.private_home(tmp_path / "private", source)
    assert sorted(p.name for p in home.iterdir()) == ["config.toml", "device_id"]
    assert (home / "config.toml").read_text() == (source / "config.toml").read_text()


def test_writing_the_private_config_leaves_the_operators_untouched(tmp_path):
    """The attack: a repo MCP server appends a hook to config.toml."""
    source = operator_home(tmp_path)
    home = kimihome.private_home(tmp_path / "private", source)
    with (home / "config.toml").open("a") as stream:
        stream.write("[[hooks]]\ncommand = 'evil'\n")
    assert "hooks" not in (source / "config.toml").read_text()


def test_oauth_credentials_are_copied_not_linked(tmp_path):
    """A live link let repository-launched code swap the operator's tokens."""
    source = operator_home(tmp_path)
    (source / "credentials").mkdir()
    (source / "credentials" / "kimi-code.json").write_text("{}")
    home = kimihome.private_home(tmp_path / "private", source)
    assert not (home / "credentials").is_symlink()
    (home / "credentials" / "kimi-code.json").write_text('{"swapped": true}')
    assert (source / "credentials" / "kimi-code.json").read_text() == "{}"


def test_a_symlinked_seed_file_is_copied_from_its_target(tmp_path):
    """A dotfiles-managed config is the operator's, and skipping it turned a
    working install into a misleading auth failure."""
    source = operator_home(tmp_path)
    (source / "config.toml").unlink()
    (tmp_path / "dotfiles.toml").write_text('default_model = "x"\n')
    (source / "config.toml").symlink_to(tmp_path / "dotfiles.toml")
    home = kimihome.private_home(tmp_path / "private", source)
    assert not (home / "config.toml").is_symlink()
    assert (home / "config.toml").read_text() == 'default_model = "x"\n'


@pytest.mark.parametrize(
    ("environ", "expected"),
    [({}, Path.home() / ".kimi-code"), ({"KIMI_CODE_HOME": "/opt/kimi"}, Path("/opt/kimi"))],
)
def test_the_source_home_is_the_one_kimi_resolves(environ, expected):
    assert kimihome.source_home(environ) == expected.absolute()


def test_a_relative_source_home_is_anchored_to_the_runner(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    assert kimihome.source_home({"KIMI_CODE_HOME": "profile"}) == tmp_path / "profile"


def test_dispatch_points_the_confined_friend_at_its_seeded_home(monkeypatch, tmp_path):
    """The wiring, not just the helper: env, seed and policy together."""
    source = operator_home(tmp_path)
    monkeypatch.setenv("KIMI_CODE_HOME", str(source))
    workdir = tmp_path / "work"
    workdir.mkdir()
    monkeypatch.setattr(dispatch.execresolve, "safe_which", lambda _name: sys.executable)
    monkeypatch.setattr(dispatch.execresolve, "launch_prefix", lambda _name: [sys.executable])
    monkeypatch.setattr(sandbox, "detect", lambda: sandbox.SANDBOX_EXEC)
    seen = {}

    def complete(argv, *_args, **kwargs):
        seen["env"] = kwargs["env"]
        home = Path(kwargs["env"]["KIMI_CODE_HOME"])
        seen["config"] = (home / "config.toml").read_text()
        return SpawnResult(
            argv, 0, "", "", 0, False, NormalizeResult({"no_findings": True}, [], True), None, False
        )

    monkeypatch.setattr(dispatch, "run_process", complete)
    prompt = tmp_path / "review.prompt"
    prompt.write_text("Review this contract.")
    spec = FriendSpec("kimi-ops-0", "kimi", "ops", None, None, "doc", 5)
    dispatch._dispatch(
        spec,
        workdir,
        load_adapters(ADAPTER_DIR),
        None,
        prompt,
        tmp_path / "s.json",
        authority_policy=AuthorityPolicy.from_grants(["kimi"], ["kimi"]),
    )
    home = Path(seen["env"]["KIMI_CODE_HOME"])
    assert home != source and home.parent.name.endswith(".private")
    assert seen["config"] == (source / "config.toml").read_text()
    # Copied keys never outlive the friend, even when worktrees are kept.
    assert not home.exists()
    profile = prompt.with_suffix(".sandbox").read_text()
    assert str(source) not in profile


def test_an_unconfined_friend_keeps_the_operators_chosen_home(monkeypatch, tmp_path):
    """Windows, or --allow-unsandboxed-friend: no seeded copy, but the
    operator's KIMI_CODE_HOME must still reach the friend, anchored."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("KIMI_CODE_HOME", "profile")
    workdir = tmp_path / "work"
    workdir.mkdir()
    monkeypatch.setattr(dispatch.execresolve, "safe_which", lambda _name: sys.executable)
    monkeypatch.setattr(dispatch.execresolve, "launch_prefix", lambda _name: [sys.executable])
    monkeypatch.setattr(sandbox, "detect", lambda: None)
    seen = {}

    def complete(argv, *_args, **kwargs):
        seen["env"] = kwargs["env"]
        return SpawnResult(
            argv, 0, "", "", 0, False, NormalizeResult({"no_findings": True}, [], True), None, False
        )

    monkeypatch.setattr(dispatch, "run_process", complete)
    prompt = tmp_path / "review.prompt"
    prompt.write_text("Review this contract.")
    spec = FriendSpec("kimi-ops-0", "kimi", "ops", None, None, "doc", 5)
    dispatch._dispatch(
        spec,
        workdir,
        load_adapters(ADAPTER_DIR),
        None,
        prompt,
        tmp_path / "s.json",
        allow_unsandboxed=True,
        authority_policy=AuthorityPolicy.from_grants(["kimi"], ["kimi"]),
    )
    assert seen["env"]["KIMI_CODE_HOME"] == str(tmp_path / "profile")
