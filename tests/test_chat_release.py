"""Release checks for local receivers, including chat-only installations."""

from concurrent.futures import ThreadPoolExecutor
import json
import subprocess
import sys
import time

from chat_support import address, local
import pytest

from afriend.chat import diagnostics, setup
from afriend.chat.common import NOTICE_HOSTS, ChatError
from afriend.chat.delivery import Listener
from afriend.cli import main


def test_parallel_duplicate_names_have_independent_threads_and_retries(tmp_path):
    call = local(tmp_path)
    owner = call("join", room="review", name="owner")["session"]

    def join(_):
        return call("join", room="review", name="worker", harness="pi")["session"]

    with ThreadPoolExecutor(max_workers=8) as pool:
        workers = list(pool.map(join, range(12)))
        assert len(set(workers)) == 12
        with pytest.raises(ChatError, match="More than one"):
            call("send", owner, to=["worker"], body="draft")

        def exchange(worker):
            mid = call("send", owner, to=[address(tmp_path, worker)], body="question", key=worker)[
                "message"
            ]
            answer = call("reply", worker, message=mid, body=worker, key="one")["message"]
            call("ack", worker, message=mid)
            return mid, answer

        pairs = list(pool.map(exchange, workers))
        assert list(pool.map(exchange, workers)) == pairs
    assert len({m for m, _ in pairs}) == 12
    items = call("inbox", owner)["items"]
    assert {(item["sender"], item["parent"], item["message"]) for item in items} == {
        (address(tmp_path, w), *pair) for w, pair in zip(workers, pairs, strict=True)
    }
    assert all(not call("inbox", w)["items"] for w in workers)


def test_listener_restart_filters_pending_replies_and_keeps_cancellation(tmp_path):
    call = local(tmp_path)
    state = tmp_path / "state"
    source, target, other = [
        call("join", room="test", name=name)["session"] for name in ("source", "target", "other")
    ]
    original = Listener(state, target, "stdout", address(tmp_path, source))
    original.start(1000)
    call("send", other, to=[address(tmp_path, target)], body="unrelated")
    mid = call("send", source, to=[address(tmp_path, target)], body="first")["message"]
    assert original.next_notice(1000)["message"] == mid
    restarted = Listener(state, target, "stdout", address(tmp_path, source))
    restarted.start(1020)
    # The stalled listener already took this notice: its replacement must not
    # send it a second time, even though nothing recorded a delivery.
    assert restarted.next_notice(1020) is None
    original.close()
    assert restarted.next_notice(1020) is None
    call("unlisten", target, now=1021)
    call("send", source, to=[address(tmp_path, target)], body="later", now=1022)
    assert restarted.next_notice(1022) is None and restarted.stopped
    assert len(call("inbox", target, now=1022)["items"]) == 3


def test_receiver_counts_exclude_stale_leases_and_show_last_check(tmp_path, monkeypatch):
    state = tmp_path / "state"
    call = local(tmp_path)
    monkeypatch.setattr(
        diagnostics, "setup", lambda *_: dict(receivers=[dict(host="pi", status="ready")])
    )

    def report():
        return diagnostics.inspect(state, ["pi"])[0]

    assert report()["connected"] == 0 and report()["last_check"] is None
    assert not state.exists()
    diagnostics.record(state, "pi", True)
    now = int(time.time())
    workers = []
    for i in range(3):
        sid = call("join", room="room", name="agent", harness="pi", now=now)["session"]
        listener = Listener(state, sid, "pi")
        listener.start(now - 30 if i == 0 else now)
        workers.append(listener)
    data = report()
    assert data["configured"] and data["connected"] == 2 and data["last_check"]["passed"]
    assert sid not in json.dumps(data)
    for worker in workers:
        worker.close()
    diagnostics.record(state, "pi", False)
    assert report()["connected"] == 0 and not report()["last_check"]["passed"]
    monkeypatch.setattr(diagnostics, "__version__", "next")
    assert report()["last_check"] is None


