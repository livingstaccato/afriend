"""Two conversations must not do the same work, and neither should have to guess."""

from concurrent.futures import ThreadPoolExecutor

from chat_support import chat, local
import pytest

from afriend.chat.common import ChatError


@pytest.fixture
def pair(tmp_path):
    me, peer = local(tmp_path, "mine", "claude"), local(tmp_path, "theirs", "codex")
    me("join", room="r", name="wren")
    peer("join", room="r", name="lark")
    return me, peer


def _refusal(call, op="claim", **fields):
    with pytest.raises(ChatError) as caught:
        call(op, **fields)
    return caught.value


@pytest.mark.parametrize(
    "words",
    [
        "fix the flaky wait test",
        "Fix flaky wait test.",
        "I'll take on the flaky wait test fix",
        "flaky wait test",
    ],
)
def test_work_a_peer_has_is_refused_with_who_has_it(pair, words):
    me, peer = pair
    peer("claim", work="Fix the flaky wait test")
    error = _refusal(me, work=words)
    assert error.code == "already_claimed"
    assert "🎶 lark · codex has taken on “Fix the flaky wait test”" in str(error)
    assert error.details["claims"][0]["by"] == "🎶 lark · codex"


def test_different_work_is_allowed_and_shows_what_others_hold(pair):
    me, peer = pair
    peer("claim", work="fix the flaky wait test", path=["tests/test_chat_rooms.py"])
    mine = me("claim", work="write release notes", path=["CHANGELOG.md"])
    assert mine["yours"] and [item["work"] for item in mine["others"]] == [
        "fix the flaky wait test"
    ]
    assert me("claim", work="write release notes")["claim"] == mine["claim"]


@pytest.mark.parametrize("path", ["src/a.py", "./src/a.py", "src", "src\\a.py"])
def test_the_same_files_are_refused_whatever_the_words(pair, path):
    me, peer = pair
    peer("claim", work="tidy imports", path=["src/a.py"])
    assert _refusal(me, work="speed up parsing", path=[path]).code == "already_claimed"
    me("claim", work="speed up parsing", path=["src/ab.py"])


def test_finished_work_is_not_repeated_by_accident(pair):
    me, peer = pair
    held = peer("claim", work="update the diagrams", path=["docs/a.puml"])
    peer("release", target=held["claim"], done=True)
    peer("leave")
    assert "already finished" in str(_refusal(me, work="update diagrams"))
    me("claim", work="rename headings", path=["docs/a.puml"])
    assert me("claim", work="update diagrams", anyway=True)["yours"]
    assert _refusal(me, op="release", target=held["claim"]).code == "not_yours"


@pytest.mark.parametrize("how", ["release", "leave"])
def test_work_given_up_is_free_again(pair, how):
    me, peer = pair
    held = peer("claim", work="update the diagrams")
    if how == "release":
        peer("release", target=held["claim"])
    else:
        peer("leave")
    assert me("claim", work="update the diagrams")["others"] == []


def test_taking_over_tells_the_one_who_had_it(pair):
    me, peer = pair
    held = peer("claim", work="update the diagrams")
    peer("notice")
    assert me("claim", work="update the diagrams", take=True)["yours"]
    assert "1 unread from 🪶 wren · claude" in peer("notice", event="step")["line"]
    assert "took over" in peer("inbox")["items"][0]["body"]
    assert _refusal(peer, op="release", target=held["claim"], done=True).code == "not_yours"


def test_saying_i_will_take_it_claims_it_or_is_not_sent(pair):
    me, peer = pair
    asked = me("send", broadcast=True, body="who takes the docs and the tests?")
    said = peer("reply", message=asked["message"], body="docs: mine", claim=["write the docs"])
    assert said["claims"][0]["work"] == "write the docs"
    error = _refusal(me, op="send", to=["@codex"], body="I do docs", claim=["write docs"])
    assert error.code == "already_claimed"
    assert len(peer("inbox")["items"]) == 1
    assert [item["work"] for item in me("claims")["claims"]] == ["write the docs"]


def test_only_one_of_many_at_once_gets_it(tmp_path):
    peers = [local(tmp_path, f"c{n}", "codex") for n in range(6)]
    for call in peers:
        call("join", room="r")

    def reach(call):
        try:
            return call("claim", work="fix the build")["yours"]
        except ChatError as error:
            return error.code

    with ThreadPoolExecutor(6) as pool:
        got = list(pool.map(reach, peers))
    assert got.count(True) == 1 and got.count("already_claimed") == 5


def test_the_command_line(tmp_path):
    one = {"CLAUDE_CODE_SESSION_ID": "one", "CLAUDECODE": "1"}
    two = {"CODEX_THREAD_ID": "two"}
    chat(tmp_path, "join", "--room", "r", env=one)
    chat(tmp_path, "join", "--room", "r", env=two)
    held = chat(tmp_path, "claim", "fix the build", "--path", "Makefile", env=one)
    error = chat(tmp_path, "claim", "fix build", env=two, error="already_claimed")
    assert error["claims"][0]["paths"] == ["Makefile"]
    assert len(chat(tmp_path, "claims", env=two)["claims"]) == 1
    assert chat(tmp_path, "release", held["claim"], "--done", env=one)["state"] == "done"
