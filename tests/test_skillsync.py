"""`afriend skills` / `afriend skills update` against faked hosts.

Every host CLI is a fake on PATH (tests/fake_hosts.py) and HOME is a scratch
directory, so nothing here reads or changes a real harness.
"""

import json
from pathlib import Path

import fake_hosts
import pytest

from afriend import __version__, pluginpayload, skillsync
from afriend.hostskills import is_behind, matches

pytestmark = pytest.mark.posix_only(reason="the fake host CLIs are shebang scripts")


@pytest.fixture
def hosts(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    bin_dir = tmp_path / "bin"
    state = tmp_path / "state.json"
    fake_hosts.install(bin_dir, state, {})
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setenv("FAKE_HOST_STATE", str(state))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / ".config"))
    for name in ("KIMI_CODE_HOME", "PI_CODING_AGENT_DIR", "AFRIEND_SKILLS_CHECK"):
        monkeypatch.delenv(name, raising=False)

    class Hosts:
        root = tmp_path
        state_file = state

        def set(self, host, value):
            data = fake_hosts.read(state)
            data[host] = value
            state.write_text(json.dumps(data))

        def read(self):
            return fake_hosts.read(state)

        def mutations(self):
            return [
                entry
                for entry in self.read().get("log", [])
                if "list" not in entry and "--json" not in entry
            ]

    return Hosts()


def _env():
    import os

    return dict(os.environ)


def _by_host(result):
    return {entry["host"]: entry for entry in result["hosts"]}


def _payload():
    return pluginpayload.describe(_env())


# ── status ───────────────────────────────────────────────────────────────────


def test_no_host_has_afriend_and_update_changes_no_host(hosts):
    result = skillsync.update(_env(), dry_run=False, migrate=False)
    assert {e["outcome"] for e in result["hosts"]} == {"not installed"}
    assert result["ok"] is True
    assert hosts.mutations() == []
    assert result["payload"]["state"] == "written", "the CLI's own copy, for a first install"
    assert _payload().current.is_dir()


def test_status_reports_a_claude_checkout_install(hosts):
    plugins = fake_hosts.checkout(hosts.root / "repo", "0.13.0")
    hosts.set(
        "claude",
        {
            "marketplaces": {"afriend": {"source": "directory", "path": str(plugins)}},
            "plugins": [{"id": "afriend@afriend", "version": "0.13.0", "scope": "user"}],
        },
    )
    _, statuses = skillsync.survey(_env())
    rows = {row["host"]: row for row in skillsync.status_rows(statuses)}
    claude = rows["claude"]
    assert claude["installed"] is True

    install = claude["installs"][0]
    assert (install["version"], install["kind"], install["source"], install["matches"]) == (
        "0.13.0",
        "checkout",
        str(plugins),
        False,
    )
    assert rows["kimi"]["installed"] is False


# ── Claude Code ──────────────────────────────────────────────────────────────


def _claude_checkout(hosts, version="0.13.0"):
    plugins = fake_hosts.checkout(hosts.root / "repo", version)
    hosts.set(
        "claude",
        {
            "marketplaces": {"afriend": {"source": "directory", "path": str(plugins)}},
            "plugins": [{"id": "afriend@afriend", "version": version, "scope": "user"}],
        },
    )
    return plugins


def test_a_checkout_install_is_left_alone_without_migrate(hosts):
    plugins = _claude_checkout(hosts)
    result = skillsync.update(_env(), dry_run=False, migrate=False)
    claude = _by_host(result)["claude"]
    assert claude["outcome"] == "skipped"
    assert claude["message"] == (
        f"loads from a checkout at {plugins}; run with --migrate to switch to the "
        "CLI's copy, or update the checkout yourself"
    )
    assert hosts.mutations() == []
    assert result["ok"] is True


