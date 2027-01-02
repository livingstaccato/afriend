"""`afriend skills` / `afriend skills update` against faked hosts.

Every host CLI is a fake on PATH (tests/fake_hosts.py) and HOME is a scratch
directory, so nothing here reads or changes a real harness.
"""

import json
import os
from pathlib import Path
import shutil
import time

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
    # The checkout's marketplace shares the managed one's name: it is
    # repointed in place, never removed (which would uninstall everything
    # installed from it and delete their data).
    assert hosts.mutations() == [
        ["claude", "plugin", "marketplace", "add", current],
        ["claude", "plugin", "update", "afriend@afriend", "--scope", "user"],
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
    data["claude"]["fail_once"] = ["plugin update"]
    hosts.state_file.write_text(json.dumps(data))
    pi_dir = Path.home() / ".pi" / "agent" / "skills"
    _link_skills(pi_dir, fake_hosts.checkout(hosts.root / "repo", "0.13.0"))

    result = skillsync.update(_env(), dry_run=False, migrate=True)
    claude = _by_host(result)["claude"]
    assert claude["outcome"] == "failed"
    assert claude["message"].startswith(
        "`claude plugin update afriend@afriend --scope user` failed: exited 1: boom"
    )
    assert [(step["status"], step["text"]) for step in claude["steps"]] == [
        ("done", f"claude plugin marketplace add {_payload().current}"),
        ("failed", "claude plugin update afriend@afriend --scope user"),
        ("undone", f"claude plugin marketplace add {hosts.root / 'repo' / 'plugins'}"),
        ("undone", "claude plugin update afriend@afriend --scope user"),
    ]
    assert claude["after"] == ["0.13.0"], "rolled back to the checkout it loaded before"
    assert _by_host(result)["pi"]["outcome"] == "updated"
    assert result["ok"] is False


def test_a_shared_claude_marketplace_is_never_removed_or_repointed(hosts):
    """Removing a marketplace uninstalls everything from it and deletes its
    data; repointing it moves every plugin it serves."""
    plugins = _claude_checkout(hosts)
    data = hosts.read()
    data["claude"]["plugins"].append({"id": "other@afriend", "version": "1.0", "scope": "user"})
    hosts.state_file.write_text(json.dumps(data))
    claude = _by_host(skillsync.update(_env(), dry_run=False, migrate=True))["claude"]
    assert claude["outcome"] == "skipped"
    assert "also serves other@afriend (user)" in claude["message"]
    assert hosts.mutations() == []
    assert hosts.read()["claude"]["marketplaces"]["afriend"]["path"] == str(plugins)


def test_a_project_scope_install_survives_a_migration_of_the_user_scope(hosts):
    plugins = _claude_checkout(hosts)
    data = hosts.read()
    data["claude"]["plugins"].append(
        {"id": "afriend@afriend", "version": "0.13.0", "scope": "project"}
    )
    hosts.state_file.write_text(json.dumps(data))
    claude = _by_host(skillsync.update(_env(), dry_run=False, migrate=True))["claude"]
    assert claude["outcome"] == "updated", claude
    assert ["claude", "plugin", "marketplace", "remove", "afriend"] not in hosts.mutations()
    scopes = {p["scope"] for p in hosts.read()["claude"]["plugins"]}
    assert scopes == {"user", "project"}, "the project install is still there"
    assert any("project-scope install" in note for note in claude["notes"])
    assert plugins.exists()


def _claude_dev_marketplace(hosts, others=()):
    plugins = fake_hosts.checkout(hosts.root / "repo", "0.13.0")
    entries = [{"id": "afriend@afriend-dev", "version": "0.13.0", "scope": "user"}]
    entries += [{"id": f"{name}@afriend-dev", "version": "1.0", "scope": "user"} for name in others]
    hosts.set(
        "claude",
        {
            "marketplaces": {"afriend-dev": {"source": "directory", "path": str(plugins)}},
            "plugins": entries,
        },
    )


def test_claude_installs_the_managed_copy_before_uninstalling_the_old_one(hosts):
    _claude_dev_marketplace(hosts, others=("helper",))
    claude = _by_host(skillsync.update(_env(), dry_run=False, migrate=True))["claude"]
    assert claude["outcome"] == "updated", claude
    assert hosts.mutations() == [
        ["claude", "plugin", "marketplace", "add", str(_payload().current)],
        ["claude", "plugin", "install", "afriend@afriend", "--scope", "user"],
        ["claude", "plugin", "uninstall", "afriend@afriend-dev", "--scope", "user", "--keep-data"],
    ]
    ids = {p["id"] for p in hosts.read()["claude"]["plugins"]}
    assert ids == {"afriend@afriend", "helper@afriend-dev"}
    assert claude["notes"] == [
        "marketplace afriend-dev left configured: it still serves helper@afriend-dev (user)"
    ]


def test_claude_removes_an_old_marketplace_only_when_afriend_was_all_it_held(hosts):
    _claude_dev_marketplace(hosts)
    claude = _by_host(skillsync.update(_env(), dry_run=False, migrate=True))["claude"]
    assert claude["outcome"] == "updated", claude
    assert hosts.mutations()[-1] == ["claude", "plugin", "marketplace", "remove", "afriend-dev"]
    assert set(hosts.read()["claude"]["marketplaces"]) == {"afriend"}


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
        ["codex", "plugin", "marketplace", "add", str(_payload().current)],
        ["codex", "plugin", "add", "afriend@afriend"],
        ["codex", "plugin", "remove", "afriend@afriend-local"],
        ["codex", "plugin", "marketplace", "remove", "afriend-local"],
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
        f"codex plugin marketplace add {_payload().current}",
        "codex plugin add afriend@afriend",
        "codex plugin remove afriend@afriend-local",
        "codex plugin marketplace remove afriend-local",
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
    assert pi["after"] == [__version__] * len(pluginpayload.SKILL_NAMES)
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
    assert [i.kind for i in before.installs] == ["copy"] * len(pluginpayload.SKILL_NAMES)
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
    assert (pi_dir / "chat").readlink() == _payload().skill_dir("chat")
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
@pytest.mark.slow
def test_a_timed_out_host_cli_is_stopped_with_everything_it_started(tmp_path):
    from afriend.hostskills import run_cli

    child = tmp_path / "child"
    script = tmp_path / "slow"
    script.write_text(f"#!/bin/sh\nsleep 60 &\necho $! > {child}\nwait\n", encoding="utf-8")
    script.chmod(0o755)
    ran = run_cli([str(script)], timeout=5)
    assert ran.code == 124
    pid = int(child.read_text())
    deadline = time.monotonic() + 10
    while True:  # an orphan stays visible until init reaps it
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            break
        assert time.monotonic() < deadline, "the CLI's child outlived the timeout"
        time.sleep(0.05)


def test_a_failed_step_is_followed_by_a_probe_of_what_the_host_now_has(hosts):
    _claude_checkout(hosts)
    data = hosts.read()
    data["claude"]["fail"] = ["plugin update"]
    hosts.state_file.write_text(json.dumps(data))
    claude = _by_host(skillsync.update(_env(), dry_run=False, migrate=True))["claude"]
    assert claude["outcome"] == "failed"
    assert claude["after"] == ["0.13.0"], "the result shows the observed state"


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


# ── shared Codex marketplaces ────────────────────────────────────────────────


def test_a_shared_codex_marketplace_keeps_its_other_plugins(hosts):
    _codex_checkout(hosts)
    data = hosts.read()
    data["codex"]["others"] = {"afriend-local": ["helper"]}
    hosts.state_file.write_text(json.dumps(data))
    codex = _by_host(skillsync.update(_env(), dry_run=False, migrate=True))["codex"]
    assert codex["outcome"] == "updated", codex
    assert ["codex", "plugin", "marketplace", "remove", "afriend-local"] not in hosts.mutations()
    assert "afriend-local" in hosts.read()["codex"]["marketplaces"]
    assert codex["notes"] == ["marketplace afriend-local left configured: it also serves helper"]


def test_a_shared_codex_marketplace_named_afriend_is_left_alone(hosts):
    plugins = fake_hosts.checkout(hosts.root / "repo", "0.13.0")
    hosts.set(
        "codex",
        {
            "marketplaces": {"afriend": {"sourceType": "local", "source": str(plugins)}},
            "installed": {"afriend": "0.13.0"},
            "others": {"afriend": ["helper"]},
        },
    )
    codex = _by_host(skillsync.update(_env(), dry_run=False, migrate=True))["codex"]
    assert codex["outcome"] == "skipped"
    assert "also serves helper" in codex["message"]
    assert hosts.mutations() == []


# ── an update cut off part way ───────────────────────────────────────────────


def _managed_codex(hosts):
    _codex_checkout(hosts)
    skillsync.update(_env(), dry_run=False, migrate=True)


def test_a_failed_marketplace_swap_is_rolled_back(hosts, monkeypatch):
    _managed_codex(hosts)
    original = pluginpayload.payload_files

    def newer():
        files = original()
        files["afriend/skills/review/SKILL.md"] += b"\nnewer\n"
        return files

    monkeypatch.setattr(pluginpayload, "payload_files", newer)
    monkeypatch.setattr("afriend.hostskills_dirs.payload_files", newer)
    old_source = hosts.read()["codex"]["marketplaces"]["afriend"]["source"]
    data = hosts.read()
    data["codex"]["fail_once"] = ["plugin marketplace add"]
    hosts.state_file.write_text(json.dumps(data))
    codex = _by_host(skillsync.update(_env(), dry_run=False, migrate=False))["codex"]
    assert codex["outcome"] == "failed"
    assert [s["status"] for s in codex["steps"]] == ["done", "failed", "not run", "undone"]
    assert hosts.read()["codex"]["marketplaces"]["afriend"]["source"] == old_source
    assert codex["after"] == [__version__], "still installed, on the version it had"
    assert not (_pending("codex")).exists()


def _pending(name) -> Path:
    """Where an interrupted update of this host, in this home, is recorded."""
    host = next(h for h in skillsync.HOSTS if h.name == name)
    return skillsync._pending_file(skillsync._context(_env()), host)


def test_an_update_cut_off_part_way_is_repaired_by_the_next_one(hosts, monkeypatch):
    _managed_codex(hosts)
    original = pluginpayload.payload_files

    def newer():
        files = original()
        files["afriend/skills/review/SKILL.md"] += b"\nnewer\n"
        return files

    monkeypatch.setattr(pluginpayload, "payload_files", newer)
    monkeypatch.setattr("afriend.hostskills_dirs.payload_files", newer)
    data = hosts.read()
    data["codex"]["fail"] = ["plugin marketplace add"]  # the undo fails too
    hosts.state_file.write_text(json.dumps(data))
    codex = _by_host(skillsync.update(_env(), dry_run=False, migrate=False))["codex"]
    assert codex["outcome"] == "failed"
    assert codex["after"] == [], "afriend's marketplace is gone"
    assert (_pending("codex")).exists()

    data = hosts.read()
    data["codex"]["fail"] = []
    hosts.state_file.write_text(json.dumps(data))
    codex = _by_host(skillsync.update(_env(), dry_run=False, migrate=False))["codex"]
    assert codex["outcome"] == "updated", codex
    assert codex["after"] == [__version__]
    assert codex["notes"][0].startswith("an earlier `afriend skills update` stopped part way")
    assert not (_pending("codex")).exists()


def test_a_host_never_installed_is_not_installed_into(hosts):
    """No record of an interrupted update: a host without afriend stays so."""
    hosts.set("codex", {"marketplaces": {}, "installed": {}})
    codex = _by_host(skillsync.update(_env(), dry_run=False, migrate=True))["codex"]
    assert codex["outcome"] == "not installed"
    assert hosts.mutations() == []


@pytest.mark.posix_only(reason="symlinked skill folders")
def test_skill_folders_removed_by_a_cut_off_update_are_put_back(hosts):
    pi_dir = Path.home() / ".pi" / "agent" / "skills"
    _link_skills(pi_dir, fake_hosts.checkout(hosts.root / "repo", "0.13.0"))
    skillsync.update(_env(), dry_run=False, migrate=True)
    pending = _pending("pi")
    record = {
        "host": "pi",
        "installs": [
            {"ident": str(pi_dir / name), "kind": "managed"} for name in pluginpayload.SKILL_NAMES
        ],
    }
    pending.parent.mkdir(parents=True, exist_ok=True)
    pending.write_text(json.dumps(record))
    for name in pluginpayload.SKILL_NAMES:
        (pi_dir / name).unlink()  # what a crash between two renames leaves

    pi = _by_host(skillsync.update(_env(), dry_run=False, migrate=False))["pi"]
    assert pi["outcome"] == "updated", pi
    for name in pluginpayload.SKILL_NAMES:
        assert (pi_dir / name).readlink() == _payload().skill_dir(name)
    assert not pending.exists()


# ── copied skill folders ─────────────────────────────────────────────────────


def _old_copies(directory: Path):
    for name in pluginpayload.SKILL_NAMES:
        skill = directory / name
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            f"---\nname: {name}\ndescription: 'an old afriend {name} skill'\n---\nold\n"
        )


