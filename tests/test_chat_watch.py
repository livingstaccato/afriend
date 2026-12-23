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


def test_empty_room_creates_nothing(tmp_path, monkeypatch, capsys):
    home = tmp_path / "absent"
    monkeypatch.setenv("XDG_STATE_HOME", str(home))
    frames = snapshot(capsys, "--room", "orchard")
    assert len(frames) == 1 and frames[0]["peers"] == []
    assert not home.exists()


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
            assert select.select([master], [], [], 10)[0]
            assert b"\x1b[?1049h" in os.read(master, 65536)
            os.write(master, b"q")
            assert viewer.wait(timeout=10) == 0
            assert termios.tcgetattr(slave) == saved
        finally:
            if viewer.poll() is None:
                viewer.kill()
                viewer.wait(timeout=5)
    finally:
        os.close(slave)
        os.close(master)
