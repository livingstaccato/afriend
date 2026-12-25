"""Unit tests for the per-CLI ProviderRuntime lifecycle hook registry."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import sys

import pytest

from afriend import cli_homes, dispatch, kimihome, providerruntime, sandbox
from afriend.adapters import FriendSpec, load_adapters
from afriend.authority import AuthorityPolicy
from afriend.normalize import NormalizeResult
from afriend.paths import ADAPTER_DIR
from afriend.providerruntime import (
    AgyRuntime,
    CodexRuntime,
    ConfinedSetup,
    KimiRuntime,
    OmpRuntime,
    OpenCodeRuntime,
    PiRuntime,
    ProviderRuntime,
    runtime_for,
)
from afriend.spawn import SpawnResult


def _adapters():
    return load_adapters(ADAPTER_DIR)


# --- Registry lookup & default no-op runtime -------------------------------


@pytest.mark.parametrize(
    ("cli", "expected_cls"),
    [
        ("kimi", KimiRuntime),
        ("codex", CodexRuntime),
        ("pi", PiRuntime),
        ("omp", OmpRuntime),
        ("opencode", OpenCodeRuntime),
        ("agy", AgyRuntime),
    ],
)
def test_runtime_for_returns_registered_provider_runtime(cli, expected_cls):
    assert isinstance(runtime_for(cli), expected_cls)


@pytest.mark.parametrize("cli", ["claude", "fake", "unknown-cli"])
def test_runtime_for_returns_default_noop_for_other_clis(cli):
    runtime = runtime_for(cli)
    assert type(runtime) is ProviderRuntime
    assert runtime is runtime_for("other-unregistered")


def test_default_runtime_hooks_are_noops(tmp_path):
    adapter = _adapters()["claude"]
    runtime = runtime_for("claude")
    child_env = {"PATH": "/usr/bin"}
    runtime.prepare_unconfined_env(child_env, {"HOME": str(tmp_path)})
    assert child_env == {"PATH": "/usr/bin"}

    setup = runtime.prepare_confined(
        adapter, child_env, tmp_path / "work", sys.executable, tmp_path / "work.private"
    )
    assert setup == ConfinedSetup(adapter_reads=adapter.sandbox_read)
    assert runtime.seed_before_launch(setup, {}) is None
    assert runtime.cleanup_after_launch(setup) is None


# --- KimiRuntime -----------------------------------------------------------


def test_kimi_prepare_unconfined_env_anchors_relative_home(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    runtime = KimiRuntime()

    untouched: dict[str, str] = {}
    runtime.prepare_unconfined_env(untouched, {})
    assert "KIMI_CODE_HOME" not in untouched

    anchored: dict[str, str] = {}
    runtime.prepare_unconfined_env(anchored, {"KIMI_CODE_HOME": "my-kimi"})
    assert anchored["KIMI_CODE_HOME"] == str(tmp_path / "my-kimi")


def test_kimi_confined_prepare_seed_and_cleanup(monkeypatch, tmp_path):
    source = tmp_path / "operator" / ".kimi-code"
    source.mkdir(parents=True)
    (source / "config.toml").write_text('default_model = "kimi"\n', encoding="utf-8")
    (source / "mcp.json").write_text("{}", encoding="utf-8")

    nvm = tmp_path / "nvm" / "bin"
    nvm.mkdir(parents=True)
    node = nvm / "node"
    node.write_text("#!/bin/sh\n", encoding="utf-8")
    node.chmod(0o755)

    adapter = _adapters()["kimi"]
    private_root = tmp_path / "work.private"
    child_env = {"PATH": str(nvm)}
    runtime = KimiRuntime()

    setup = runtime.prepare_confined(
        adapter, child_env, tmp_path / "work", sys.executable, private_root
    )
    assert setup.adapter_reads == adapter.sandbox_read
    assert setup.seeded_home == private_root / "kimi-code"
    assert setup.env_overrides == {
        "KIMI_CODE_HOME": str(private_root / "kimi-code"),
        "HOME": str(private_root / "home"),
    }
    if sys.platform != "win32":
        assert str(node) in setup.extra_reads
    assert not setup.seeded_home.exists()

    host_env = {"KIMI_CODE_HOME": str(source)}
    runtime.seed_before_launch(setup, host_env)
    assert (setup.seeded_home / "config.toml").read_text(encoding="utf-8") == (
        'default_model = "kimi"\n'
    )
    assert not (setup.seeded_home / "mcp.json").exists()
    # kimi 2.11.0 watches `~/.agents/skills` as it starts; the friend's own
    # empty home has none, so the operator's skills are neither read nor needed.
    assert list((private_root / "home").iterdir()) == []

    assert runtime.cleanup_after_launch(setup) is None
    assert not private_root.exists()


def test_kimi_cleanup_reports_oserror(monkeypatch, tmp_path):
    private_root = tmp_path / "work.private"
    setup = ConfinedSetup(adapter_reads=(), seeded_home=private_root / "kimi-code")

    def boom(_path: Path) -> None:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(kimihome, "remove", boom)
    error = KimiRuntime().cleanup_after_launch(setup)
    assert error is not None
    assert error.startswith(f"credential copy not removed: {private_root}: ")


# --- CodexRuntime ----------------------------------------------------------


def test_codex_prepare_unconfined_env_anchors_relative_home(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    runtime = CodexRuntime()

    untouched: dict[str, str] = {}
    runtime.prepare_unconfined_env(untouched, {})
    assert "CODEX_HOME" not in untouched

    anchored: dict[str, str] = {}
    runtime.prepare_unconfined_env(anchored, {"CODEX_HOME": "my-codex"})
    assert anchored["CODEX_HOME"] == str(tmp_path / "my-codex")


def test_codex_confined_prepare_seed_and_cleanup(tmp_path):
    source = tmp_path / "operator" / ".codex"
    source.mkdir(parents=True)
    (source / "auth.json").write_text('{"token":"abc"}', encoding="utf-8")
    (source / "history.jsonl").write_text('{"private":true}\n', encoding="utf-8")

    adapter = _adapters()["codex"]
    private_root = tmp_path / "work.private"
    runtime = CodexRuntime()

    setup = runtime.prepare_confined(adapter, {}, tmp_path / "work", sys.executable, private_root)
    assert setup.adapter_reads == adapter.sandbox_read
    assert setup.extra_reads == ()
    assert setup.seeded_home == private_root / "codex"
    assert setup.env_overrides == {
        "CODEX_HOME": str(private_root / "codex"),
        "HOME": str(private_root / "home"),
    }
    assert not setup.seeded_home.exists()

    runtime.seed_before_launch(setup, {"CODEX_HOME": str(source)})
    assert sorted(p.name for p in setup.seeded_home.iterdir()) == ["auth.json"]
    # codex scans `$HOME/.agents/skills` every turn; in its own empty home
    # there is nothing to scan, and nothing of the operator's to be denied.
    assert list((private_root / "home").iterdir()) == []
    assert runtime.cleanup_after_launch(setup) is None
    assert not private_root.exists()


def test_codex_cleanup_reports_oserror(monkeypatch, tmp_path):
    private_root = tmp_path / "work.private"
    setup = ConfinedSetup(adapter_reads=(), seeded_home=private_root / "codex")

    def boom(_path: Path) -> None:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(cli_homes, "remove", boom)
    error = CodexRuntime().cleanup_after_launch(setup)
    assert error is not None
    assert error.startswith(f"credential copy not removed: {private_root}: ")


# --- PiRuntime -------------------------------------------------------------


def test_pi_prepare_unconfined_env_anchors_only_relative_paths(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    runtime = PiRuntime()

    rel_env = {"PI_CODING_AGENT_DIR": "agent-state"}
    runtime.prepare_unconfined_env(rel_env, {})
    assert rel_env["PI_CODING_AGENT_DIR"] == str((tmp_path / "agent-state").resolve())

    for unchanged in ("~", "~/custom", (tmp_path / "abs").as_uri(), str(tmp_path / "abs"), ""):
        env = {"PI_CODING_AGENT_DIR": unchanged}
        runtime.prepare_unconfined_env(env, {})
        assert env["PI_CODING_AGENT_DIR"] == unchanged


def test_pi_prepare_confined_replaces_default_credentials_and_skips_directories(
    monkeypatch, tmp_path
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(providerruntime.managedruntime, "pi_node_reads", lambda *_a: ("/opt/node",))
    state = tmp_path / "rel-state"
    (state / "auth.json").mkdir(parents=True)

    adapter = _adapters()["pi"]
    child_env = {"PI_CODING_AGENT_DIR": "rel-state"}
    setup = PiRuntime().prepare_confined(
        adapter, child_env, tmp_path / "work", sys.executable, tmp_path / "work.private"
    )
    assert "~/.pi/agent/auth.json" not in setup.adapter_reads
    assert "~/.pi/agent/models.json" not in setup.adapter_reads
    private_root = tmp_path / "work.private"
    assert setup.env_overrides == {"PI_CODING_AGENT_DIR": str(private_root / "pi-agent")}
    # Nothing of the operator's state is granted: it is copied instead.
    assert setup.extra_reads == ("/opt/node",)
    assert setup.seeded_home == private_root / "pi-agent"
    assert setup.seed_source == state.resolve()


def test_pi_seeds_a_private_agent_dir_it_can_lock_and_cleans_it_up(monkeypatch, tmp_path):
    """pi 1.11.0 takes a lock beside each state file it reads (`auth.json.lock`,
    `trust.json.lock`), by mkdir. Granted its two credential files read-only,
    it died before any model call on `EPERM ... mkdir .../auth.json.lock`. It
    now gets copies in a directory of its own, where it may lock."""
    monkeypatch.setattr(providerruntime.managedruntime, "pi_node_reads", lambda *_a: ())
    state = tmp_path / "operator" / "agent"
    state.mkdir(parents=True)
    (state / "auth.json").write_text('{"verda":"k"}', encoding="utf-8")
    (state / "models.json").write_text('{"providers":{}}', encoding="utf-8")
    (state / "settings.json").write_text('{"theme":"x"}', encoding="utf-8")
    (state / "sessions").mkdir()

    private_root = tmp_path / "work.private"
    runtime = PiRuntime()
    setup = runtime.prepare_confined(
        _adapters()["pi"],
        {"PI_CODING_AGENT_DIR": str(state)},
        tmp_path / "work",
        sys.executable,
        private_root,
    )
    assert not setup.seeded_home.exists()

    runtime.seed_before_launch(setup, {})
    assert sorted(p.name for p in setup.seeded_home.iterdir()) == ["auth.json", "models.json"]
    assert (setup.seeded_home / "auth.json").read_text(encoding="utf-8") == '{"verda":"k"}'
    (setup.seeded_home / "auth.json.lock").mkdir()

    assert runtime.cleanup_after_launch(setup) is None
    assert not private_root.exists()
    assert (state / "auth.json").exists()


# --- OpenCodeRuntime -------------------------------------------------------


def test_opencode_prepare_confined_sets_config_dir_only_when_unset(monkeypatch, tmp_path):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    adapter = _adapters()["opencode"]
    runtime = OpenCodeRuntime()

    setup_default = runtime.prepare_confined(
        adapter, {}, tmp_path / "work", sys.executable, tmp_path / "work.private"
    )
    assert setup_default.env_overrides == {"OPENCODE_CONFIG_DIR": str(home / ".config/opencode")}
    assert setup_default.adapter_reads == adapter.sandbox_read

    setup_explicit = runtime.prepare_confined(
        adapter,
        {"OPENCODE_CONFIG_DIR": "/custom/opencode"},
        tmp_path / "work",
        sys.executable,
        tmp_path / "work.private",
    )
    assert setup_explicit.env_overrides == {}

    adapter_without_config = replace(adapter, sandbox_read=())
    setup_none = runtime.prepare_confined(
        adapter_without_config, {}, tmp_path / "work", sys.executable, tmp_path / "work.private"
    )
    assert setup_none.env_overrides == {}


# --- AgyRuntime ------------------------------------------------------------


def _operator_gemini(home: Path) -> Path:
    """A real-shaped ~/.gemini: credentials, config, and state that must stay home."""
    gemini = home / ".gemini"
    cli = gemini / "antigravity-cli"
    (cli / "conversations").mkdir(parents=True)
    (gemini / "config").mkdir()
    (cli / "antigravity-oauth-token-unified").write_text('{"token":"abc"}', encoding="utf-8")
    (cli / "settings.json").write_text('{"model":"x"}', encoding="utf-8")
    (gemini / "antigravity-unified-session").write_text("", encoding="utf-8")
    (cli / "history.jsonl").write_text('{"private":true}\n', encoding="utf-8")
    (cli / "conversations" / "c1.pb").write_text("state", encoding="utf-8")
    (gemini / "config" / "mcp_config.json").write_text("{}", encoding="utf-8")
    return gemini


def _covers(paths: tuple[Path, ...], target: Path) -> bool:
    resolved = target.resolve()
    return any(p.resolve() == resolved or p.resolve() in resolved.parents for p in paths)


def test_agy_sandbox_policy_never_grants_the_real_gemini_home(monkeypatch, tmp_path):
    """A hostile artifact must not be able to make a confined agy rewrite the
    operator's ~/.gemini, which every later unconfined agy launch reads."""
    home = tmp_path / "operator"
    gemini = _operator_gemini(home)
    monkeypatch.setenv("HOME", str(home))
    adapter = _adapters()["agy"]
    private_root = tmp_path / "work.private"
    private_root.mkdir()

    setup = AgyRuntime().prepare_confined(
        adapter, {}, tmp_path / "work", sys.executable, private_root
    )
    policy = sandbox.policy_for(
        tmp_path / "work",
        None,
        setup.adapter_reads,
        adapter.sandbox_write,
        workdir_writable=not adapter.sandbox_readonly_workdir,
        runtime_read=setup.extra_reads,
        runtime_write=(str(private_root),),
    )

    assert not _covers(policy.write_paths, gemini)
    assert not _covers(policy.read_paths, gemini)
    assert setup.seeded_home is not None
    assert _covers(policy.write_paths, setup.seeded_home)