def test_a_copy_of_unknown_version_is_reported_not_silently_current(hosts):
    _old_copies(Path.home() / ".omp" / "agent" / "skills")
    found = skillsync.check_behind(_env())
    assert {"host": "omp", "version": None, "kind": "copy"} in found
    assert skillsync.behind_line(found, "0.15.0") == (
        "skills: omp copy of unknown version behind afriend 0.15.0; run `afriend skills update`"
    )


def test_a_copy_afriend_wrote_keeps_its_version_after_the_cli_moves_on(hosts, monkeypatch):
    omp_dir = Path.home() / ".omp" / "agent" / "skills"
    _old_copies(omp_dir)
    skillsync.update(_env(), dry_run=False, migrate=False)
    assert skillsync.check_behind(_env()) == []

    original = pluginpayload.payload_files

    def newer():
        files = original()
        files["afriend/skills/review/SKILL.md"] += b"\nnewer\n"
        return files

    monkeypatch.setattr(pluginpayload, "payload_files", newer)
    monkeypatch.setattr("afriend.hostskills_dirs.payload_files", newer)
    _, statuses = skillsync.survey(_env())
    omp = {s.host: s for s in statuses}["omp"]
    review = next(i for i in omp.installs if i.ident.endswith("review"))
    assert review.version == __version__, "the record names what was written"
    assert {"host": "omp", "version": __version__, "kind": "copy"} in skillsync.behind(
        statuses, "999.0.0"
    )


