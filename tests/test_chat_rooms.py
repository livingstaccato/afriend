from chat_support import address, chat
import pytest


def test_two_sessions(tmp_path):
    a, b, c = [
        chat(tmp_path, "join", "--room", room, "--name", name)
        for room, name in [("repo", "a"), ("repo", "b"), ("other", "c")]
    ]
    assert len({x["session"] for x in (a, b, c)}) == 3
    assert a["effective_delivery"] == "manual"
    result = chat(tmp_path, "peers", "--session", a["session"])
    assert [p["name"] for p in result["peers"]] == ["b"]


def test_join_retry_is_room_scoped_and_never_revives_a_closed_session(tmp_path):
    from chat_support import local

    from afriend.chat.common import ChatError

    call = local(tmp_path)
    fields = dict(room="demo", name="peer", key="reconnect-join-key")
    sid = call("join", **fields)["session"]
    other = call("join", room="other", name="peer", key="reconnect-join-key")["session"]
    assert other != sid
    observer = call("join", room="demo", name="watcher")["session"]
    (away,) = call("peers", observer, now=87400)["peers"]
    assert away["availability"] == "away"
    assert call("join", now=87400, **fields)["session"] == sid
    assert call("peers", observer, now=87400)["peers"][0]["availability"] == "manual"
    with pytest.raises(ChatError, match="different input"):
        call("join", **{**fields, "name": "new"})
    call("leave", sid, now=87401)
    with pytest.raises(ChatError, match="closed"):
        call("join", now=87401, **fields)


def test_repository_scope_follows_linked_worktrees_only(tmp_path):
    import subprocess

    repo = tmp_path / "repo"
    linked = tmp_path / "linked"
    clone = tmp_path / "clone"

    def git(*args):
        subprocess.run(["git", *args], check=True, cwd=tmp_path, capture_output=True)

    git("init", repo)
    git(
        "-C",
        repo,
        "-c",
        "user.name=A",
        "-c",
        "user.email=a@example.com",
        "commit",
        "--allow-empty",
        "-m",
        "init",
    )
    git("-C", repo, "worktree", "add", "--detach", linked)
    git("clone", repo, clone)
    a, b, c = [chat(tmp_path, "join", "--name", "same", cwd=wd) for wd in (repo, linked, clone)]
    assert a["room"] == b["room"] != c["room"]
    # A sender is never one of its own recipients, so its namesake is unambiguous.
    sent = chat(tmp_path, "send", "--session", a["session"], "--to", "same", "hello")
    assert sent["recipients"] == [b["id"]]
    chat(
        tmp_path,
        "send",
        "--session",
        a["session"],
        "--to",
        c["id"],
        "hello",
        error="unavailable",
    )
    chat(tmp_path, "leave", "--session", b["session"])
    chat(tmp_path, "checkin", "--session", b["session"], error="unavailable")


def test_no_implicit_fallback_or_identity_spoofing(tmp_path):
    from chat_support import local

    from afriend.chat.common import RETENTION, ChatError

    call = local(tmp_path)
    for fields in (
        {"delivery": "live"},
        {"delivery": "turn"},
        {"sender": "admin"},
        {"name": "../foo"},
    ):
        with pytest.raises(ChatError):
            call("join", **{"name": "a", "room": "x", **fields})
    a = call("join", name="a", room="x")["session"]
    with pytest.raises(ChatError):
        call("send", a, to=["b"], sender="spoof", body="hello")
    with pytest.raises(ChatError):
        call("checkin", a, now=1000 + RETENTION)


def test_failed_store_creation_rolls_back(tmp_path, monkeypatch):
    import sqlite3

    from chat_support import local

    from afriend.chat import tasks
    from afriend.chat.common import ChatError

    with monkeypatch.context() as patch:
        patch.setattr(tasks, "SCHEMA", (*tasks.SCHEMA, "broken statement"))
        with pytest.raises(ChatError):
            local(tmp_path)("join", name="a", room="x")
    db = sqlite3.connect(tmp_path / "state/afriend/chat/chat.sqlite3")
    try:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 0
        assert not db.execute("SELECT name FROM sqlite_master").fetchall()
    finally:
        db.close()
    assert local(tmp_path)("join", name="a", room="x")["name"] == "a"


@pytest.mark.posix_only(reason="POSIX owner modes and symbolic links")
def test_private_state_and_side_files(tmp_path):
    from chat_support import local

    from afriend.chat.common import ChatError

    call = local(tmp_path)
    call("join", room="r", name="a")
    directory = tmp_path / "state/afriend/chat"
    db = directory / "chat.sqlite3"
    assert directory.stat().st_mode & 0o777 == 0o700
    assert db.stat().st_mode & 0o777 == 0o600
    db.chmod(0o644)
    with pytest.raises(ChatError, match="private"):
        call("join", room="r", name="b")
    db.chmod(0o600)
    target = tmp_path / "target"
    target.write_bytes(b"untouched")
    (directory / "chat.sqlite3-journal").symlink_to(target)
    with pytest.raises(ChatError):
        call("join", room="r", name="b")
    assert target.read_bytes() == b"untouched"


def test_wait_refuses_a_sender_name_two_peers_share(tmp_path):
    from chat_support import local

    from afriend.chat.common import ChatError

    call = local(tmp_path)
    me = call("join", room="orchard", name="me")["session"]
    trusted = call("join", room="orchard", name="codex")["session"]
    call("send", trusted, to=["me"], body="from the first codex")

    # One peer holds the name: the filter is unambiguous.
    ready = call("wait", me, timeout=0, sender_filter="codex")
    assert [item["sender"] for item in ready["items"]] == [address(tmp_path, trusted)]

    call("join", room="orchard", name="codex")
    with pytest.raises(ChatError) as caught:
        call("wait", me, timeout=0, sender_filter="codex")
    assert caught.value.code == "ambiguous"

    # A peer's ID still names exactly one sender.
    by_id = call("wait", me, timeout=0, sender_filter=address(tmp_path, trusted))
    assert [item["sender"] for item in by_id["items"]] == [address(tmp_path, trusted)]


@pytest.mark.posix_only(reason="creating a symlink needs no privilege on POSIX")
def test_a_state_home_reached_through_a_link_works_and_a_planted_link_does_not(tmp_path):
    # macOS spells its temp and /tmp directories through links, so an
    # operator-chosen state home often has one above it.
    real = tmp_path / "real"
    real.mkdir()
    linked = tmp_path / "linked"
    linked.symlink_to(real, target_is_directory=True)
    joined = chat(linked, "join", "--room", "orchard", "--name", "a", cwd=tmp_path)
    assert joined["session"].startswith("s_")
    assert (real / "state" / "afriend" / "chat" / "chat.sqlite3").is_file()

    # Below the state home nothing may be a link: that is where another
    # process could redirect the store.
    planted = tmp_path / "planted"
    (planted / "state").mkdir(parents=True)
    (tmp_path / "elsewhere").mkdir()
    (planted / "state" / "afriend").symlink_to(tmp_path / "elsewhere", target_is_directory=True)
    chat(planted, "join", "--room", "orchard", "--name", "a", cwd=tmp_path, error="storage")
    assert not any((tmp_path / "elsewhere").iterdir())
