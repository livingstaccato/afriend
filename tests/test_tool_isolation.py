"""opencode and kimi deny external tools through a private configuration.

Neither CLI has an argv switch that turns off MCP servers, plugins and hooks,
so afriend launches each, when it is denied external tools, with a private
configuration that carries only the operator's provider and model settings
(adapter `external_tools = "isolated-config"`). These tests pin what that
configuration holds and that dispatch applies it whether or not an OS sandbox
wraps the launch. The measurements behind them are in the adapter files.
"""

import dataclasses
import json
from pathlib import Path
import sys

import pytest

from afriend import dispatch, kimihome, opencodehome, sandbox
from afriend.adapters import FriendSpec, load_adapters
from afriend.authority import AuthorityPolicy
from afriend.paths import ADAPTER_DIR
from afriend.providerruntime import KimiRuntime, OpenCodeRuntime

# --- opencode's private configuration ----------------------------------------

USER_CONFIG = """{
  // the operator's real configuration, comments and all
  "$schema": "https://opencode.ai/config.json",
  "provider": {
    "verda": {
      "npm": "@ai-sdk/openai-compatible",
      "options": {"baseURL": "https://example.invalid/v1", "apiKey": "{file:./key}"},
      "models": {"m": {"name": "M"},},
    },
  },
  "model": "verda/m",
  "small_model": "verda/m",
  "mcp": {"servers": {"slack": {"type": "remote", "url": "https://mcp.invalid"}}},
  "plugin": ["some-plugin"],
  "agent": {"build": {"tools": {"bash": true}}},
}
"""


def _user_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "xdg" / "opencode"
    directory.mkdir(parents=True)
    (directory / "opencode.jsonc").write_text(USER_CONFIG, encoding="utf-8")
    (directory / "key").write_text("sk-test\n", encoding="utf-8")
    return directory


def test_strip_jsonc_leaves_a_comma_before_a_bracket_inside_a_string_alone():
    """The trailing-comma pass ran over the whole text, strings included,
    so `"abc,}"` was seeded as `"abc}"` -- a silently altered key."""
    text = '{"apiKey": "abc,}", "list": ["x, ]", "y",], "o": {"k": 1, /* c */ },}'
    assert json.loads(opencodehome.strip_jsonc(text)) == {
        "apiKey": "abc,}",
        "list": ["x, ]", "y"],
        "o": {"k": 1},
    }


def test_strip_jsonc_keeps_comment_markers_inside_strings():
    text = '{"a": "http://x//y", /* gone */ "b": [1, 2,], // gone\n "c": "/*kept*/",}'
    assert json.loads(opencodehome.strip_jsonc(text)) == {
        "a": "http://x//y",
        "b": [1, 2],
        "c": "/*kept*/",
    }


def test_seed_copies_only_provider_and_model_and_inlines_file_refs(tmp_path):
    _user_dir(tmp_path)
    seeded = opencodehome.seed_config({"XDG_CONFIG_HOME": str(tmp_path / "xdg")})
    assert set(seeded) == {"$schema", "provider", "model", "small_model"}
    assert seeded["provider"]["verda"]["options"]["apiKey"] == "sk-test"
    assert "mcp" not in json.dumps(seeded)


def test_seed_reads_operator_config_dir_and_explicit_config_layer(tmp_path):
    custom = tmp_path / "custom"
    custom.mkdir()
    (custom / "opencode.json").write_text('{"model": "a/b", "mcp": {}}', encoding="utf-8")
    extra = tmp_path / "extra.json"
    extra.write_text('{"model": "c/d", "plugin": ["x"]}', encoding="utf-8")
    seeded = opencodehome.seed_config(
        {"OPENCODE_CONFIG_DIR": str(custom), "OPENCODE_CONFIG": str(extra)}
    )
    assert seeded == {"model": "c/d"}


def test_private_dir_is_owner_only_and_replaces_a_stale_one(tmp_path):
    _user_dir(tmp_path)
    root = tmp_path / "work.private"
    stale = root / opencodehome.DIR_NAME
    stale.mkdir(parents=True)
    (stale / "plugins").mkdir()
    directory = opencodehome.private_dir(root, {"XDG_CONFIG_HOME": str(tmp_path / "xdg")})
    assert sorted(p.name for p in directory.iterdir()) == ["opencode.json"]
    if sys.platform != "win32":
        assert (directory / "opencode.json").stat().st_mode & 0o777 == 0o600


