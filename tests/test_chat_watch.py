"""The observer never opens an inbox on behalf of a session or joins a room."""

import json
import subprocess
import sys
import time

from chat_support import local
import pytest

from afriend.cli import main


@pytest.fixture
def room(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    call = local(tmp_path)
    now = int(time.time()) - 30

    def send(op, session=None, **fields):
        return call(op, session, now=now, **fields)

    ids = [
        send("join", room="orchard", name=name)["session"] for name in ("codex", "claude", "omp")
    ]
    return send, *ids


def snapshot(capsys, *args):
    assert main(["chat", "watch", "--once", "--json", *args]) == 0
    captured = capsys.readouterr()
    assert not captured.err
    return [json.loads(line)["data"] for line in captured.out.splitlines()]


def test_stable_names_and_review_roles(tmp_path, monkeypatch, capsys):
    from afriend.chat.watch import Batch
    from afriend.chatview import View

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    call = local(tmp_path)
    now = int(time.time())
    args = dict(room="demo", harness="codex", model="studio/model-1", role="author", now=now)
    first = call("join", key="one-join-key-0001", **args)
    assert call("join", key="one-join-key-0001", **args) == first
    other = call("join", key="two-join-key-0002", **args)
    assert first["name"] != other["name"]
    a, b = first["session"], other["session"]
    call("send", a, broadcast=True, body="Proposal", now=now)
    call("send", b, broadcast=True, body="Another", now=now)
    header, *items = snapshot(capsys, "--room", "demo")
    assert len(header["peers"]) == 2 and a not in str(items) and b not in str(items)
    view = View("Broadcasts", False)
    view.receive(Batch(header["scope"], header["peers"], items), 0)
    frame = view.render(120, 25, 0)
    compact = view._header(48)[1]
    for who in (first, other):
        assert f"author · {who['name']} · codex · studio/model-1" in frame
        assert who["name"] in compact
    group = call("review", a, peer=[other["name"] + ":ops"], body="private", now=now)
    call("accept", b, request=group["requests"][0], now=now)
    private = snapshot(capsys, "--session", a)
    assert private[-1]["sender_info"]["role"] == "ops"
    assert private[-1]["sender_info"]["name"] == other["name"]
    assert private[-1]["sender_info"]["model"] == "studio/model-1"
    assert snapshot(capsys, "--room", "demo") == [header, *items]
    assert main(["chat", "watch", "--session", a, "--once"]) == 0
    assert f"ops · {other['name']} · codex" in capsys.readouterr().out


def test_explicit_duplicate_names_have_stable_distinct_bubbles(tmp_path, monkeypatch, capsys):
    from afriend.chat.watch import Batch
    from afriend.chatview import View

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    call = local(tmp_path)
    now = int(time.time())
    for _ in range(2):
        peer = call("join", room="x", harness="codex", name="codex", now=now)
        call("send", peer["session"], broadcast=True, body="hi", now=now)
    roster, *items = snapshot(capsys, "--room", "x")
    assert [i["sender_name"] for i in items] == ["codex", "codex"]
    assert items[1]["sender_info"]["nickname"] == peer["nickname"]
    view = View("Broadcasts", False)
    view.receive(Batch(roster["scope"], roster["peers"], items), 0)
    frame = view.render(100, 25, 0)
    assert frame.count(peer["nickname"]) >= 2
    assert view._bubble(0, 100, 25, 0)[0] > view._bubble(1, 100, 25, 0)[0]
    call("leave", peer["session"], now=now)
    assert snapshot(capsys, "--room", "x")[1:] == items


def test_empty_room_creates_nothing(tmp_path, monkeypatch, capsys):
    home = tmp_path / "absent"
    monkeypatch.setenv("XDG_STATE_HOME", str(home))
    frames = snapshot(capsys, "--room", "orchard")
    assert len(frames) == 1 and frames[0]["peers"] == []
    assert not home.exists()


def test_observer_only_broadcast_and_reconnect(tmp_path):
    from afriend.chat.common import ChatError
    from afriend.chat.watch import Watch
    from afriend.chatview import View

    call = local(tmp_path)
    home = tmp_path / "state"
    source = Watch(home, tmp_path, None, {"room": "x"})
    assert not source.poll(now=1000).peers
    a = call("join", room="x", name="a")["session"]
    assert not call("send", a, body="first", broadcast=True)["recipients"]
    participant = Watch(home, tmp_path, a, {})
    assert participant.poll(now=1000).items[0]["body"] == "first"
    view = View("Broadcasts", False)
    assert view.receive(source.poll(now=1000), 0)
    assert "first" in view.render(90, 20, 0)
    home.rename(tmp_path / "offline")
    with pytest.raises(ChatError) as lost:
        participant.poll(now=1000)
    assert lost.value.retryable and lost.value.code == "disconnected"
    with pytest.raises(ChatError) as err:
        source.poll(now=1000)
    assert err.value.retryable
    view.outage = err.value.code
    assert "STALE" in view.render(90, 20, 0)
    (tmp_path / "offline").rename(home)
    assert view.receive(source.poll(now=1000), 1)
    assert "LIVE" in view.render(90, 20, 1)
    assert len(view.items) == 1
    assert not participant.poll(now=1000).items
    call("leave", a)
    with pytest.raises(ChatError) as closed:
        participant.poll(now=1000)
    assert not closed.value.retryable


def test_interactive_loop_shows_outage_and_recovers(monkeypatch, capsys):
    from types import SimpleNamespace

    from afriend import chatterm
    from afriend.chat.common import ChatError
    from afriend.chat.watch import Batch
    from afriend.chatview import View

    ticks = iter(range(8))
    frames = iter([Batch("named:demo", [], []), None, Batch("named:demo", [], [])])

    def poll():
        frame = next(frames)
        if frame is None:
            raise ChatError("busy", "busy", retryable=True)
        return frame

    def select(*args):
        return ([],)

    monkeypatch.setattr(chatterm, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    monkeypatch.setattr(chatterm, "select", SimpleNamespace(select=select))
    monkeypatch.setattr(chatterm, "shutil", SimpleNamespace(get_terminal_size=lambda: (90, 20)))
    with pytest.raises(StopIteration):
        chatterm._loop(SimpleNamespace(poll=poll), View("Broadcasts", False), 0)
    output = capsys.readouterr().out
    assert output.index("LIVE") < output.index("STALE") < output.rindex("LIVE")


def test_stream_reports_one_outage_and_one_recovery(monkeypatch, capsys):
    from types import SimpleNamespace

    from afriend import chatwatch
    from afriend.chat.common import ChatError
    from afriend.chat.watch import Batch
    from afriend.chatdisplay import _Screen

    busy = ChatError("busy", "busy", retryable=True)
    replies = iter([busy, busy, Batch("demo", [], []), KeyboardInterrupt()])

    def poll():
        reply = next(replies)
        if isinstance(reply, BaseException):
            raise reply
        return reply

    monkeypatch.setattr(chatwatch, "time", SimpleNamespace(sleep=lambda _: None))
    with pytest.raises(KeyboardInterrupt):
        chatwatch._stream(
            SimpleNamespace(once=False, json=True),
            SimpleNamespace(session=None, poll=poll),
            "afriend.chat/1",
            _Screen(sys.stdout),
        )
    rows = [json.loads(line)["data"] for line in capsys.readouterr().out.splitlines()]
    assert [row.get("connection") for row in rows] == ["stale", "recovered", None]
    assert all("message" not in row for row in rows)


def test_busy_wait_and_snapshot_recover_after_sqlite_unlock(tmp_path):
    from contextlib import closing
    import sqlite3

    from afriend.chat.common import ChatError
    from afriend.chat.watch import Watch

    call = local(tmp_path)
    a = call("join", room="x", name="a")["session"]
    home = tmp_path / "state"
    source = Watch(home, tmp_path, None, {"room": "x"})
    with closing(sqlite3.connect(home / "afriend/chat/chat.sqlite3")) as db:
        db.execute("BEGIN EXCLUSIVE")
        for operation in (lambda: call("wait", a, timeout=0), lambda: source.poll(now=1000)):
            with pytest.raises(ChatError) as err:
                operation()
            assert err.value.code == "busy" and err.value.retryable
        db.rollback()
    assert call("wait", a, timeout=0)["state"] == "timeout"
    assert source.poll(now=1000).peers[0]["name"] == "a"


def test_exposure_requires_explicit_broadcast(room, capsys, tmp_path):
    call, a, b, c = room
    call("send", a, to=["claude", "omp"], body="targeted")
    direct = call("send", a, to=["claude"], body="secret")
    call("reply", b, message=direct["message"], body="also secret")
    call("offer", b, to=["omp"], body="private offer")
    call("review", c, peer=["claude:ops"], body="private artifact")
    first = call("send", a, broadcast=True, body="question", key="private key")
    call("reply", b, message=first["message"], body="answer")
    path = tmp_path / "state/afriend/chat/chat.sqlite3"
    before = path.read_bytes()
    view = snapshot(capsys, "--room", "orchard")
    assert [r["body"] for r in view[1:]] == ["question", "answer"]
    assert all(
        value not in str(view) for value in [a, b, c, "private key", "secret", "offer", "artifact"]
    )
    assert snapshot(capsys, "--room", "orchard", "--thread", direct["thread"]) == view[:1]
    assert [
        r["body"] for r in snapshot(capsys, "--session", b, "--thread", direct["thread"])[1:]
    ] == ["secret", "also secret"]
    assert len(snapshot(capsys, "--session", c, "--thread", direct["thread"])) == 1
    assert path.read_bytes() == before
    assert direct["message"] in [r["message"] for r in call("inbox", b)["items"]]


def test_session_and_peer_filtering(room, capsys):
    call, a, b, _c = room
    call("send", a, to=["claude"], body="first")
    call("send", b, to=["codex"], body="second")
    call("send", a, to=["omp"], body="third")
    call("send", b, to=["omp"], body="fourth")
    args = ["--session", a, "--peer", "claude"]
    assert [r["body"] for r in snapshot(capsys, *args)[1:]] == ["first", "second"]
    assert [r["body"] for r in snapshot(capsys, *args, "--tail", "1")[1:]] == ["second"]
    assert len(snapshot(capsys, *args, "--tail", "0")) == 1
    call("leave", a)
    assert main(["chat", "watch", "--session", a, "--once"]) == 1
    assert "first" not in capsys.readouterr().out


def test_plain_output_safe(room, capsys):
    call, a, *_ = room
    call("send", a, broadcast=True, body="hi\x1b[2J\n\u202ego")
    assert main(["chat", "watch", "--room", "orchard", "--once"]) == 0
    output = capsys.readouterr().out
    assert "orchard" in output and "codex" in output and "1 message" in output
    assert "\x1b" not in output and "\u202e" not in output


def test_windows_journal_inspection_never_opens_a_competing_handle(tmp_path, monkeypatch):
    import stat
    from types import SimpleNamespace

    from afriend.chat import store
    from afriend.chat.common import ChatError

    monkeypatch.setattr(store, "_WINDOWS", True)
    monkeypatch.setattr(store, "secure_open_read", lambda *a, **k: pytest.fail("opened journal"))
    db = tmp_path / "chat.sqlite3"
    journal = tmp_path / "chat.sqlite3-journal"
    journal.touch()
    assert store._file_info(tmp_path, db, "-journal").st_size == 0
    with monkeypatch.context() as patch:
        info = SimpleNamespace(st_mode=stat.S_IFREG, st_reparse_tag=1)
        patch.setattr(type(journal), "lstat", lambda self: info)
        with pytest.raises(ChatError) as unsafe:
            store._file_info(tmp_path, db, "-journal")
        assert unsafe.value.code == "unsafe_store"

        def locked(self):
            error = PermissionError("sharing violation")
            error.winerror = 32
            raise error

        patch.setattr(type(journal), "lstat", locked)
        with pytest.raises(ChatError) as busy:
            store._file_info(tmp_path, db, "-journal")
        assert busy.value.code == "busy" and busy.value.retryable


def test_stream_starts_before_anyone_joins(tmp_path, monkeypatch):
    home = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(home))
    log = tmp_path / "watch.log"

    def lines(n):
        end = time.monotonic() + 10
        while time.monotonic() < end:
            rows = log.read_bytes().split(b"\n")[:-1]
            if rows and sum(b'"message":' in row for row in rows) >= n:
                return [json.loads(row)["data"] for row in rows]
            time.sleep(0.04)
        pytest.fail(log.read_text())

    with log.open("wb") as stream:
        viewer = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "afriend",
                "chat",
                "watch",
                "--room",
                "orchard",
                "--tail",
                "0",
                "--json",
            ],
            stdout=stream,
        )
        try:
            assert lines(0)[0]["peers"] == []
            call = local(tmp_path)
            now = int(time.time())
            a, _b = [
                call("join", room="orchard", name=name, now=now)["session"]
                for name in ("codex", "omp")
            ]
            for i in range(55):
                call("send", a, now=now, broadcast=True, body=str(i))
            data = lines(55)
            assert [r["body"] for r in data if "message" in r] == list(map(str, range(55)))
        finally:
            viewer.terminate()
            viewer.wait(timeout=5)