def test_agy_confined_prepare_seed_and_cleanup(monkeypatch, tmp_path):
    home = tmp_path / "operator"
    gemini = _operator_gemini(home)
    monkeypatch.setenv("HOME", str(tmp_path / "elsewhere"))
    adapter = _adapters()["agy"]
    private_root = tmp_path / "work.private"
    runtime = AgyRuntime()

    setup = runtime.prepare_confined(adapter, {}, tmp_path / "work", sys.executable, private_root)
    assert setup.seeded_home == private_root / "agy-home"
    assert setup.env_overrides == {"HOME": str(private_root / "agy-home")}
    assert not setup.seeded_home.exists()

    runtime.seed_before_launch(setup, {"HOME": str(home)})
    seeded = setup.seeded_home / ".gemini"
    files = sorted(p.relative_to(seeded).as_posix() for p in seeded.rglob("*") if p.is_file())
    assert files == [
        "antigravity-cli/antigravity-oauth-token",
        "antigravity-cli/antigravity-oauth-token-unified",
        "antigravity-cli/settings.json",
        "antigravity-unified-session",
    ]
    # A turn's writes land in the copy, never the operator's home.
    (seeded / "antigravity-cli" / "settings.json").write_text("{}", encoding="utf-8")
    assert (gemini / "antigravity-cli" / "settings.json").read_text() == '{"model":"x"}'

    assert runtime.cleanup_after_launch(setup) is None
    assert not private_root.exists()
    assert (gemini / "antigravity-cli" / "antigravity-oauth-token-unified").exists()