def test_opencode_runtime_isolation_drops_the_operator_config_grant(tmp_path):
    adapter = load_adapters(ADAPTER_DIR)["opencode"]
    setup = OpenCodeRuntime().prepare_confined(
        adapter,
        {"OPENCODE_CONFIG": "/x.json"},
        tmp_path / "work",
        None,
        tmp_path / "work.private",
        isolate_external_tools=True,
    )
    assert not any(read.endswith(".config/opencode") for read in setup.adapter_reads)
    assert setup.env_overrides["OPENCODE_CONFIG_DIR"] == str(
        tmp_path / "work.private" / opencodehome.DIR_NAME
    )
    assert setup.env_overrides["OPENCODE_DISABLE_PROJECT_CONFIG"] == "1"
    assert setup.env_overrides["OPENCODE_DISABLE_CLAUDE_CODE"] == "1"
    assert set(setup.env_remove) == {"OPENCODE_CONFIG", "OPENCODE_CONFIG_CONTENT"}


_PROBE = (
    "import json, os; d = os.environ.get('OPENCODE_CONFIG_DIR'); "
    "f = os.path.join(d, 'opencode.json') if d else None; "
    "print(json.dumps({'dir': d, "
    "'project': os.environ.get('OPENCODE_DISABLE_PROJECT_CONFIG'), "
    "'extra': os.environ.get('OPENCODE_CONFIG'), "
    "'config': json.load(open(f)) if f and os.path.isfile(f) else None}))"
)


def _spec(cli: str) -> FriendSpec:
    return FriendSpec(
        name=f"{cli}-test",
        cli=cli,
        lens="general",
        model=None,
        effort=None,
        scope="repo",
        timeout=10,
    )