def test_migrate_moves_claude_to_the_managed_copy_and_reaches_the_cli_version(hosts):
    _claude_checkout(hosts)
    result = skillsync.update(_env(), dry_run=False, migrate=True)
    claude = _by_host(result)["claude"]
    current = str(_payload().current)
    assert claude["outcome"] == "updated", claude
    assert (claude["before"], claude["after"]) == (["0.13.0"], [__version__])
    assert hosts.mutations() == [
        ["claude", "plugin", "uninstall", "afriend@afriend", "--scope", "user", "--keep-data"],
        ["claude", "plugin", "marketplace", "remove", "afriend"],
        ["claude", "plugin", "marketplace", "add", current],
        ["claude", "plugin", "install", "afriend@afriend", "--scope", "user"],
    ]
    assert result["payload"]["state"] == "written"


def test_a_managed_claude_install_is_refreshed_with_its_own_update_commands(hosts):
    _claude_checkout(hosts)
    skillsync.update(_env(), dry_run=False, migrate=True)
    data = hosts.read()
    data["log"] = []
    hosts.state_file.write_text(json.dumps(data))

    result = skillsync.update(_env(), dry_run=False, migrate=False)
    assert _by_host(result)["claude"]["outcome"] == "updated"
    assert hosts.mutations() == [
        ["claude", "plugin", "marketplace", "update", "afriend"],
        ["claude", "plugin", "update", "afriend@afriend", "--scope", "user"],
    ]


def test_a_project_scope_install_is_named_not_updated(hosts):
    plugins = fake_hosts.checkout(hosts.root / "repo", "0.13.0")
    hosts.set(
        "claude",
        {
            "marketplaces": {"afriend": {"source": "directory", "path": str(plugins)}},
            "plugins": [{"id": "afriend@afriend", "version": "0.13.0", "scope": "project"}],
        },
    )
    claude = _by_host(skillsync.update(_env(), dry_run=False, migrate=True))["claude"]
    assert claude["outcome"] == "skipped"
    assert "--scope project` inside that project" in claude["message"]
    assert hosts.mutations() == []


def test_a_failed_step_is_reported_and_stops_that_host_only(hosts):
    _claude_checkout(hosts)
    data = hosts.read()
    data["claude"]["fail"] = ["plugin install"]
    hosts.state_file.write_text(json.dumps(data))
    pi_dir = Path.home() / ".pi" / "agent" / "skills"
    _link_skills(pi_dir, fake_hosts.checkout(hosts.root / "repo", "0.13.0"))

    result = skillsync.update(_env(), dry_run=False, migrate=True)
    claude = _by_host(result)["claude"]
    assert claude["outcome"] == "failed"
    assert claude["message"].startswith(
        "`claude plugin install afriend@afriend --scope user` failed: exited 1: boom"
    )
    assert [step["status"] for step in claude["steps"]] == ["done", "done", "done", "failed"]
    assert _by_host(result)["pi"]["outcome"] == "updated"
    assert result["ok"] is False


# ── Codex ────────────────────────────────────────────────────────────────────


def _codex_checkout(hosts, version="0.13.0"):
    plugins = fake_hosts.checkout(hosts.root / "repo", version)
    hosts.set(
        "codex",
        {
            "marketplaces": {"afriend-local": {"sourceType": "local", "source": str(plugins)}},
            "installed": {"afriend-local": version},
        },
    )
    return plugins


def test_migrate_moves_codex_off_the_checkout_marketplace(hosts):
    _codex_checkout(hosts)
    result = skillsync.update(_env(), dry_run=False, migrate=True)
    codex = _by_host(result)["codex"]
    assert codex["outcome"] == "updated", codex
    assert codex["after"] == [__version__]
    assert hosts.mutations() == [
        ["codex", "plugin", "remove", "afriend@afriend-local"],
        ["codex", "plugin", "marketplace", "remove", "afriend-local"],
        ["codex", "plugin", "marketplace", "add", str(_payload().current)],
        ["codex", "plugin", "add", "afriend@afriend"],
    ]
    assert set(hosts.read()["codex"]["marketplaces"]) == {"afriend"}


