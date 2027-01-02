"""The entries setup adds to each host's own hook file, and only those."""

import json
from pathlib import Path
import subprocess
import tomllib

import pytest

from afriend.chat import hook, turnhook

EXECUTABLE = Path("/opt/afriend bin/afriend")
MOVED = Path("/elsewhere/afriend")
MINE = {"hooks": [{"type": "command", "command": "my-own-hook"}]}
GROUPS = {"model": "opus", "hooks": {"UserPromptSubmit": [MINE], "Stop": [MINE], "Other": [MINE]}}
TOML = """# my settings
default_model = "k"  # keep

[[hooks]]
event = "Stop"
command = "my-own-hook"

[providers.x]
note = "has # and [brackets]"
"""
EXISTING = {
    "claude": json.dumps(GROUPS),
    "codex": json.dumps(GROUPS),
    "agy": json.dumps({"my-hook": {"Stop": [{"command": "my-own-hook"}]}}),
    "kimi": TOML,
}


def _load(host, target):
    text = target.read_text(encoding="utf-8")
    return tomllib.loads(text) if host == "kimi" else json.loads(text)


def _commands(host, target):
    """Every (event, command) the host would run, in its own format."""
    data = _load(host, target)
    if host == "kimi":
        return [(h["event"], h["command"]) for h in data.get("hooks", [])]
    if host == "agy":
        return [(e, h["command"]) for named in data.values() for e, hs in named.items() for h in hs]
    return [
        (event, h["command"])
        for event, groups in data.get("hooks", {}).items()
        for group in groups
        for h in group["hooks"]
    ]


@pytest.fixture(params=turnhook.HOSTS)
def host(request):
    return request.param


@pytest.fixture
def run(host, tmp_path):
    target = turnhook.path(host, tmp_path.resolve())

    def apply(install=False, uninstall=False, executable=EXECUTABLE):
        return turnhook.apply(host, target, executable, install, uninstall=uninstall)

    apply.target = target
    return apply


def test_install_keeps_the_users_own_settings_and_uninstall_restores_them(host, run):
    run.target.write_text(EXISTING[host])
    before, theirs = _load(host, run.target), _commands(host, run.target)
    assert run() == "missing" and run.target.read_text() == EXISTING[host]
    assert run(install=True) == "installed"
    ours = [c for c in _commands(host, run.target) if c not in theirs]
    assert sorted(event for event, _ in ours) == sorted(hook.EVENTS[host])
    assert all(command.endswith(f" chat notice --hook {host}") for _, command in ours)
    assert run() == run(install=True) == "ready"
    assert run(executable=MOVED) == "outdated"
    assert run(install=True, executable=MOVED) == "updated"
    assert len(_commands(host, run.target)) == len(theirs) + len(ours)
    assert run(uninstall=True) == "removed"
    assert _load(host, run.target) == before
    assert run(uninstall=True) == "absent"
    if host == "kimi":
        assert run.target.read_text() == EXISTING[host]


def test_install_creates_a_missing_file(host, run):
    assert run(install=True) == "installed" and run() == "ready"
    assert run(uninstall=True) == "removed"
    assert _load(host, run.target) == {}


def test_an_entry_from_one_event_is_brought_up_to_date(tmp_path):
    target = turnhook.path("claude", tmp_path.resolve())
    old = {"type": "command", "command": turnhook.command("claude", EXECUTABLE), "timeout": 5}
    target.write_text(json.dumps({"hooks": {"UserPromptSubmit": [{"hooks": [old]}]}}))
    assert turnhook.apply("claude", target, EXECUTABLE, False, uninstall=False) == "outdated"
    assert turnhook.apply("claude", target, EXECUTABLE, True, uninstall=False) == "updated"
    assert sorted(e for e, _ in _commands("claude", target)) == sorted(hook.EVENTS["claude"])


@pytest.mark.parametrize(
    "host,text",
    [
        *(
            ("claude", text)
            for text in ("{broken", "[]", '{"hooks": []}', '{"hooks":{"UserPromptSubmit":{}}}')
        ),
        ("agy", "[]"),
        ("agy", '{"afriend-chat": []}'),
        ("kimi", "broken = "),
        ("kimi", 'hooks = [{ event = "Stop", command = "mine" }]\n'),
        ("kimi", 'hooks = "odd"\n'),
    ],
)
def test_a_file_it_cannot_understand_is_left_alone(tmp_path, host, text):
    target = turnhook.path(host, tmp_path.resolve())
    target.write_text(text)
    assert turnhook.apply(host, target, EXECUTABLE, True, uninstall=False) == "conflict"
    assert target.read_text() == text


def test_kimi_text_around_our_entries_survives(tmp_path):
    target = turnhook.path("kimi", tmp_path.resolve())
    target.write_text(TOML)
    turnhook.apply("kimi", target, EXECUTABLE, True, uninstall=False)
    with target.open("a") as out:
        out.write('# a note of mine\n\n[models.y]\ntext = """\n[[hooks]]\nevent\n"""\n')
    assert turnhook.apply("kimi", target, MOVED, True, uninstall=False) == "updated"
    assert turnhook.apply("kimi", target, MOVED, False, uninstall=True) == "removed"
    text = target.read_text()
    assert "# a note of mine" in text and "# my settings" in text
    assert tomllib.loads(text)["models"]["y"]["text"] == "[[hooks]]\nevent\n"


@pytest.mark.parametrize(
    "said,between",
    [("2.11.0", False), ("2.12.0", True), ("kimi 3.0.1", True), ("", False), (None, False)],
)
def test_kimi_only_gets_an_event_its_version_knows(monkeypatch, said, between):
    def run(argv, **_):
        if said is None:
            raise OSError("gone")
        return subprocess.CompletedProcess(argv, 0, said, "")

    monkeypatch.setattr(turnhook.subprocess, "run", run)
    assert ("PostToolBatch" in turnhook.events("kimi", "/bin/kimi")) is between
    assert {"UserPromptSubmit", "Stop"} <= set(turnhook.events("kimi", "/bin/kimi"))