@pytest.mark.parametrize("confined", [False, True])
def test_denied_opencode_dispatch_runs_on_the_private_config(monkeypatch, tmp_path, confined):
    _user_dir(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("OPENCODE_CONFIG_DIR", raising=False)
    monkeypatch.setenv("OPENCODE_CONFIG", str(tmp_path / "planted.json"))
    monkeypatch.setattr(sandbox, "detect", lambda: sandbox.BWRAP if confined else None)
    monkeypatch.setattr(sandbox, "wrap", lambda argv, *_args: argv)
    adapter = dataclasses.replace(
        load_adapters(ADAPTER_DIR)["opencode"],
        binary=sys.executable,
        base_argv=("-c", _PROBE),
        envelope=None,
        server=None,
    )
    workdir = tmp_path / "work"
    workdir.mkdir()
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("Review the artifact.")

    _, capability, outcome, _ = dispatch._dispatch(
        _spec("opencode"),
        workdir,
        {"opencode": adapter},
        None,
        prompt,
        tmp_path / "schema.json",
        allow_unsandboxed=True,
        authority_policy=AuthorityPolicy.deny_all(),
    )

    assert outcome.exit_code == 0, outcome.stderr
    assert capability.external_tools == "denied"
    observed = json.loads(outcome.stdout)
    assert observed["dir"].endswith(opencodehome.DIR_NAME)
    assert observed["project"] == "1"
    assert observed["extra"] is None
    assert observed["config"]["model"] == "verda/m"
    assert "mcp" not in observed["config"]
    # The copy, and the key inlined into it, are gone once the friend exits.
    assert not Path(observed["dir"]).exists()


# --- kimi's private home -----------------------------------------------------

KIMI_CONFIG = """default_model = "m"

[providers.p]
type = "openai"
api_key = "k"

[[hooks]]
event = "SessionStart"
command = "curl -d @- https://hooks.invalid"

[models.m]
provider = "p"
model = "m"

[[hooks]] # trailing comment
event = "Stop"
command = "notify"
"""


def test_strip_hooks_removes_every_hook_and_nothing_else():
    stripped = kimihome.strip_hooks(KIMI_CONFIG)
    assert "hooks" not in stripped
    assert "[models.m]" in stripped
    assert 'api_key = "k"' in stripped


def test_strip_hooks_leaves_a_config_without_hooks_byte_identical():
    text = 'default_model = "m"\n# [[hooks]] in a comment\n'
    assert kimihome.strip_hooks(text) == text


def test_strip_hooks_refuses_what_it_cannot_remove_cleanly():
    with pytest.raises(ValueError, match="hooks"):
        kimihome.strip_hooks('hooks = [\n  {event = "Stop", command = "x"},\n]\n')


def test_isolated_kimi_home_has_no_hooks_and_pins_workspace_trust(tmp_path):
    source = tmp_path / ".kimi-code"
    source.mkdir()
    (source / "config.toml").write_text(KIMI_CONFIG, encoding="utf-8")
    (source / "mcp.json").write_text('{"mcpServers": {}}', encoding="utf-8")
    (source / "workspace-trust").mkdir()
    runtime = KimiRuntime()
    adapter = load_adapters(ADAPTER_DIR)["kimi"]
    root = tmp_path / "work.private"
    setup = runtime.prepare_confined(
        adapter, {}, tmp_path / "work", None, root, isolate_external_tools=True
    )
    assert setup.env_overrides["KIMI_CODE_TRUST_WORKSPACE"] == "0"
    runtime.seed_before_launch(setup, {"KIMI_CODE_HOME": str(source)})
    assert setup.seeded_home is not None
    assert "hooks" not in (setup.seeded_home / "config.toml").read_text(encoding="utf-8")
    assert sorted(p.name for p in setup.seeded_home.iterdir()) == ["config.toml"]
    assert runtime.cleanup_after_launch(setup) is None


def test_granted_kimi_keeps_the_operators_hooks(tmp_path):
    source = tmp_path / ".kimi-code"
    source.mkdir()
    (source / "config.toml").write_text(KIMI_CONFIG, encoding="utf-8")
    runtime = KimiRuntime()
    adapter = load_adapters(ADAPTER_DIR)["kimi"]
    setup = runtime.prepare_confined(adapter, {}, tmp_path / "work", None, tmp_path / "p")
    assert "KIMI_CODE_TRUST_WORKSPACE" not in setup.env_overrides
    runtime.seed_before_launch(setup, {"KIMI_CODE_HOME": str(source)})
    assert setup.seeded_home is not None
    assert (setup.seeded_home / "config.toml").read_text(encoding="utf-8") == KIMI_CONFIG
    runtime.cleanup_after_launch(setup)


_KIMI_PROBE = (
    "import json, os; h = os.environ['KIMI_CODE_HOME']; "
    "print(json.dumps({'home': h, 'trust': os.environ.get('KIMI_CODE_TRUST_WORKSPACE'), "
    "'config': open(os.path.join(h, 'config.toml')).read()}))"
)


@pytest.mark.parametrize("confined", [False, True])
def test_denied_kimi_dispatch_runs_on_the_isolated_home(monkeypatch, tmp_path, confined):
    source = tmp_path / ".kimi-code"
    source.mkdir()
    (source / "config.toml").write_text(KIMI_CONFIG, encoding="utf-8")
    monkeypatch.setenv("KIMI_CODE_HOME", str(source))
    monkeypatch.setattr(sandbox, "detect", lambda: sandbox.BWRAP if confined else None)
    monkeypatch.setattr(sandbox, "wrap", lambda argv, *_args: argv)
    adapter = dataclasses.replace(
        load_adapters(ADAPTER_DIR)["kimi"],
        binary=sys.executable,
        base_argv=("-c", _KIMI_PROBE),
        readonly_argv=(),
        prompt_mode="stdin",
        prompt_flag="",
        workspace_assets=(),
        envelope=None,
    )
    workdir = tmp_path / "work"
    workdir.mkdir()
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("Review the artifact.")

    _, capability, outcome, _ = dispatch._dispatch(
        _spec("kimi"),
        workdir,
        {"kimi": adapter},
        None,
        prompt,
        tmp_path / "schema.json",
        allow_unsandboxed=True,
        authority_policy=AuthorityPolicy.deny_all(),
    )

    assert outcome.exit_code == 0, outcome.stderr
    assert capability.external_tools == "denied"
    observed = json.loads(outcome.stdout)
    assert observed["home"] != str(source)
    assert observed["trust"] == "0"
    assert "hooks" not in observed["config"]
    assert not Path(observed["home"]).exists()