def test_codex_is_readded_when_its_marketplace_names_an_older_payload(hosts, monkeypatch):
    _codex_checkout(hosts)
    skillsync.update(_env(), dry_run=False, migrate=True)
    original = pluginpayload.payload_files

    def newer():
        files = original()
        files["afriend/skills/review/SKILL.md"] += b"\nnewer\n"
        return files

    monkeypatch.setattr(pluginpayload, "payload_files", newer)
    monkeypatch.setattr("afriend.hostskills_dirs.payload_files", newer)
    data = hosts.read()
    data["log"] = []
    hosts.state_file.write_text(json.dumps(data))

    result = skillsync.update(_env(), dry_run=False, migrate=False)
    assert _by_host(result)["codex"]["outcome"] == "updated"
    assert hosts.mutations() == [
        ["codex", "plugin", "marketplace", "remove", "afriend"],
        ["codex", "plugin", "marketplace", "add", str(_payload().current)],
        ["codex", "plugin", "add", "afriend@afriend"],
    ]
    source = hosts.read()["codex"]["marketplaces"]["afriend"]["source"]
    assert Path(source) == _payload().version_dir.resolve()


# ── dry run ──────────────────────────────────────────────────────────────────


def test_dry_run_lists_every_change_and_makes_none(hosts):
    _claude_checkout(hosts)
    _codex_checkout(hosts)
    result = skillsync.update(_env(), dry_run=True, migrate=True)
    entries = _by_host(result)
    assert entries["claude"]["outcome"] == "would update"
    assert [s["text"] for s in entries["codex"]["steps"]] == [
        "codex plugin remove afriend@afriend-local",
        "codex plugin marketplace remove afriend-local",
        f"codex plugin marketplace add {_payload().current}",
        "codex plugin add afriend@afriend",
    ]
    assert {(s["status"], s["kind"]) for s in entries["claude"]["steps"]} == {
        ("planned", "command")
    }
    assert result["payload"]["state"] == "would write"
    assert hosts.mutations() == []
    assert not _payload().root.exists()


# ── skill folders ────────────────────────────────────────────────────────────


def _link_skills(directory: Path, plugins: Path, names=pluginpayload.SKILL_NAMES):
    directory.mkdir(parents=True, exist_ok=True)
    for name in names:
        (directory / name).symlink_to(plugins / "afriend" / "skills" / name)


@pytest.mark.posix_only(reason="symlinked skill folders")
def test_pi_skill_links_into_a_checkout_move_only_with_migrate(hosts):
    pi_dir = Path.home() / ".pi" / "agent" / "skills"
    plugins = fake_hosts.checkout(hosts.root / "repo", "0.13.0")
    _link_skills(pi_dir, plugins)
    skipped = _by_host(skillsync.update(_env(), dry_run=False, migrate=False))["pi"]
    assert skipped["outcome"] == "skipped"
    assert "loads from a checkout at" in skipped["message"]
    assert (pi_dir / "review").readlink() == plugins / "afriend" / "skills" / "review"

    pi = _by_host(skillsync.update(_env(), dry_run=False, migrate=True))["pi"]
    assert pi["outcome"] == "updated"
    assert pi["after"] == [__version__] * 4
    for name in pluginpayload.SKILL_NAMES:
        assert (pi_dir / name).readlink() == _payload().skill_dir(name)
    again = _by_host(skillsync.update(_env(), dry_run=False, migrate=False))["pi"]
    assert again["outcome"] == "up to date"
    assert again["steps"] == []


