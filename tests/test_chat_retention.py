from chat_support import chat, local
import pytest

from afriend.chat.common import RETENTION, ChatError
from afriend.chat.store import transaction


def test_preview_preserves_inbox(tmp_path):
    a, b = [chat(tmp_path, "join", "--room", "x", "--name", n)["session"] for n in "ab"]
    chat(tmp_path, "send", "--session", a, "--to", "b", "keep")
    preview = chat(tmp_path, "prune", "--older-than", "30")
    assert preview["deleted"] == 0
    assert len(chat(tmp_path, "inbox", "--session", b)["items"]) == 1


def test_cleanup_removes_unreferenced_ghosts_only_after_confirmation(tmp_path):
    call = local(tmp_path)
    call("join", room="old", name="a", key="retained-join-key")
    call("join", room="current", name="b", now=1001 + RETENTION)
    for confirm in (False, True):
        result = call("prune", now=1002 + RETENTION, older_than=30, confirm=confirm)
        assert result["eligible"] == result["deleted"] == 0
        assert result["eligible_members"] == result["eligible_rooms"] == 1
        assert result["deleted_members"] == result["deleted_rooms"] == int(confirm)
        with transaction(tmp_path / "state") as db:
            rooms = [r[0] for r in db.execute("SELECT scope FROM rooms ORDER BY scope")]
            assert rooms == (["named:current"] if confirm else ["named:current", "named:old"])
            assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_prune_rechecks_recent_activity_and_keeps_new_task(tmp_path):
    call = local(tmp_path)
    a, b = [call("join", room="x", name=n)["session"] for n in "ab"]
    call("send", a, to=["b"], body="old")
    old = call("offer", a, to=["b"], body="Old task")
    call("accept", b, request=old["request"])
    assert call("prune", now=1000 + RETENTION - 1, older_than=1)["eligible"] == 0
    now = 1001 + RETENTION
    # Keep both bindings alive across the expiry of their first messages.
    for sid in (a, b):
        call("checkin", sid, now=now - 2)
    preview = call("prune", now=now, older_than=30)
    assert preview["eligible"] == 2 and preview["deleted"] == 0
    assert preview["eligible_members"] == preview["eligible_rooms"] == 0
    call("complete", b, request=old["request"], body="late", now=now)
    new = call("offer", a, to=["b"], body="New task", now=now)
    call("accept", b, request=new["request"], now=now)
    result = call("prune", now=now, older_than=30, confirm=True)
    assert result["eligible"] == result["deleted"] == 1
    assert result["deleted_members"] == result["deleted_rooms"] == 0
    assert call("prune", now=now, older_than=30, confirm=True)["deleted"] == 0
    assert call("status", a, request=new["request"], now=now)["state"] == "active"
    assert call("status", a, request=old["request"], now=now)["detail"] == "late"
    with transaction(tmp_path / "state") as db:
        assert db.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 5
        assert db.execute("SELECT COUNT(*) FROM retries").fetchone()[0] == 3


def test_prune_preserves_whole_review_and_rolls_back_interruption(tmp_path):
    call = local(tmp_path)
    a, b, c = [call("join", room="x", name=n)["session"] for n in "abc"]
    group = call("review", a, body="Frozen", peer=["b:ops", "c:ops"])
    first, second = group["requests"]
    call("decline", b, request=first)
    call("decline", c, request=second, now=1010)
    assert call("prune", now=RETENTION + 1001, older_than=30, confirm=True)["eligible"] == 0
    when = RETENTION + 1011
    assert call("prune", now=when, older_than=30)["eligible"] == 2
    with transaction(tmp_path / "state") as db:
        db.execute("""CREATE TRIGGER interrupt BEFORE DELETE ON events
                      BEGIN SELECT RAISE(ABORT, 'stop'); END""")
    with pytest.raises(ChatError) as err:
        call("prune", now=when, older_than=30, confirm=True)
    assert err.value.code == "storage"
    with transaction(tmp_path / "state") as db:
        assert db.execute("SELECT artifact FROM review_groups").fetchone()[0] == b"Frozen"
        assert db.execute("SELECT COUNT(*) FROM reviews").fetchone()[0] == 2
        db.execute("DROP TRIGGER interrupt")
    assert call("prune", now=when, older_than=30, confirm=True)["deleted"] == 2
    with transaction(tmp_path / "state") as db:
        for table in ("events", "requests", "reviews", "review_groups", "inbox", "retries"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
        assert not db.execute("PRAGMA foreign_key_check").fetchall()