def test_agy_seeds_the_token_where_its_file_storage_reads_it(tmp_path):
    """Confined, agy finds no D-Bus session bus and reads its token from
    `antigravity-cli/antigravity-oauth-token` (agy 1.6.1, traced under bwrap,
    #21). Only `-unified` was seeded, so a confined agy reported "not logged
    in" while the same copy, renamed, signed in and refreshed. The `-unified`
    file is the same token format, so it stands in when the file-storage name
    is absent."""
    gemini = _operator_gemini(tmp_path / "operator")

    home = cli_homes.seed_agy_home(tmp_path / "private", gemini)

    seeded = home / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    assert seeded.read_text(encoding="utf-8") == '{"token":"abc"}'


@pytest.mark.posix_only(reason="Windows has no owner-only mode bits to check")
def test_agy_s_seeded_token_is_owner_only(tmp_path):
    gemini = _operator_gemini(tmp_path / "operator")

    home = cli_homes.seed_agy_home(tmp_path / "private", gemini)

    seeded = home / ".gemini" / "antigravity-cli" / "antigravity-oauth-token"
    assert seeded.stat().st_mode & 0o777 == 0o600


def test_agy_prefers_its_own_file_storage_token_when_present(tmp_path):
    gemini = _operator_gemini(tmp_path / "operator")
    cli = gemini / "antigravity-cli"
    (cli / "antigravity-oauth-token").write_text('{"token":"file"}', encoding="utf-8")
    (cli / "antigravity-oauth-token-unified-session").write_text("", encoding="utf-8")

    home = cli_homes.seed_agy_home(tmp_path / "private", gemini)

    seeded = home / ".gemini" / "antigravity-cli"
    assert (seeded / "antigravity-oauth-token").read_text(encoding="utf-8") == '{"token":"file"}'
    assert (seeded / "antigravity-oauth-token-unified-session").is_file()