def test_receiver_and_chat_only_link_stay_chat_only(hosts):
    from afriend.chat.setup import _file

    plugins = fake_hosts.checkout(hosts.root / "repo", "0.13.0")
    omp_dir = Path.home() / ".omp" / "agent" / "skills"
    _link_skills(omp_dir, plugins, names=("chat",))
    oc_dir = Path.home() / ".config" / "opencode" / "skills"
    skill = oc_dir / "chat" / "SKILL.md"
    content = b"---\nname: chat\ndescription: afriend chat\n---\n"
    assert _file(skill, content, True) == "installed"
    result = _by_host(skillsync.update(_env(), dry_run=False, migrate=True))
    assert result["opencode"]["outcome"] == "not installed"
    assert _file(skill, content, False) == "ready"
    assert list(oc_dir.iterdir()) == [oc_dir / "chat"]
    assert list(omp_dir.iterdir()) == [omp_dir / "chat"]
    assert (omp_dir / "chat").readlink() == _payload().skill_dir("chat")


# ── Antigravity ──────────────────────────────────────────────────────────────


def _agy_root() -> Path:
    return Path.home() / ".gemini/config/plugins/afriend"


def _agy_install(hosts, version="0.13.0") -> Path:
    """An install at `version`, in the layout agy's own conversion leaves."""
    plugins = fake_hosts.checkout(hosts.root / f"repo-{version}", version)
    fake_hosts.agy_convert(plugins / "afriend", _agy_root())
    return _agy_root()


