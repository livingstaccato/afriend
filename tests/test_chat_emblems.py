"""Every member has an emoji that fits its name, and may choose another."""

from contextlib import closing
import sqlite3

from chat_support import chat, local
import pytest

from afriend.chat import emblems, names
from afriend.chat.common import ChatError


def test_every_built_in_name_has_its_own_theme_and_all_follow_the_rule():
    assert set(emblems.THEMES) == set(names.DEFAULT)
    everything = [*emblems.THEMES.values(), *emblems.POOL]
    assert len(set(everything)) == len(everything)
    assert all(map(emblems.allowed, everything))


@pytest.mark.parametrize(
    "value",
    [
        *"😀🥰🙈👍🤝👀💪🧠👤👶🧑🧙🕺💃🎅🏃💋💕🧡💢🏁🚩🏴🫠🫡🫶☺☝✊",
        "❤️",
        "🇫🇷",
        "👩‍🚀",
        "a",
        "",
        "★",
        "🦊🦊",
        4,
    ],
)
def test_faces_hands_people_hearts_flags_and_text_are_refused(value):
    assert not emblems.allowed(value)


def test_a_name_brings_its_theme_and_a_choice_outlasts_a_rename(tmp_path):
    me = local(tmp_path, "mine", "claude")
    assert me("join", room="r", name="otter")["display"] == "🦦 otter · claude"
    assert me("join", name="lark")["emoji"] == "🎶"
    assert me("join", emoji="🦊")["display"] == "🦊 lark · claude"
    assert me("join", name="wren")["emoji"] == "🦊"
    with pytest.raises(ChatError, match="Faces, hands, people"):
        me("join", emoji="😀")


def test_two_peers_do_not_get_the_same_emoji_by_default(tmp_path):
    first = local(tmp_path, "one", "claude")("join", room="r", name="lark")
    second = local(tmp_path, "two", "codex")("join", room="r", name="lark-2")
    other = local(tmp_path, "six", "agy")("join", room="r", name="zebra")
    assert len({first["emoji"], second["emoji"], other["emoji"]}) == 3
    assert emblems.choose("zebra") == emblems.choose("Zebra")


def test_a_message_and_every_listing_carry_it(tmp_path):
    me, peer = local(tmp_path, "mine", "claude"), local(tmp_path, "theirs", "codex")
    me("join", room="r", name="asker")
    peer("join", room="r", name="lark", emoji="🐙")
    peer("send", to=["@claude"], body="hi")
    assert me("inbox")["items"][0]["sender_emoji"] == "🐙"
    assert me("peers")["peers"][0]["display"] == "🐙 lark · codex"
    assert me("checkin", ambient=True)["unread_from"][0]["display"] == "🐙 lark · codex"


def test_a_store_from_before_still_reads_and_keeps_its_mail(tmp_path):
    from afriend.chat.watch import Watch

    me, peer = local(tmp_path, "mine", "claude"), local(tmp_path, "theirs", "codex")
    me("join", room="r", name="asker")
    peer("join", room="r", name="lark", emoji="🐙")
    peer("send", to=["@claude"], body="hi")
    with closing(sqlite3.connect(tmp_path / "state/afriend/chat/chat.sqlite3")) as db:
        for table in ("marks", "pace", "emblems"):
            db.execute(f"DROP TABLE {table}")
        db.commit()
    batch = Watch(tmp_path / "state", tmp_path, None, {"room": "r"}).poll(now=1000)
    assert {peer["emoji"] for peer in batch.peers} == {"🎶", emblems.choose("asker")}
    assert me("inbox")["items"][0]["body"] == "hi"


def test_the_command_line_takes_one(tmp_path):
    made = chat(tmp_path, "join", "--room", "r", "--name", "pip", "--emoji", "🐙")
    assert made["emoji"] == "🐙"
    chat(tmp_path, "join", "--room", "r", "--emoji", "🏴", error="invalid_field")