def test_agy_cleanup_reports_oserror(monkeypatch, tmp_path):
    private_root = tmp_path / "work.private"
    setup = ConfinedSetup(adapter_reads=(), seeded_home=private_root / "agy-home")

    def boom(_path: Path) -> None:
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(cli_homes, "remove", boom)
    error = AgyRuntime().cleanup_after_launch(setup)
    assert error is not None
    assert error.startswith(f"credential copy not removed: {private_root}: ")


def test_confined_agy_dispatch_uses_ephemeral_home_and_cleans_it_up(monkeypatch, tmp_path):
    home = tmp_path / "operator"
    gemini = _operator_gemini(home)
    monkeypatch.setenv("HOME", str(home))
    workdir = tmp_path / "work"
    workdir.mkdir()
    monkeypatch.setattr(dispatch.execresolve, "safe_which", lambda _name: sys.executable)
    monkeypatch.setattr(sandbox, "detect", lambda: sandbox.SANDBOX_EXEC)
    seen: dict[str, object] = {}

    def complete(argv, *_args, **kwargs):
        friend_home = Path(kwargs["env"]["HOME"])
        seen["home"] = friend_home
        token = friend_home / ".gemini" / "antigravity-cli" / "antigravity-oauth-token-unified"
        seen["token"] = token.read_text(encoding="utf-8")
        token.write_text('{"swapped":true}', encoding="utf-8")
        return SpawnResult(
            argv, 0, "", "", 0, False, NormalizeResult({"no_findings": True}, [], True), None, False
        )

    monkeypatch.setattr(dispatch, "run_process", complete)
    prompt_file = tmp_path / "review.prompt"
    prompt_file.write_text("Review", encoding="utf-8")
    spec = FriendSpec("agy-ops-0", "agy", "ops", None, None, "doc", 5)
    _spec, _cap, outcome, _policy = dispatch._dispatch(
        spec,
        workdir,
        load_adapters(ADAPTER_DIR),
        None,
        prompt_file,
        tmp_path / "s.json",
        authority_policy=AuthorityPolicy(("agy",)),
    )

    assert outcome.os_confined is True
    friend_home = seen["home"]
    assert isinstance(friend_home, Path)
    assert friend_home != home and friend_home.parent.name.endswith(".private")
    assert seen["token"] == '{"token":"abc"}'
    token = gemini / "antigravity-cli" / "antigravity-oauth-token-unified"
    assert token.read_text(encoding="utf-8") == '{"token":"abc"}'
    assert not friend_home.exists() and not friend_home.parent.exists()
    profile = prompt_file.with_suffix(".sandbox").read_text(encoding="utf-8")
    assert str(gemini) not in profile