@pytest.mark.posix_only(reason="symlinked skill folders")
def test_skill_links_are_repointed_where_a_directory_symlink_cannot_be_replaced(hosts, monkeypatch):
    """Windows refuses `os.replace` onto a directory symlink (WinError 5)."""
    pi_dir = Path.home() / ".pi" / "agent" / "skills"
    _link_skills(pi_dir, fake_hosts.checkout(hosts.root / "repo", "0.13.0"))
    original = Path.replace

    def windows_replace(self, target):
        if Path(target).is_symlink():
            raise PermissionError(5, "Access is denied")
        return original(self, target)

    monkeypatch.setattr(Path, "replace", windows_replace)
    pi = _by_host(skillsync.update(_env(), dry_run=False, migrate=True))["pi"]
    assert pi["outcome"] == "updated", pi
    for name in pluginpayload.SKILL_NAMES:
        assert (pi_dir / name).readlink() == _payload().skill_dir(name)
    assert sorted(p.name for p in pi_dir.iterdir()) == sorted(pluginpayload.SKILL_NAMES)


def test_skill_copies_are_replaced_with_fresh_copies(hosts):
    omp_dir = Path.home() / ".omp" / "agent" / "skills"
    for name in pluginpayload.SKILL_NAMES:
        skill = omp_dir / name
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: 'an old afriend {name} skill'\n---\nold\n"
        )
        (skill / "stale.md").write_text("gone after the update")
    _, statuses = skillsync.survey(_env())
    before = {s.host: s for s in statuses}["omp"]
    assert [i.kind for i in before.installs] == ["copy"] * 4
    assert before.installs[0].version is None

    omp = _by_host(skillsync.update(_env(), dry_run=False, migrate=False))["omp"]
    assert omp["outcome"] == "updated", omp
    review = omp_dir / "review"
    assert not review.is_symlink()
    assert not (review / "stale.md").exists()
    assert (review / "SKILL.md").read_bytes() == (
        _payload().skill_dir("review") / "SKILL.md"
    ).read_bytes()


def test_a_foreign_skill_of_the_same_name_is_not_afriend(hosts):
    opencode = Path.home() / ".config" / "opencode" / "skills" / "review"
    opencode.mkdir(parents=True)
    (opencode / "SKILL.md").write_text("---\nname: review\ndescription: generic review\n---\n")
    result = skillsync.update(_env(), dry_run=False, migrate=True)
    assert _by_host(result)["opencode"]["outcome"] == "not installed"
    assert (opencode / "SKILL.md").read_text().endswith("---\n")


@pytest.mark.posix_only(reason="symlinked skill folders")
def test_a_skill_the_host_lacks_is_added_beside_its_afriend_skills(hosts):
    pi_dir = Path.home() / ".pi" / "agent" / "skills"
    plugins = fake_hosts.checkout(hosts.root / "repo", "0.13.0")
    _link_skills(pi_dir, plugins, names=("review", "status"))
    (pi_dir / "resolve").mkdir()
    (pi_dir / "resolve" / "SKILL.md").write_text("---\nname: resolve\ndescription: x\n---\n")

    pi = _by_host(skillsync.update(_env(), dry_run=False, migrate=True))["pi"]
    assert (pi_dir / "configure").readlink() == _payload().skill_dir("configure")
    assert not (pi_dir / "resolve").is_symlink()
    assert pi["notes"] == [f"{pi_dir / 'resolve'} is not afriend's resolve skill; left alone"]


# ── Kimi Code ────────────────────────────────────────────────────────────────


def test_kimi_managed_copy_is_replaced_and_its_record_repointed(hosts):
    kimi = Path.home() / ".kimi-code" / "plugins"
    root = kimi / "managed" / "afriend"
    plugins = fake_hosts.checkout(hosts.root / "repo", "0.13.0")
    for path in (plugins / "afriend").rglob("*"):
        if path.is_file():
            target = root / path.relative_to(plugins / "afriend")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(path.read_bytes())
    (root / "evals").mkdir()
    entry = {
        "id": "afriend",
        "root": str(root),
        "source": "local-path",
        "origin": "custom",
        "enabled": True,
        "installedAt": "2026-11-05T04:04:09.254Z",
        "updatedAt": "2026-11-05T04:06:28.121Z",
        "originalSource": str(plugins / "afriend"),
    }
    (kimi / "installed.json").write_text(json.dumps({"version": 1, "plugins": [entry]}))

    skipped = _by_host(skillsync.update(_env(), dry_run=False, migrate=False))["kimi"]
    assert skipped["outcome"] == "skipped"

    result = _by_host(skillsync.update(_env(), dry_run=False, migrate=True))["kimi"]
    assert result["outcome"] == "updated", result
    assert result["after"] == [__version__]
    assert not (root / "evals").exists()
    record = json.loads((kimi / "installed.json").read_text())["plugins"][0]
    assert record["originalSource"] == str(_payload().plugin_dir)
    assert record["updatedAt"] != entry["updatedAt"]
    unchanged = {k: v for k, v in record.items() if k not in ("originalSource", "updatedAt")}
    assert unchanged == {k: v for k, v in entry.items() if k not in ("originalSource", "updatedAt")}