def _agy(migrate=False):
    return _by_host(skillsync.update(_env(), dry_run=False, migrate=migrate))["agy"]


@pytest.mark.parametrize("source_manifests", [True, False])
def test_antigravity_is_checked_without_starting_it_and_refreshed_by_its_own_cli(
    hosts, source_manifests
):
    root = _agy_install(hosts)
    if not source_manifests:
        for name in (".claude-plugin", ".codex-plugin", ".kimi-plugin"):
            shutil.rmtree(root / name)
    _, statuses = skillsync.survey(_env())
    assert not any(entry[0] == "agy" for entry in hosts.read().get("log", []))
    assert [(f["host"], f["version"]) for f in skillsync.behind(statuses)] == [("agy", "0.13.0")]
    agy = _agy()
    assert (agy["outcome"], agy["before"], agy["after"]) == ("updated", ["0.13.0"], [__version__])
    assert hosts.mutations() == [["agy", "plugin", "install", str(_payload().plugin_dir)]]


@pytest.mark.parametrize("migrate", [True, False])
def test_an_antigravity_folder_that_is_a_checkout_is_never_replaced(hosts, migrate):
    root = _agy_install(hosts)
    (root / ".git").mkdir()
    (root / "unpushed").write_text("work")
    agy = _agy(migrate)
    assert agy["outcome"] == "skipped" and "checkout" in agy["message"]
    assert (root / "unpushed").read_text() == "work" and hosts.mutations() == []