def test_effects_are_visible_without_interpreting_control_sequences(room, capsys):
    from afriend.chat.watch import Batch
    from afriend.chatview import View, effect

    call, a, b, _ = room
    first = call("send", a, broadcast=True, body="Shipped!! 🎉")
    call("reply", b, message=first["message"], body="❤️", effect="none")
    call("send", a, broadcast=True, body="hi\x1b[2J\u202ego" + "風" * 80, effect="heart")
    header, *items = snapshot(capsys, "--room", "orchard")
    assert [effect(i) for i in items] == ["confetti", "none", "heart"]
    view = View("Broadcasts", motion=True)
    view.receive(Batch(header["scope"], header["peers"], items), 0)
    frame = view.render(90, 32, 1)
    assert "\033[38;2;" in frame and "\033[48;2;" in frame and "╭" in frame
    assert "\u202e" not in frame and "\033[2J" not in frame
    view.key("r", 2)
    assert "♥" in view.render(90, 32, 2.4)
    assert view.render(90, 32, 4) == frame
    assert "Resize" in view.render(20, 8, 4)


def test_long_press_and_keyboard_are_local(room, capsys):
    from afriend.chat.watch import Batch
    from afriend.chatview import View

    call, a, *_ = room
    call("send", a, broadcast=True, body="OK", effect="gentle")
    header, *items = snapshot(capsys, "--room", "orchard")
    view = View("Broadcasts", motion=True)
    view.receive(Batch(header["scope"], header["peers"], items), 0)
    view.render(80, 24, 0)
    y, (x, _, _) = next(iter(view.hits.items()))
    view.key(f"\x1b[<0;{x};{y}M", 1)
    view.key(f"\x1b[<0;{x};{y}m", 1.61)
    assert "confetti" in view.render(80, 24, 2)
    view.key("4", 2)
    assert "✦" in view.render(80, 24, 2.5)
    assert snapshot(capsys, "--room", "orchard") == [header, *items]
    static = View("Broadcasts", motion=False)
    static.receive(Batch(header["scope"], header["peers"], items), 0)
    before = static.render(80, 24, 0)
    static.key("r", 1)
    assert static.render(80, 24, 1.3) == before


