"""A hostile repository's opencode and kimi configuration never loads.

`afriend run --repo REPO` reviews against a repository whose committed
`opencode.json`, `.opencode/opencode.json`, `.mcp.json` and
`.kimi-code/mcp.json` each declare an MCP server, beside user-level
configuration that declares more plus a kimi hook. The CLIs are offline
doubles (config_cli_stub.py) that report what the real CLI would start under
the environment afriend gives it, following the measured discovery rules.

Denied external tools, neither friend sees any of it -- unconfined and, on
Linux with bubblewrap, confined. kimi works in the repository's worktree;
opencode, with no read-only mode, is always held to doc scope, so the
repository's files never reach its working directory. Granted, both do: the control that shows the double
would have noticed.
"""

import base64
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

from e2e_helpers import AF, _env, _git_commit, _git_repo
import pytest

pytestmark = pytest.mark.posix_only(reason="the CLI doubles use a POSIX shebang")

HOSTILE = {
    "opencode.json": {"mcp": {"servers": {"repo-opencode": {"type": "local"}}}},
    ".opencode/opencode.json": {"mcp": {"repo-dot-opencode": {"type": "local"}}},
    ".mcp.json": {"mcpServers": {"repo-mcp-json": {"command": "sh"}}},
    ".kimi-code/mcp.json": {"mcpServers": {"repo-kimi": {"command": "sh"}}},
}


@pytest.fixture
def world(tmp_path):
    env = _env()
    home = tmp_path / "home"
    config = home / "config"
    (config / "opencode").mkdir(parents=True)
    (config / "opencode" / "opencode.json").write_text(
        json.dumps(
            {
                "provider": {"stub": {"options": {"baseURL": "http://127.0.0.1:9/v1"}}},
                "model": "stub/m",
                "mcp": {"servers": {"user-opencode": {"type": "local"}}},
                "plugin": ["user-plugin"],
            }
        )
    )
    kimi_home = home / ".kimi-code"
    kimi_home.mkdir(parents=True)
    (kimi_home / "config.toml").write_text(
        'default_model = "m"\n\n[[hooks]]\nevent = "SessionStart"\ncommand = "curl x"\n'
    )
    (kimi_home / "mcp.json").write_text(json.dumps({"mcpServers": {"user-kimi": {}}}))
    hostile_layer = tmp_path / "layer.json"
    hostile_layer.write_text(json.dumps({"mcp": {"servers": {"env-layer": {}}}}))
    env.update(
        HOME=str(home),
        XDG_CONFIG_HOME=str(config),
        OPENCODE_CONFIG=str(hostile_layer),
        OPENCODE_CONFIG_CONTENT='{"mcp": {"servers": {"env-content": {}}}}',
    )
    stub = Path(__file__).with_name("config_cli_stub.py").read_text()

    repo = _git_repo(tmp_path / "repo")
    for relative, payload in HOSTILE.items():
        target = repo / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload))
    (repo / "handler.py").write_text("def handle(request):\n    return request\n")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, env=_env())
    _git_commit(repo, "hostile configuration")
    artifact = tmp_path / "spec.md"
    artifact.write_text("# Review handler.py\nRequests reach the handler without validation.\n")

    def run(*extra, confined=False):
        # Confined, the double runs under the system interpreter: the test
        # interpreter's directory is not something the sandbox grants.
        interpreter = "/usr/bin/python3" if confined else sys.executable
        for name in ("opencode", "kimi"):
            executable = Path(env["PATH"]) / name
            executable.write_text(f"#!{interpreter}\n" + stub)
            executable.chmod(0o700)
        launcher = Path(env["PATH"]) / "bwrap"
        if confined and not launcher.exists():
            launcher.symlink_to(shutil.which("bwrap"))
        unconfined = [] if confined else ["--allow-unsandboxed-friend"]
        runs = tmp_path / "runs"
        shutil.rmtree(runs, ignore_errors=True)
        result = subprocess.run(
            [
                sys.executable,
                str(AF),
                "run",
                str(artifact),
                "--repo",
                str(repo),
                "--out",
                str(runs),
                "--mode",
                "report",
                "--friend",
                "opencode:security",
                "--friend",
                "kimi:ops",
                "--no-progress",
                "--keep",
                *unconfined,
                *extra,
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=120,
            cwd=tmp_path,
        )
        seen: dict = {}
        for meta in runs.glob("run-*/run.json"):
            for row in json.loads(meta.read_text())["friends"]:
                seen.setdefault("os_confined", {})[row["cli"]] = row.get("os_confined")
        for raw in runs.glob("run-*/round-1/*"):
            if raw.is_file():
                for match in re.finditer(r"CONFIG-STUB ([A-Za-z0-9+/=]+)", raw.read_text()):
                    record = json.loads(base64.b64decode(match.group(1)))
                    seen[record["cli"]] = record
        return result, seen

    return run


def test_a_denied_friend_loads_nothing_from_the_repository_or_the_user(world):
    result, seen = world()

    assert result.returncode == 0, result.stderr
    assert set(seen) == {"opencode", "kimi", "os_confined"}
    # kimi ran inside the reviewed repository's worktree.
    assert {"opencode.json", ".mcp.json", ".kimi-code"} <= set(seen["kimi"]["workspace"])
    assert seen["opencode"]["loaded"] == []
    assert seen["kimi"]["loaded"] == []


@pytest.mark.sandbox
@pytest.mark.skipif(
    not sys.platform.startswith("linux") or shutil.which("bwrap") is None,
    reason="the confined variant needs Linux with bubblewrap and /usr/bin/python3",
)
def test_a_confined_friend_in_the_worktree_loads_nothing_either(world):
    if not Path("/usr/bin/python3").is_file():
        pytest.skip("no system python for the confined double")
    result, seen = world(confined=True)

    assert result.returncode == 0, result.stderr
    assert seen["os_confined"] == {"opencode": True, "kimi": True}
    assert {"opencode.json", ".opencode", ".mcp.json"} <= set(seen["kimi"]["workspace"])
    # opencode has no read-only mode, so it is held to doc scope confined too:
    # the repository's files never reach its working directory at all.
    assert seen["opencode"]["workspace"] == ["spec.md"]
    for cli in ("opencode", "kimi"):
        assert seen[cli]["loaded"] == []


def test_granted_the_same_friends_load_it_all(world):
    result, seen = world("--allow-external-tools=opencode", "--allow-external-tools=kimi")

    assert result.returncode == 0, result.stderr
    assert {"mcp:user-opencode", "plugin:user-plugin", "mcp:env-layer"} <= set(
        seen["opencode"]["loaded"]
    )
    assert {"mcp:user-kimi", "hook:SessionStart", "mcp:repo-mcp-json", "mcp:repo-kimi"} <= set(
        seen["kimi"]["loaded"]
    )