def test_an_antigravity_folder_that_is_not_afriends_is_left_alone(hosts):
    _agy_root().mkdir(parents=True)
    (_agy_root() / "plugin.json").write_text('{"name": "something-else", "version": "1.0.0"}')
    agy = _agy()
    assert agy["outcome"] == "not installed" and "not afriend's" in agy["message"]
    assert hosts.mutations() == []


def test_a_linked_antigravity_plugin_is_the_users_to_change(hosts):
    plugins = fake_hosts.checkout(hosts.root / "repo", "0.13.0")
    _agy_root().parent.mkdir(parents=True)
    _agy_root().symlink_to(plugins / "afriend")
    _, statuses = skillsync.survey(_env())
    line = skillsync.behind_line(skillsync.behind(statuses))
    assert "agy 0.13.0" in line and "--migrate" not in line, "--migrate cannot move this one"
    assert "move Antigravity's" in line
    agy = _agy(migrate=True)
    assert agy["outcome"] == "skipped" and "links to" in agy["message"]
    assert hosts.mutations() == []


def test_an_antigravity_plugin_without_its_cli_is_reported(hosts):
    _agy_install(hosts)
    (hosts.root / "bin/agy").unlink()
    agy = _agy()
    assert agy["outcome"] == "skipped" and "agy plugin install" in agy["message"]


def _cut_off_agy_update(hosts) -> Path:
    """An update killed after agy removed the old copy."""
    root = _agy_install(hosts)
    pending = _pending("agy")
    pending.parent.mkdir(parents=True, exist_ok=True)
    pending.write_text(json.dumps({"host": "agy", "installs": [{"ident": str(root)}]}))
    shutil.rmtree(root)
    return pending


@pytest.mark.parametrize("other_has_afriend", [True, False])
def test_a_cut_off_update_belongs_to_the_home_it_began_in(hosts, monkeypatch, other_has_afriend):
    pending = _cut_off_agy_update(hosts)
    home, other = os.environ["HOME"], hosts.root / "other-home"
    other.mkdir()
    monkeypatch.setenv("HOME", str(other))
    if other_has_afriend:
        _agy_install(hosts, "0.12.0")
    assert _agy()["outcome"] == ("updated" if other_has_afriend else "not installed")
    assert _agy_root().exists() is other_has_afriend and pending.exists()
    monkeypatch.setenv("HOME", home)
    assert _agy()["outcome"] == "updated" and _agy_root().is_dir()
    assert not pending.exists()