def test_legacy_history_never_becomes_public(tmp_path, monkeypatch, capsys):
    from contextlib import closing
    import sqlite3

    from afriend.chat import reviews, tasks
    from afriend.chat.schema import MESSAGES, ROOMS

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    folder = tmp_path / "state/afriend/chat"
    folder.mkdir(mode=0o700, parents=True)
    path = folder / "chat.sqlite3"
    path.touch(mode=0o600)
    now = int(time.time())
    me = "s_" + "a" * 32
    with closing(sqlite3.connect(path)) as db:
        for stmt in ROOMS + MESSAGES + tasks.SCHEMA + reviews.SCHEMA:
            db.execute(stmt)
        db.execute("PRAGMA user_version=4")
        db.execute("INSERT INTO rooms VALUES ('r','named:orchard')")
        db.execute(
            "INSERT INTO members(id,room,name,harness,delivery,joined,seen,listening,closed) VALUES (?, 'r','codex','codex','manual',?,?,0,NULL)",
            (me, now, now),
        )
        old = dict(
            sender_name="codex",
            recipient_names=["omp"],
            message="m",
            thread="m",
            kind="message",
            body="legacy",
            created=now,
        )
        db.execute(
            "INSERT INTO events VALUES (1,'m','r',?,'m',NULL,NULL,'message',?,?,?)",
            (me, json.dumps(old), now, now + 600),
        )
        db.commit()
    before = path.read_bytes()
    assert len(snapshot(capsys, "--room", "orchard")) == 1
    assert snapshot(capsys, "--session", me)[1]["body"] == "legacy"
    assert path.read_bytes() == before
    local(tmp_path)("checkin", me, now=now)
    assert len(snapshot(capsys, "--room", "orchard")) == 1