@pytest.mark.posix_only(reason="Pi and OpenCode install POSIX extensions")
def test_full_receiver_lifecycle_with_isolated_homes(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    for k in (
        "PI_CODING_AGENT_DIR",
        "OMP_PROFILE",
        "PI_PROFILE",
        "PI_CONFIG_DIR",
        "XDG_CONFIG_HOME",
        "CLAUDE_CONFIG_DIR",
        "KIMI_CODE_HOME",
        "CODEX_HOME",
    ):
        monkeypatch.delenv(k, raising=False)
    exe = tmp_path / "afriend"
    exe.touch()
    monkeypatch.setattr(sys, "argv", [str(exe)])
    monkeypatch.setattr(setup, "safe_which", lambda host: "/bin/" + host)
    monkeypatch.setattr(setup, "_plugins", lambda hosts: {})
    monkeypatch.setattr(setup, "_codex", lambda *a, **k: "ready")

    def run(*options, ok=True):
        assert main(["chat", "setup", *options, "--json"]) == int(not ok)
        out = json.loads(capsys.readouterr().out)
        assert out["ok"] == ok
        return out["data"]["receivers"]

    assert {row["host"] for row in run()} == set(NOTICE_HOSTS)
    assert not list(home.iterdir())
    run("--install")
    assert len(list(home.rglob("SKILL.md"))) == 7
    assert all(row["status"] == "ready" for row in run())
    target = home / ".pi/agent/extensions/afriend.ts"
    target.write_text("custom")
    run("--repair", "--host", "pi", ok=False)
    run("--uninstall", ok=False)
    assert not list(home.rglob("SKILL.md"))
    assert target.read_text() == "custom"
    target.unlink()
    run("--repair", "--host", "pi")
    assert target.exists() and len(list(home.rglob("SKILL.md"))) == 1


def test_moved_codex_repair_respects_custom_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path))
    old, new = (tmp_path / "old/afriend", tmp_path / "new/afriend")
    config = tmp_path / "config.toml"
    server = {"command": str(old), "args": ["chat", "mcp"]}
    commands = []

    def run(argv, **kwargs):
        commands.append(argv[2])
        if argv[2] == "add":
            server["command"] = argv[-3]
        return subprocess.CompletedProcess(
            argv, 0, stdout=json.dumps(dict(enabled=True, transport=server))
        )

    monkeypatch.setattr(setup.subprocess, "run", run)
    base = f'[mcp_servers.afriend-chat]\ncommand = {json.dumps(str(old))}\nargs = ["chat","mcp"]\n'
    config.write_text(base + "startup_timeout_sec = 10\n")
    assert setup._codex("codex", new, True, repair=True) == "conflict"
    assert setup._codex("codex", new, False, uninstall=True) == "conflict"
    config.write_text(base)
    assert setup._codex("codex", new, True) == "moved"
    assert set(commands) == {"get"}
    assert setup._codex("codex", new, True, repair=True) == "installed"
    assert server["command"] == str(new)


def test_mcp_restart_resumes_open_inbox_and_closed_members_can_rejoin(tmp_path):
    from uuid import uuid4

    from afriend.chat.codex_mcp import Receiver

    state = tmp_path / "state"
    receiver = Receiver(state)
    thread = str(uuid4())

    def request(action, **kw):
        return receiver.call(
            dict(
                name="afriend_chat",
                _meta=dict(threadId=thread),
                arguments=dict(action=action, **kw),
            )
        )

    mid = request("join", room="one", name="runner")["session"]
    call = local(tmp_path)
    now = int(time.time())
    source = call("join", room="one", now=now)["session"]
    mail = call("send", source, to=[address(tmp_path, mid)], body="preserved", now=now)
    offer = call("offer", source, to=[address(tmp_path, mid)], body="review it", now=now)
    receiver.close()
    receiver = Receiver(state)
    assert request("checkin")["session"] == mid
    assert request("join", room="one", name="runner")["session"] == mid
    assert request("inbox")["items"][0]["message"] == mail["message"]
    assert request("accept", request=offer["request"])["state"] == "active"
    with pytest.raises(ChatError, match="leave"):
        request("join", room="two")
    call("leave", mid, now=now)
    assert request("join", room="two")["session"] != mid
    receiver.close()


@pytest.mark.parametrize("host", ["pi", "opencode"])
def test_extension_binding_survives_stop_and_rejects_another_conversation(tmp_path, host):
    call = local(tmp_path)
    first, second = [call("join", room="one", harness=host)["session"] for _ in range(2)]

    def listen(sid, conversation):
        worker = Listener(tmp_path / "state", sid, host, conversation=conversation)
        worker.start(1000)
        worker.close()

    listen(first, "thread-one")
    listen(first, "thread-one")
    with pytest.raises(ChatError, match="conversation"):
        listen(first, "thread-two")
    with pytest.raises(ChatError, match="conversation"):
        listen(second, "thread-one")
    call("leave", first)
    listen(second, "thread-one")


