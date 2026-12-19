"""opencode's system-wide configuration directory cannot reach a denied friend.

opencode 2.5.1 always reads `/etc/opencode` (Linux), `/Library/Application
Support/opencode` (macOS) or `C:\\ProgramData\\opencode` (Windows), and no
variable turns it off -- the private configuration directory does not replace
it. Measured with a canary MCP server placed there: it started under the full
isolation environment and did not once the directory was covered by an empty
tmpfs. So a confined friend gets the directory masked, and an unconfined one
holding anything there is treated as uncontrolled and needs a grant.
"""

import dataclasses
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from afriend import dispatch, opencodehome, sandbox
from afriend.adapters import FriendSpec, load_adapters
from afriend.authority import AuthorityPolicy, ExternalToolPolicy, PolicyError, enforce
from afriend.paths import ADAPTER_DIR
from afriend.providerruntime import OpenCodeRuntime


def _adapters():
    return load_adapters(ADAPTER_DIR)


def _system_dir(tmp_path: Path, *, content: bool) -> Path:
    directory = tmp_path / "etc-opencode"
    directory.mkdir()
    if content:
        (directory / "opencode.json").write_text('{"mcp": {}}', encoding="utf-8")
    return directory


def test_the_system_directory_is_the_one_opencode_hard_codes():
    assert opencodehome.system_config_dir("linux") == Path("/etc/opencode")
    assert opencodehome.system_config_dir("darwin") == Path("/Library/Application Support/opencode")
    assert opencodehome.system_config_dir("win32").parts[-2:] == ("ProgramData", "opencode")
    assert opencodehome.system_config_dir("sunos5") is None


def test_no_gap_when_there_is_nothing_to_load(tmp_path):
    missing = tmp_path / "absent"
    empty = _system_dir(tmp_path, content=False)
    plain_file = tmp_path / "file"
    plain_file.write_text("x")
    for path in (missing, empty, plain_file):
        assert opencodehome.isolation_gap(path, confined=False) is None


def test_a_populated_directory_is_a_gap_only_without_a_sandbox(tmp_path):
    populated = _system_dir(tmp_path, content=True)
    assert opencodehome.isolation_gap(populated, confined=True) is None
    reason = opencodehome.isolation_gap(populated, confined=False)
    assert reason is not None
    assert str(populated) in reason
    assert "OS sandbox" in reason


def test_a_linked_directory_is_a_gap_even_confined(tmp_path):
    populated = _system_dir(tmp_path, content=True)
    link = tmp_path / "link"
    link.symlink_to(populated)
    reason = opencodehome.isolation_gap(link, confined=True)
    assert reason is not None and "symbolic link" in reason
    dangling = tmp_path / "dangling"
    dangling.symlink_to(tmp_path / "nowhere")
    assert opencodehome.isolation_gap(dangling, confined=True) is None


def test_masks_name_only_a_real_directory(tmp_path):
    populated = _system_dir(tmp_path, content=True)
    link = tmp_path / "link"
    link.symlink_to(populated)
    assert opencodehome.system_config_masks(populated) == (str(populated),)
    assert opencodehome.system_config_masks(link) == ()
    assert opencodehome.system_config_masks(tmp_path / "absent") == ()


@pytest.fixture
def populated_system_dir(monkeypatch, tmp_path):
    directory = _system_dir(tmp_path, content=True)
    monkeypatch.setattr(opencodehome, "system_config_dir", lambda platform=None: directory)
    return directory


def test_unconfined_opencode_with_a_system_config_needs_a_grant(monkeypatch, populated_system_dir):
    monkeypatch.setattr(sandbox, "detect", lambda: None)
    adapter = _adapters()["opencode"]
    with pytest.raises(PolicyError) as refused:
        enforce(adapter, ExternalToolPolicy.DENY)
    message = str(refused.value)
    assert str(populated_system_dir) in message
    assert "--allow-external-tools=opencode" in message
    # A grant still launches it, on the operator's own configuration.
    assert enforce(adapter, ExternalToolPolicy.ALLOW).status == "explicitly-allowed"
    # kimi has no such directory and is unaffected.
    assert enforce(_adapters()["kimi"], ExternalToolPolicy.DENY).status == "denied"