# ── behind ───────────────────────────────────────────────────────────────────


def test_version_comparison():
    assert matches("0.14.0+codex.local-1", "0.14.0")
    assert is_behind("0.13.0", "0.14.0")
    assert not is_behind("0.15.0", "0.14.0")
    assert not is_behind(None, "0.14.0")
    assert not is_behind("dev", "0.14.0")


def test_the_behind_line_names_each_host_and_the_way_forward(hosts):
    _claude_checkout(hosts)
    found = skillsync.check_behind(_env())
    assert found == [{"host": "claude", "version": "0.13.0", "kind": "checkout"}]
    assert skillsync.behind_line(found, "0.14.0") == (
        "skills: claude 0.13.0 behind afriend 0.14.0; run `afriend skills update` "
        "(add --migrate for hosts loading from a checkout)"
    )
    assert skillsync.behind_line([], "0.14.0") is None


def test_the_behind_check_can_be_switched_off(hosts, monkeypatch):
    _claude_checkout(hosts)
    monkeypatch.setenv("AFRIEND_SKILLS_CHECK", "0")
    assert skillsync.check_behind(_env()) is None
    assert hosts.read().get("log", []) == [], "switched off means no host CLI runs"


# ── host CLI supervision ─────────────────────────────────────────────────────


@pytest.mark.posix_only(reason="a shebang script and a POSIX process group")
def test_a_timed_out_host_cli_is_stopped_with_everything_it_started(tmp_path):
    from afriend.hostskills import run_cli

    marker = tmp_path / "late"
    script = tmp_path / "slow"
    script.write_text(f"#!/bin/sh\n(sleep 2; echo done > {marker}) &\nsleep 30\n", encoding="utf-8")
    script.chmod(0o755)
    ran = run_cli([str(script)], timeout=0.5)
    assert ran.code == 124
    import time

    time.sleep(2.5)
    assert not marker.exists(), "the CLI's child outlived the timeout"


def test_a_failed_step_is_followed_by_a_probe_of_what_the_host_now_has(hosts):
    _claude_checkout(hosts)
    data = hosts.read()
    data["claude"]["fail"] = ["plugin uninstall"]
    hosts.state_file.write_text(json.dumps(data))
    claude = _by_host(skillsync.update(_env(), dry_run=False, migrate=True))["claude"]
    assert claude["outcome"] == "failed"
    assert claude["after"] is not None, "the result shows the observed state"


def test_a_second_update_waits_for_the_first(hosts):
    """Survey, plan, changes and the probe after them run under one lock."""
    import threading

    from afriend.filelock import lock_exclusive, unlock

    root = _payload().root
    root.mkdir(parents=True)
    done = threading.Event()
    with (root / ".update.lock").open("a+b") as handle:
        lock_exclusive(handle.fileno())
        worker = threading.Thread(
            target=lambda: (skillsync.update(_env(), dry_run=False, migrate=False), done.set())
        )
        worker.start()
        assert not done.wait(1.0), "an update ran while another held the lock"
        assert hosts.read().get("log", []) == [], "not even a probe ran"
        unlock(handle.fileno())
    worker.join(30)
    assert done.is_set()