def test_slow_send_renews_lease_and_sends_the_notice_once(tmp_path, monkeypatch):
    from afriend.chat import delivery

    call = local(tmp_path)
    now = int(time.time())
    source, target = [call("join", room="one", now=now)["session"] for _ in range(2)]
    item = call("send", source, to=[address(tmp_path, target)], body="test", now=now)
    worker = Listener(tmp_path / "state", target, "stdout")
    worker.start(now - 8)
    assert worker.next_notice(now)["message"] == item["message"]
    assert call("checkin", target, now=now + 16)["connected"]
    worker.release(item["message"])
    sent = []
    monkeypatch.setattr(delivery, "_send", lambda *a: sent.append(a[0]["message"]))
    delivery._pump(worker, None, time.monotonic() + 15, 1, 100, False, "")
    assert sent == [item["message"]]
    # Nothing is written after the send, so no bookkeeping failure can
    # make the next listener repeat it.
    later = Listener(tmp_path / "state", target, "stdout")
    later.start(int(time.time()))
    assert later.next_notice(int(time.time())) is None


def test_queue_timeout_keeps_unread_mail_and_never_repeats_the_notice(tmp_path, monkeypatch):
    from afriend.chat import delivery

    call = local(tmp_path)
    now = int(time.time())
    source, target = [call("join", room="one", now=now)["session"] for _ in range(2)]
    item = call("send", source, to=[address(tmp_path, target)], body="test", now=now)
    worker = Listener(tmp_path / "state", target, "stdout")
    worker.start(now)

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired("queue", 8)

    monkeypatch.setattr(delivery.subprocess, "run", timeout)
    with pytest.raises(ChatError, match="may still arrive") as failure:
        delivery._pump(worker, ("queue",), time.monotonic() + 15, 1, 100, False, "")
    assert not failure.value.retryable
    assert call("checkin", target, now=now)["delivery_reason"] == "delivery_unconfirmed"
    assert call("inbox", target, now=now)["items"][0]["message"] == item["message"]
    worker.start(now)
    assert call("checkin", target, now=now)["delivery_reason"] is None
    # The host may have taken it, so a second notice could be a second paid turn.
    assert worker.next_notice(now) is None
    worker.close()


def test_mcp_ping_can_overtake_a_wait(tmp_path, monkeypatch):
    import threading

    from afriend.chat import codex_mcp

    ping = threading.Event()
    entered = threading.Event()
    returned = threading.Event()

    def respond(receiver, request):
        if request["id"] == 1:
            entered.set()
            assert ping.wait(3)
            returned.set()
        else:
            assert entered.wait(3)
            ping.set()
        return dict(id=request["id"])

    def lines():
        yield b'{"id":1,"method":"tools/call","params":{"arguments":{"action":"wait"}}}\n'
        yield b'{"id":2,"method":"ping"}\n'
        assert returned.wait(3)

    from types import SimpleNamespace

    monkeypatch.setattr(codex_mcp, "response", respond)
    monkeypatch.setattr(codex_mcp, "sys", SimpleNamespace(stdin=SimpleNamespace(buffer=lines())))
    codex_mcp.serve(tmp_path / "state")
    assert ping.is_set() and returned.is_set()


def test_a_failed_send_releases_the_notice_for_the_next_listen(tmp_path, monkeypatch):
    from afriend.chat import delivery
    from afriend.chat.common import ChatError

    call = local(tmp_path)
    state = tmp_path / "state"
    now = int(time.time())
    source, target = [
        call("join", room="test", name=n, now=now)["session"] for n in ("source", "target")
    ]
    mid = call("send", source, to=[address(tmp_path, target)], body="first", now=now)["message"]

    def refuse(*_args):
        raise ChatError("delivery_failed", "Host queue failed. Mail remains unread.")

    monkeypatch.setattr(delivery, "_send", refuse)
    failing = Listener(state, target, "stdout")
    failing.start(int(time.time()))
    with pytest.raises(ChatError):
        delivery._pump(failing, None, time.monotonic() + 5, 1, 100, False, "")

    retry = Listener(state, target, "stdout")
    retry.start(int(time.time()))
    assert retry.next_notice(int(time.time()))["message"] == mid