@pytest.mark.posix_only(reason="symlinked home")
def test_a_home_link_pointed_elsewhere_is_another_home(hosts, monkeypatch):
    first, second, link = (hosts.root / n for n in ("first", "second", "link"))
    first.mkdir()
    second.mkdir()
    link.symlink_to(first)
    monkeypatch.setenv("HOME", str(link))
    _cut_off_agy_update(hosts)
    link.unlink()
    link.symlink_to(second)
    assert _agy()["outcome"] == "not installed" and not _agy_root().exists()


@pytest.mark.parametrize(
    "host, variable", [("claude", "CLAUDE_CONFIG_DIR"), ("codex", "CODEX_HOME")]
)
def test_each_config_home_has_its_own_record(hosts, monkeypatch, host, variable):
    default = _pending(host)
    monkeypatch.setenv(variable, str(hosts.root / "elsewhere"))
    assert _pending(host) != default


@pytest.mark.parametrize("manifest", [None, "{broken", '{"name": 7}', '{"name": "other"}'])
def test_a_repair_never_replaces_a_folder_it_cannot_identify(hosts, manifest):
    _cut_off_agy_update(hosts)
    _agy_root().mkdir()
    (_agy_root() / "mine").write_text("keep")
    if manifest is not None:
        (_agy_root() / "plugin.json").write_text(manifest)
    agy = _agy()
    assert agy["outcome"] == "skipped" and "move it away" in agy["message"]
    assert (_agy_root() / "mine").read_text() == "keep" and hosts.mutations() == []


def test_a_checkout_of_another_plugin_is_not_an_afriend_install(hosts):
    from afriend.chat import setup

    (_agy_root() / ".git").mkdir(parents=True)
    (_agy_root() / "plugin.json").write_text('{"name": "other", "version": "1.0.0"}')
    assert setup._plugins(["agy"]) == {}


def test_a_version_that_is_not_text_reads_as_unknown(hosts):
    _agy_root().mkdir(parents=True)
    (_agy_root() / "plugin.json").write_text('{"name": "afriend", "version": 1}')
    _, statuses = skillsync.survey(_env())
    assert [(f["host"], f["version"]) for f in skillsync.behind(statuses)] == [("agy", None)]


def test_chat_setup_does_not_count_a_disabled_antigravity_plugin(hosts):
    from afriend.chat import setup

    _agy_install(hosts, __version__)
    assert setup._plugins(["agy"]) == {"agy": "plugin"}
    config = Path.home() / ".gemini/config/config.json"
    config.write_text('{"plugins": {"afriend": {"enabled": false}}}')
    assert setup._plugins(["agy"]) == {}


@pytest.mark.posix_only(reason="symlinked plugins folder")
def test_an_antigravity_plugins_folder_linked_to_a_checkout_is_never_replaced(hosts):
    """agy refuses only a link at the plugin itself, not at a parent of it."""
    plugins = fake_hosts.checkout(hosts.root / "repo", "0.13.0")
    (plugins / "afriend" / "unpushed").write_text("work")
    _agy_root().parent.parent.mkdir(parents=True)
    _agy_root().parent.symlink_to(plugins)
    agy = _agy(migrate=True)
    assert agy["outcome"] == "skipped" and "links to" in agy["message"]
    assert (_agy_root() / "unpushed").read_text() == "work" and hosts.mutations() == []


@pytest.mark.posix_only(reason="symlinked .gemini")
def test_a_linked_gemini_home_is_still_updated(hosts):
    real = hosts.root / "gemini-elsewhere"
    real.mkdir()
    (Path.home() / ".gemini").symlink_to(real)
    _agy_install(hosts)
    assert _agy()["outcome"] == "updated"