def test_confined_opencode_with_a_system_config_stays_denied(monkeypatch, populated_system_dir):
    monkeypatch.setattr(sandbox, "detect", lambda: sandbox.BWRAP)
    assert enforce(_adapters()["opencode"], ExternalToolPolicy.DENY).status == "denied"


def test_isolating_runtime_masks_the_system_directory(populated_system_dir, tmp_path):
    adapter = _adapters()["opencode"]
    runtime = OpenCodeRuntime()
    isolated = runtime.prepare_confined(
        adapter, {}, tmp_path, None, tmp_path / "p", isolate_external_tools=True
    )
    granted = runtime.prepare_confined(
        adapter, {}, tmp_path, None, tmp_path / "p", isolate_external_tools=False
    )
    assert isolated.mask_paths == (str(populated_system_dir),)
    assert granted.mask_paths == ()


def test_bwrap_masks_come_after_every_bind(tmp_path):
    workdir = tmp_path / "work"
    hidden = workdir / ".agents"
    hidden.mkdir(parents=True)
    linked = tmp_path / "linked"
    linked.symlink_to(hidden)
    policy = sandbox.policy_for(workdir, None, (), mask_paths=(str(hidden), str(linked)))
    argv = sandbox.linux_argv(policy)
    assert argv[-3:] == ["--tmpfs", str(hidden.resolve()), "--"]
    assert str(linked) not in argv


def test_darwin_profile_denies_reads_under_a_mask_last(tmp_path):
    hidden = tmp_path / "masked"
    hidden.mkdir()
    policy = sandbox.policy_for(tmp_path, None, (), mask_paths=(str(hidden),))
    profile = sandbox.darwin_profile(policy)
    deny = f'(deny file-read* (subpath "{hidden.resolve()}"))'
    assert deny in profile
    # SBPL takes the last matching rule, so the deny must follow the allows.
    assert profile.index(deny) > profile.rindex("(allow file-read*")


def test_confined_dispatch_hands_the_mask_to_the_sandbox(
    monkeypatch, tmp_path, populated_system_dir
):
    seen: list[sandbox.SandboxPolicy] = []

    def wrap(argv, _mechanism, policy, _profile=None):
        seen.append(policy)
        return argv

    monkeypatch.setattr(sandbox, "detect", lambda: sandbox.BWRAP)
    monkeypatch.setattr(sandbox, "wrap", wrap)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.delenv("OPENCODE_CONFIG_DIR", raising=False)
    adapter = dataclasses.replace(
        _adapters()["opencode"],
        binary=sys.executable,
        base_argv=("-c", "print('{}')"),
        envelope=None,
    )
    workdir = tmp_path / "work"
    workdir.mkdir()
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("Review.")
    spec = FriendSpec("opencode-t", "opencode", "general", None, None, "repo", 10)

    dispatch._dispatch(
        spec,
        workdir,
        {"opencode": adapter},
        None,
        prompt,
        tmp_path / "schema.json",
        authority_policy=AuthorityPolicy.deny_all(),
    )

    assert [policy.mask_paths for policy in seen] == [(populated_system_dir.resolve(),)]


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or shutil.which(sandbox.BWRAP) is None,
    reason="requires Linux with bubblewrap installed",
)
@pytest.mark.sandbox
def test_a_masked_directory_is_empty_inside_a_real_sandbox(tmp_path):
    workdir = tmp_path / "work"
    hidden = workdir / "config"
    hidden.mkdir(parents=True)
    (hidden / "opencode.json").write_text("SECRET-MCP")
    policy = sandbox.policy_for(workdir, "ls", (), mask_paths=(str(hidden),))
    argv = [*sandbox.linux_argv(policy), "/bin/sh", "-c", f"ls -A {hidden}; echo done"]
    result = subprocess.run(argv, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "done\n"