@pytest.fixture
def no_hosts(tmp_path, monkeypatch, capsys):
    """Run chat setup in an empty home with no host CLI on PATH."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(setup.Path, "home", lambda: home)
    for name in (
        "PI_CODING_AGENT_DIR",
        "OMP_PROFILE",
        "PI_PROFILE",
        "PI_CONFIG_DIR",
        "XDG_CONFIG_HOME",
        "CLAUDE_CONFIG_DIR",
        "KIMI_CODE_HOME",
        "CODEX_HOME",
    ):
        monkeypatch.delenv(name, raising=False)
    exe = tmp_path / "afriend"
    exe.touch()
    monkeypatch.setattr(sys, "argv", [str(exe)])
    monkeypatch.setattr(setup, "safe_which", lambda host: None)

    def run(*options):
        code = main(["chat", "setup", *options, "--json"])
        rows = json.loads(capsys.readouterr().out)["data"]["receivers"]
        return code, {(row["host"], row["target"].split(" ")[0]): row["status"] for row in rows}

    return home, run


@pytest.mark.parametrize(
    ("config", "status"),
    [
        (None, "absent"),
        ('model = "x"\n', "absent"),
        ('[mcp_servers.other]\ncommand = "x"\n', "absent"),
        ('[mcp_servers.afriend-chat]\ncommand = "x"\n', "left behind"),
        ("mcp_servers = 1\n", "unavailable"),
        ("not toml [", "unavailable"),
    ],
)
def test_uninstall_without_codex_fails_only_if_a_registration_may_remain(no_hosts, config, status):
    home, run = no_hosts
    if config is not None:
        (home / ".codex").mkdir()
        (home / ".codex/config.toml").write_text(config)
    code, rows = run("--uninstall")
    assert rows["codex", "MCP"] == status
    assert code == int(status != "absent")


def test_uninstall_removes_only_the_empty_directories_setup_made(no_hosts):
    home, run = no_hosts
    skill = home / ".claude/skills/chat/SKILL.md"
    kept = home / ".kimi-code/skills/chat/SKILL.md"
    extension = home / ".config/opencode/plugins/afriend/index.ts"
    shared = home / ".pi/agent/extensions/afriend.ts"
    for path in (skill, kept, extension, shared):
        assert setup._file(path, b"content", True) == "installed"
    (kept.parent / "notes.txt").write_text("mine")
    # Left by an uninstall that did not clear its directory.
    earlier = home / ".omp/agent/skills/chat"
    earlier.mkdir(parents=True)

    code, _ = run("--uninstall")

    assert code == 0
    assert not any(path.exists() for path in (skill, kept, extension, shared))
    assert not any(path.exists() for path in (skill.parent, extension.parent, earlier))
    assert skill.parent.parent.is_dir() and extension.parent.parent.is_dir()
    assert shared.parent.is_dir()
    assert (kept.parent / "notes.txt").read_text() == "mine"


@pytest.mark.posix_only(reason="unprivileged symlinks are not portable on Windows")
def test_setup_works_through_a_linked_config_directory(no_hosts, tmp_path, monkeypatch):
    home, run = no_hosts
    monkeypatch.setattr(setup, "safe_which", lambda host: "/bin/" + host)
    monkeypatch.setattr(setup, "_plugins", lambda hosts: {})
    dotfiles = tmp_path / "dotfiles"
    for link, target in ((".gemini", "gemini"), (".config/opencode", "opencode"), (".pi", "pi")):
        (dotfiles / target).mkdir(parents=True)
        (home / link).parent.mkdir(exist_ok=True)
        (home / link).symlink_to(dotfiles / target, target_is_directory=True)
    hosts = ("--host", "agy", "--host", "opencode", "--host", "pi")

    code, rows = run("--install", *hosts)

    assert code == 0 and set(rows.values()) == {"installed"}
    assert (dotfiles / "gemini/config/skills/chat/SKILL.md").is_file()
    assert (dotfiles / "opencode/plugins/afriend/index.ts").is_file()
    assert (dotfiles / "pi/agent/extensions/afriend.ts").is_file()
    code, rows = run("--uninstall", *hosts)
    assert code == 0 and set(rows.values()) == {"removed"}
    (left,) = [path for path in dotfiles.rglob("*") if path.is_file()]
    # The hook file may be the user's own, so it is emptied and never deleted.
    assert left.name == "hooks.json" and json.loads(left.read_text()) == {}


@pytest.mark.posix_only(reason="unprivileged symlinks are not portable on Windows")
def test_setup_never_writes_through_a_link_below_the_config_directory(
    no_hosts, tmp_path, monkeypatch
):
    home, run = no_hosts
    monkeypatch.setattr(setup, "safe_which", lambda host: "/bin/" + host)
    monkeypatch.setattr(setup, "_plugins", lambda hosts: {})
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "mine.ts").write_text("mine")
    agent = home / ".pi/agent"
    (agent / "extensions").mkdir(parents=True)
    (agent / "skills").symlink_to(elsewhere, target_is_directory=True)
    (agent / "extensions/afriend.ts").symlink_to(elsewhere / "mine.ts")
    # A link that never ends is reported for its host, not raised.
    (home / ".gemini").symlink_to(home / ".gemini")

    for option in ("--install", "--uninstall"):
        code, rows = run(option, "--host", "pi", "--host", "agy")
        assert code == 1 and set(rows.values()) == {"unavailable"}
    assert [path.name for path in elsewhere.iterdir()] == ["mine.ts"]
    assert (elsewhere / "mine.ts").read_text() == "mine"


@pytest.mark.posix_only(reason="unprivileged symlinks are not portable on Windows")
@pytest.mark.parametrize(
    ("config", "status"),
    [('model = "x"\n', "absent"), ('[mcp_servers.afriend-chat]\ncommand = "x"\n', "left behind")],
)
def test_a_linked_codex_configuration_is_read(no_hosts, tmp_path, config, status):
    home, run = no_hosts
    (tmp_path / "codex.toml").write_text(config)
    (home / ".codex").mkdir()
    (home / ".codex/config.toml").symlink_to(tmp_path / "codex.toml")
    code, rows = run("--uninstall", "--host", "codex")
    assert rows["codex", "MCP"] == status
    assert code == int(status == "left behind")


def test_setup_puts_the_omp_skill_where_omp_looks(no_hosts, tmp_path, monkeypatch):
    home, run = no_hosts
    monkeypatch.setattr(setup, "safe_which", lambda host: "/bin/" + host)
    agent = tmp_path / "custom"
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(agent))
    code, rows = run("--install", "--host", "omp")
    assert code == 0 and set(rows.values()) == {"installed"}
    assert (agent / "skills/chat/SKILL.md").is_file()
    assert not (home / ".omp").exists()
    monkeypatch.setenv("OMP_PROFILE", "work")
    code, _ = run("--install", "--host", "omp")
    assert code == 0
    assert (home / ".omp/profiles/work/agent/skills/chat/SKILL.md").is_file()


def test_a_codex_registration_left_behind_says_how_to_remove_it(no_hosts, monkeypatch, capsys):
    home, _run = no_hosts
    monkeypatch.setenv("COLUMNS", "400")
    config = home / ".codex/config.toml"
    config.parent.mkdir()
    config.write_text('[mcp_servers.afriend-chat]\ncommand = "x"\n')

    assert main(["chat", "setup", "--uninstall", "--host", "codex"]) == 1

    shown = " ".join(capsys.readouterr().out.split())
    assert "codex mcp remove afriend-chat" in shown
    assert "[mcp_servers.afriend-chat]" in shown and str(config) in shown


@pytest.mark.parametrize(
    ("host", "variable", "skill"),
    [
        ("pi", "PI_CODING_AGENT_DIR", "rel/skills/chat/SKILL.md"),
        ("opencode", "XDG_CONFIG_HOME", "rel/opencode/skills/chat/SKILL.md"),
        ("codex", "CODEX_HOME", "rel/skills/chat/SKILL.md"),
        ("claude", "CLAUDE_CONFIG_DIR", "rel/skills/chat/SKILL.md"),
        ("kimi", "KIMI_CODE_HOME", "rel/skills/chat/SKILL.md"),
    ],
)
def test_setup_reads_a_relative_directory_from_the_launch_directory(
    no_hosts, tmp_path, monkeypatch, host, variable, skill
):
    """As the host does. The default directory is one it would not look in."""
    home, run = no_hosts
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    monkeypatch.setenv(variable, "rel")
    monkeypatch.setattr(setup, "safe_which", lambda name: "/bin/" + name)
    monkeypatch.setattr(setup, "_plugins", lambda hosts: {})
    monkeypatch.setattr(setup, "_codex", lambda *a, **k: "ready")

    run("--install", "--host", host)

    assert (work / skill).is_file()
    assert not any(home.iterdir())


@pytest.mark.parametrize("value", [None, "rel"])
def test_the_codex_cli_gets_the_directory_setup_uses(no_hosts, tmp_path, monkeypatch, value):
    """Setup runs codex from the home directory, where a relative one differs."""
    _home, _run = no_hosts
    monkeypatch.chdir(tmp_path)
    if value:
        monkeypatch.setenv("CODEX_HOME", value)
    seen = []

    def codex(argv, **options):
        seen.append(options["env"].get("CODEX_HOME"))
        return subprocess.CompletedProcess(argv, 1, "", "No MCP server named 'afriend-chat' found")

    monkeypatch.setattr(setup.subprocess, "run", codex)

    assert setup._codex("codex", tmp_path / "afriend", False) == "missing"
    assert seen == [str(tmp_path / value) if value else None]
