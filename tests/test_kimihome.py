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
    # Copied keys never outlive the friend, even when worktrees are kept --
    # nor any copy made elsewhere in the friend-writable private root.
    assert not home.exists() and not home.parent.exists()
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


def test_a_failed_seed_removes_the_partial_copy(monkeypatch, tmp_path):
    source = operator_home(tmp_path)
    (source / "credentials").mkdir()

    def full(*_args, **_kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(kimihome.shutil, "copytree", full)
    with pytest.raises(OSError):
        kimihome.private_home(tmp_path / "private", source)
    assert not (tmp_path / "private" / "kimi-code").exists()


def test_remove_repairs_permissions_changed_inside_the_home(tmp_path):
    """A process in the sandbox can chmod its home; the keys still go."""
    home = kimihome.private_home(tmp_path / "private", operator_home(tmp_path))
    (home / "sub").mkdir()
    (home / "sub" / "token").write_text("t")
    (home / "sub").chmod(0o500)
    kimihome.remove(home)
    assert not home.exists()


def test_a_setup_failure_after_seeding_never_strands_the_keys(monkeypatch, tmp_path):
    """The copy is made inside the cleanup scope, so a failure at launch
    still removes it."""
    source = operator_home(tmp_path)
    monkeypatch.setenv("KIMI_CODE_HOME", str(source))
    workdir = tmp_path / "work"
    workdir.mkdir()
    monkeypatch.setattr(dispatch.execresolve, "safe_which", lambda _name: sys.executable)
    monkeypatch.setattr(dispatch.execresolve, "launch_prefix", lambda _name: [sys.executable])
    monkeypatch.setattr(sandbox, "detect", lambda: sandbox.SANDBOX_EXEC)
    seen = {}

    def explode(argv, *_args, **kwargs):
        seen["home"] = Path(kwargs["env"]["KIMI_CODE_HOME"])
        assert (seen["home"] / "config.toml").is_file()
        raise RuntimeError("launch failed")

    monkeypatch.setattr(dispatch, "run_process", explode)
    prompt = tmp_path / "review.prompt"
    prompt.write_text("Review this contract.")
    spec = FriendSpec("kimi-ops-0", "kimi", "ops", None, None, "doc", 5)
    with pytest.raises(RuntimeError):
        dispatch._dispatch(
            spec,
            workdir,
            load_adapters(ADAPTER_DIR),
            None,
            prompt,
            tmp_path / "s.json",
            authority_policy=AuthorityPolicy.from_grants(["kimi"], ["kimi"]),
        )
    assert not seen["home"].exists()


@pytest.mark.posix_only(reason="nvm POSIX node layout and Seatbelt profile are POSIX-only")
def test_a_confined_kimi_can_read_a_node_outside_the_system_allowlist(monkeypatch, tmp_path):
    """kimi's npm script runs `env node`; an nvm Node must stay visible."""
    monkeypatch.setenv("KIMI_CODE_HOME", str(operator_home(tmp_path)))
    nvm = tmp_path / "nvm" / "bin"
    nvm.mkdir(parents=True)
    (nvm / "node").write_text("#!/bin/sh\n")
    (nvm / "node").chmod(0o755)
    monkeypatch.setenv("PATH", str(nvm))
    workdir = tmp_path / "work"
    workdir.mkdir()
    monkeypatch.setattr(dispatch.execresolve, "safe_which", lambda _name: sys.executable)
    monkeypatch.setattr(dispatch.execresolve, "launch_prefix", lambda _name: [sys.executable])
    monkeypatch.setattr(sandbox, "detect", lambda: sandbox.SANDBOX_EXEC)
    monkeypatch.setattr(
        dispatch,
        "run_process",
        lambda argv, *_a, **_k: SpawnResult(
            argv, 0, "", "", 0, False, NormalizeResult({"no_findings": True}, [], True), None, False
        ),
    )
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
    assert sandbox._sbpl_string(nvm / "node") in prompt.with_suffix(".sandbox").read_text()


def test_a_stale_home_is_replaced_not_reused(tmp_path):
    """Reuse would replay rejected tokens after the operator logged in again."""
    source = operator_home(tmp_path)
    stale = tmp_path / "private" / "kimi-code"
    (stale / "credentials").mkdir(parents=True)
    (stale / "credentials" / "old.json").write_text("rejected")
    (stale / "planted.toml").write_text("x")
    home = kimihome.private_home(tmp_path / "private", source)
    assert sorted(p.name for p in home.iterdir()) == ["config.toml", "device_id"]


def test_a_source_overlapping_the_private_home_is_refused_untouched(tmp_path):
    source = tmp_path / "private" / "kimi-code"
    source.mkdir(parents=True)
    (source / "config.toml").write_text("keep me")
    with pytest.raises(ValueError, match="overlaps"):
        kimihome.private_home(tmp_path / "private", source)
    assert (source / "config.toml").read_text() == "keep me"


def test_links_inside_credentials_are_not_followed_into_the_copy(tmp_path):
    source = operator_home(tmp_path)
    (source / "credentials").mkdir()
    secret = tmp_path / "secret"
    secret.write_text("not a kimi file")
    (source / "credentials" / "token.json").symlink_to(secret)
    home = kimihome.private_home(tmp_path / "private", source)
    assert (home / "credentials" / "token.json").is_symlink()


def test_a_cleanup_failure_is_reported_with_the_leftover_path(monkeypatch, tmp_path):
    monkeypatch.setenv("KIMI_CODE_HOME", str(operator_home(tmp_path)))
    workdir = tmp_path / "work"
    workdir.mkdir()
    monkeypatch.setattr(dispatch.execresolve, "safe_which", lambda _name: sys.executable)
    monkeypatch.setattr(dispatch.execresolve, "launch_prefix", lambda _name: [sys.executable])
    monkeypatch.setattr(sandbox, "detect", lambda: sandbox.SANDBOX_EXEC)
    monkeypatch.setattr(
        dispatch,
        "run_process",
        lambda argv, *_a, **_k: SpawnResult(
            argv, 0, "", "", 0, False, NormalizeResult({"no_findings": True}, [], True), None, False
        ),
    )

    def stuck(_home):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(dispatch.kimihome, "remove", stuck)
    prompt = tmp_path / "review.prompt"
    prompt.write_text("Review this contract.")
    spec = FriendSpec("kimi-ops-0", "kimi", "ops", None, None, "doc", 5)
    _spec, _cap, outcome, _policy = dispatch._dispatch(
        spec,
        workdir,
        load_adapters(ADAPTER_DIR),
        None,
        prompt,
        tmp_path / "s.json",
        authority_policy=AuthorityPolicy.from_grants(["kimi"], ["kimi"]),
    )
    assert outcome.failure_reason.startswith("credential copy not removed: ")
    assert "work.private" in outcome.failure_reason