def test_a_broken_manifest_is_not_outvoted_by_an_older_one(hosts):
    root = _agy_install(hosts)
    (root / "plugin.json").write_text("{broken")
    assert _agy()["outcome"] == "not installed" and hosts.mutations() == []


def test_a_half_copied_antigravity_plugin_is_reported_and_replaced(hosts):
    from afriend.chat import setup

    root = _agy_install(hosts, __version__)
    shutil.rmtree(root / "skills" / "chat")
    _, statuses = skillsync.survey(_env())
    assert [(f["host"], f["version"]) for f in skillsync.behind(statuses)] == [("agy", None)]
    assert setup._plugins(["agy"]) == {}, "it supplies no chat skill"
    assert _agy()["outcome"] == "updated" and (root / "skills/chat/SKILL.md").is_file()


@pytest.mark.posix_only(reason="symlinked plugin folder")
def test_a_link_into_afriends_own_data_gets_advice_that_works(hosts):
    version = _payload().root / "versions" / "0.13.0-old"
    fake_hosts.agy_convert(
        fake_hosts.checkout(hosts.root / "repo", "0.13.0") / "afriend", version / "afriend"
    )
    _agy_root().parent.mkdir(parents=True)
    _agy_root().symlink_to(version / "afriend")
    _, statuses = skillsync.survey(_env())
    assert "move Antigravity's" in skillsync.behind_line(skillsync.behind(statuses))


def test_a_folder_that_changed_after_the_first_look_is_looked_at_again(hosts, monkeypatch):
    """Other hosts' steps can take minutes; the user may act meanwhile."""
    root = _agy_install(hosts)
    hosts_before = [h for h in skillsync.HOSTS if h.name != "agy"]
    real = skillsync._outcome

    def outcome(host, *args, **kwargs):
        if host is hosts_before[0]:
            (root / ".git").mkdir()
        return real(host, *args, **kwargs)

    monkeypatch.setattr(skillsync, "_outcome", outcome)
    agy = _agy()
    assert agy["outcome"] == "skipped" and "checkout" in agy["message"]
    assert (root / ".git").is_dir()


def test_a_record_ends_once_afriend_is_seen_installed_even_if_skipped(hosts):
    pending = _cut_off_agy_update(hosts)
    _agy_install(hosts, "0.12.0")
    (_agy_root() / ".git").mkdir()
    assert _agy()["outcome"] == "skipped" and not pending.exists()
    shutil.rmtree(_agy_root())
    assert _agy()["outcome"] == "not installed", "removed by the user since"


@pytest.mark.posix_only(reason="symlink loop")
def test_a_looping_link_in_one_host_does_not_stop_the_others(hosts, monkeypatch):
    _agy_install(hosts)
    loop = hosts.root / "loop"
    loop.symlink_to(loop)
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(loop))
    original = Path.resolve

    def resolve(self, strict=False):  # what Python 3.11 and 3.12 do
        if str(self).startswith(str(loop)):
            raise RuntimeError("Symlink loop")
        return original(self, strict)

    monkeypatch.setattr(Path, "resolve", resolve)
    assert _agy()["outcome"] == "updated"


@pytest.mark.posix_only(reason="symlinked agent directory")
def test_skill_folders_are_not_put_back_through_a_link_pointed_elsewhere(hosts, monkeypatch):
    first, second, link = (hosts.root / n for n in ("first", "second", "agent"))
    (first / "skills").mkdir(parents=True)
    (second / "skills").mkdir(parents=True)
    link.symlink_to(first)
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(first))
    pending = _pending("pi")
    pending.parent.mkdir(parents=True, exist_ok=True)
    record = {"host": "pi", "installs": [{"ident": str(link / "skills/chat"), "kind": "copy"}]}
    pending.write_text(json.dumps(record))
    link.unlink()
    link.symlink_to(second)
    skillsync.update(_env(), dry_run=False, migrate=False)
    assert list((second / "skills").iterdir()) == []
