"""Unit tests for the per-CLI ProviderRuntime lifecycle hook registry."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import sys

import pytest

from afriend import cli_homes, kimihome, providerruntime
from afriend.adapters import load_adapters
from afriend.paths import ADAPTER_DIR
from afriend.providerruntime import (
    CodexRuntime,
    ConfinedSetup,
    KimiRuntime,
    OmpRuntime,
    OpenCodeRuntime,
    PiRuntime,
    ProviderRuntime,
    runtime_for,
)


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
    ],
)
def test_runtime_for_returns_registered_provider_runtime(cli, expected_cls):
    assert isinstance(runtime_for(cli), expected_cls)


@pytest.mark.parametrize("cli", ["claude", "agy", "fake", "unknown-cli"])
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
    assert setup.env_overrides == {"KIMI_CODE_HOME": str(private_root / "kimi-code")}
    if sys.platform != "win32":
        assert str(node) in setup.extra_reads
    assert not setup.seeded_home.exists()

    host_env = {"KIMI_CODE_HOME": str(source)}
    runtime.seed_before_launch(setup, host_env)
    assert (setup.seeded_home / "config.toml").read_text(encoding="utf-8") == (
        'default_model = "kimi"\n'
    )
    assert not (setup.seeded_home / "mcp.json").exists()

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
    assert setup.env_overrides == {"CODEX_HOME": str(private_root / "codex")}
    assert not setup.seeded_home.exists()

    runtime.seed_before_launch(setup, {"CODEX_HOME": str(source)})
    assert sorted(p.name for p in setup.seeded_home.iterdir()) == ["auth.json"]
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
    assert setup.env_overrides == {"PI_CODING_AGENT_DIR": str(state.resolve())}
    assert setup.extra_reads == ("/opt/node", str(state.resolve() / "models.json"))
    assert setup.seeded_home is None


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