@pytest.mark.posix_only(reason="Uses a real pseudo-terminal and POSIX termios")
def test_interactive_terminal_restored_after_exit(tmp_path, monkeypatch):
    import os
    import pty
    import select
    import termios

    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("PYTHONUTF8", "1")
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    master, slave = pty.openpty()
    try:
        saved = termios.tcgetattr(slave)
        viewer = subprocess.Popen(
            [sys.executable, "-m", "afriend", "chat", "watch", "--room", "orchard"],
            stdin=slave,
            stdout=slave,
        )
        try:
            # A frame can span several PTY reads. Keep draining output through
            # terminal restoration, including on systems where TCSADRAIN waits
            # for the master to read every byte before the child can exit.
            deadline = time.monotonic() + 10
            output = bytearray()
            for marker in (b"\x1b[?1049h", b"\x1b[?1049l"):
                while marker not in output:
                    remaining = deadline - time.monotonic()
                    assert remaining > 0 and select.select([master], [], [], remaining)[0]
                    chunk = os.read(master, 4096)
                    assert chunk
                    output.extend(chunk)
                if marker == b"\x1b[?1049h":
                    os.write(master, b"q")
            assert viewer.wait(timeout=10) == 0
            # Darwin marks PENDIN when restoring ICANON. Let the terminal
            # process the next input line before comparing every flag, and
            # verify the shell would receive a normal line after the viewer.
            os.write(master, b"after viewer\n")
            assert select.select([slave], [], [], 5)[0]
            assert os.read(slave, 256) == b"after viewer\n"
            assert termios.tcgetattr(slave) == saved
        finally:
            if viewer.poll() is None:
                viewer.kill()
                viewer.wait(timeout=5)
    finally:
        os.close(slave)
        os.close(master)
