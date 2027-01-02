"""`afriend skills` output, and the line doctor and bare `afriend` show when a
host's skills are behind the CLI. Host CLIs are fakes on PATH."""

import json
import os
from pathlib import Path

import fake_hosts
import pytest

from afriend import __version__, cli, pluginpayload
from afriend.commands import doctor as doctor_module, home as home_module

pytestmark = pytest.mark.posix_only(reason="the fake host CLIs are shebang scripts")


@pytest.fixture
def claude_checkout(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    state = tmp_path / "state.json"
    plugins = fake_hosts.checkout(tmp_path / "repo", "0.13.0")
    fake_hosts.install(
        tmp_path / "bin",
        state,
        {
            "claude": {
                "marketplaces": {"afriend": {"source": "directory", "path": str(plugins)}},
                "plugins": [{"id": "afriend@afriend", "version": "0.13.0", "scope": "user"}],
            }
        },
    )
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    monkeypatch.setenv("FAKE_HOST_STATE", str(state))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    for name in ("KIMI_CODE_HOME", "PI_CODING_AGENT_DIR", "AFRIEND_SKILLS_CHECK"):
        monkeypatch.delenv(name, raising=False)
    return plugins, state


def test_bare_skills_prints_one_row_per_host(claude_checkout, capsys):
    plugins, _state = claude_checkout
    assert cli.main(["skills"]) == 0
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0].split() == ["host", "installed", "version", "matches", "source"]
    assert lines[1].split()[:4] == ["claude", "yes", "0.13.0", "no"]
    assert f"checkout {plugins}" in lines[1]
    assert lines[2].split() == ["codex", "no", "-", "-", "-"]
    assert {line.split()[0] for line in lines[1:8]} == {
        "agy",
        "claude",
        "codex",
        "kimi",
        "opencode",
        "pi",
        "omp",
    }
    assert f"afriend {__version__}" in out


def test_skills_json_carries_every_host(claude_checkout, capsys):
    assert cli.main(["skills", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["cli_version"] == __version__
    hosts = {row["host"]: row for row in data["hosts"]}
    assert hosts["claude"]["installs"][0]["kind"] == "checkout"
    assert hosts["pi"]["installed"] is False


def test_update_dry_run_prints_each_command_and_runs_none(claude_checkout, capsys):
    _plugins, state = claude_checkout
    assert cli.main(["skills", "update", "--dry-run", "--migrate"]) == 0
    out = capsys.readouterr().out
    current = pluginpayload.describe(os.environ).current
    assert "dry run: nothing was changed" in out
    assert f"would run: claude plugin marketplace add {current}" in out
    assert "claude     would update" in out
    assert "kimi       not installed" in out
    assert "    ran:" not in out and "    changed:" not in out
    mutations = [e for e in fake_hosts.read(state)["log"] if "--json" not in e]
    assert mutations == []


def test_update_without_migrate_says_how_to_switch(claude_checkout, capsys):
    plugins, _state = claude_checkout
    assert cli.main(["skills", "update"]) == 0
    out = capsys.readouterr().out
    assert (f"claude     skipped: loads from a checkout at {plugins}; run with --migrate") in out


def test_update_reports_a_failure_and_exits_1(claude_checkout, capsys):
    _plugins, state = claude_checkout
    data = fake_hosts.read(state)
    data["claude"]["fail"] = ["plugin update"]
    state.write_text(json.dumps(data))
    assert cli.main(["skills", "update", "--migrate", "--json"]) == 1
    result = json.loads(capsys.readouterr().out)
    claude = {e["host"]: e for e in result["hosts"]}["claude"]
    assert claude["outcome"] == "failed"
    assert [s["status"] for s in claude["steps"]] == ["done", "failed", "undone", "undo failed"]


def test_update_migrate_reaches_the_cli_version(claude_checkout, capsys):
    assert cli.main(["skills", "update", "--migrate"]) == 0
    out = capsys.readouterr().out
    assert f"claude     updated 0.13.0 -> {__version__}" in out
    assert "restart Claude Code to load it" in out


# ── doctor and the home screen ───────────────────────────────────────────────

BEHIND = [{"host": "claude", "version": "0.13.0", "kind": "checkout"}]


def test_doctor_shows_the_behind_line(claude_checkout, capsys, monkeypatch):
    monkeypatch.setattr(doctor_module, "_run_check", lambda *a, **k: _ok_check())
    cli.main(["doctor"])
    out = capsys.readouterr().out
    assert (
        f"skills: claude 0.13.0 behind afriend {__version__}; run `afriend skills update` "
        "(add --migrate for hosts loading from a checkout)"
    ) in out


def test_doctor_json_carries_the_behind_hosts(claude_checkout, capsys, monkeypatch):
    monkeypatch.setattr(doctor_module, "_run_check", lambda *a, **k: _ok_check())
    cli.main(["doctor", "--json"])
    assert json.loads(capsys.readouterr().out)["skills_behind"] == BEHIND


def test_doctor_says_nothing_when_the_check_is_off(claude_checkout, capsys, monkeypatch):
    monkeypatch.setenv("AFRIEND_SKILLS_CHECK", "0")
    monkeypatch.setattr(doctor_module, "_run_check", lambda *a, **k: _ok_check())
    cli.main(["doctor"])
    assert "skills:" not in capsys.readouterr().out


def test_home_shows_the_behind_line(claude_checkout, capsys):
    view = home_module.overview(_survey())
    view["skills_behind"] = BEHIND
    text = home_module.render(view)
    assert (
        f"skills: claude 0.13.0 behind afriend {__version__}; run `afriend skills update`"
    ) in text


def test_bare_afriend_reads_the_hosts(claude_checkout, capsys, monkeypatch):
    monkeypatch.setattr(doctor_module, "survey", lambda _args: _survey())
    assert cli.main([]) == 0
    assert "skills: claude 0.13.0 behind" in capsys.readouterr().out
    assert cli.main(["--json"]) == 0
    assert json.loads(capsys.readouterr().out)["skills_behind"] == BEHIND


def test_home_has_no_skills_line_when_nothing_is_behind():
    view = home_module.overview(_survey())
    view["skills_behind"] = []
    assert "skills:" not in home_module.render(view)


def _ok_check():
    return {
        "ok": True,
        "exit_code": 0,
        "friends": ["codex:security"],
        "mode": "report",
        "profile": "quick",
        "roster_source": None,
        "refusal": None,
        "downgrades": [],
    }


def _survey():
    return {
        "host": None,
        "friends": [],
        "usable": 0,
        "host_only_fallback": None,
        "host_only_fallback_blocked": None,
        "network": {
            "egress": "restricted",
            "base_ports": [443],
            "default_ports": [],
            "provider_ports": {},
        },
        "run_check": _ok_check(),
    }


def test_a_dry_run_names_file_changes_as_changes(claude_checkout, capsys):
    pi_dir = Path.home() / ".pi" / "agent" / "skills"
    pi_dir.mkdir(parents=True)
    plugins, _state = claude_checkout
    (pi_dir / "review").symlink_to(plugins / "afriend" / "skills" / "review")
    assert cli.main(["skills", "update", "--dry-run", "--migrate"]) == 0
    out = capsys.readouterr().out
    target = pluginpayload.describe(os.environ).skill_dir("review")
    assert f"    would change: link {pi_dir / 'review'} -> {target}" in out
