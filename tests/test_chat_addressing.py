"""Reaching a peer by what a person calls it, before or after it arrives."""

from concurrent.futures import ThreadPoolExecutor
import json
import subprocess
import time

from chat_support import address, chat, local
import pytest

from afriend.chat import hostid, names, parked, rooms, watch
from afriend.chat.common import RETENTION, ChatError, Context
from afriend.chat.service import LocalChat
from afriend.chat.store import transaction

CLAUDE = {"CLAUDECODE": "1", "CLAUDE_CODE_SESSION_ID": "claude-conversation-one"}
CODEX = {"CODEX_THREAD_ID": "0199c0de-0000-7000-8000-000000000001"}


@pytest.fixture
def repo(tmp_path):
    path = tmp_path / "orchard"
    subprocess.run(["git", "init", "-b", "trunk", path], check=True, capture_output=True)
    return path


def _bodies(data):
    return [item["body"] for item in data["items"]]


def test_mail_sent_before_its_recipient_exists_is_waiting_when_it_joins(tmp_path):
    claude = local(tmp_path, "one", "claude")
    codex = local(tmp_path, "two", "codex")
    claude("join", room="r", name="asker")

    sent = claude("send", to=["@codex"], body="which case is missing?")
    assert sent["delivery"] == "parked" and sent["recipients"] == []
    assert sent["parked"] == [{"selector": "@codex", "state": "parked"}]

    arrived = codex("join", room="r", now=1015, ambient=True)
    assert arrived["unread"] == 1
    assert arrived["unread_from"][0]["harness"] == "claude"
    assert _bodies(codex("inbox", now=1016)) == ["which case is missing?"]

    (event,) = claude("thread", thread=sent["thread"], now=1017)["items"]
    (hold,) = event["parked"]
    me = codex("checkin", now=1018)
    assert hold == dict(
        selector="@codex", state="bound", peer=me["id"], peer_name=me["name"], at=1015
    )
    assert event["recipients"] == [me["id"]] and event["delivery"] == "queued"
    # The one who received it can answer it, and the sender can collect that.
    codex("reply", message=sent["message"], body="the stale one", now=1019)
    answer = claude("wait", thread=sent["thread"], timeout=0, now=1020)
    assert answer["state"] == "ready" and _bodies(answer) == ["the stale one"]


def test_a_wait_counts_a_recipient_who_has_not_arrived(tmp_path):
    claude = local(tmp_path, "one", "claude")
    claude("join", room="r")
    sent = claude("send", to=["@codex"], body="hello?")
    waiting = claude("wait", thread=sent["thread"], replies=1, timeout=0)
    assert waiting["pending"] == ["@codex"] and waiting["pending_ids"] == []


def test_a_selector_two_peers_answer_to_is_refused_with_both_listed(tmp_path):
    call = local(tmp_path)
    sender = call("join", room="r", name="asker", harness="claude")["session"]
    first = call("join", room="r", name="lark", harness="codex", task="fix resume")
    second = call("join", room="r", name="wren", harness="codex")
    for op, fields in (
        ("send", {"to": ["@codex"], "body": "hi"}),
        ("offer", {"to": ["codex"], "body": "hi"}),
        ("review", {"peer": ["@codex:ops"], "body": "hi"}),
        ("wait", {"sender_filter": "@codex", "timeout": 0}),
    ):
        with pytest.raises(ChatError) as refused:
            call(op, sender, **fields)
        assert refused.value.code == "ambiguous"
        listed = {item["id"]: item for item in refused.value.details["candidates"]}
        assert listed.keys() == {first["id"], second["id"]}
        assert listed[first["id"]]["task"] == "fix resume"
    for peer in (first, second):
        assert call("inbox", peer["session"])["items"] == []


def test_the_cli_lists_ambiguous_candidates_in_its_error(tmp_path):
    join = ("join", "--room", "r", "--harness")
    sender = chat(tmp_path, *join, "claude")["session"]
    peers = [chat(tmp_path, *join, "codex") for _ in range(2)]
    error = chat(tmp_path, "send", "--session", sender, "--to", "@codex", "hi", error="ambiguous")
    assert {item["id"] for item in error["candidates"]} == {peer["id"] for peer in peers}
    assert not any(peer["session"] in json.dumps(error) for peer in peers)


def _arrive_together(tmp_path, *conversations):
    """Two peers join before any operation looks for parked mail."""
    with transaction(tmp_path / "state") as db:
        for name in conversations:
            ctx = Context(
                db, "", "named:r", "join", {}, 1001, tmp_path, "k", rooms.host_key("codex", name),
                "codex",
            )  # fmt: skip
            rooms.join(ctx, "named:r")


def test_parked_mail_two_peers_answer_to_is_held_until_one_is_left(tmp_path):
    claude = local(tmp_path, "one", "claude")
    first, second = (local(tmp_path, name, "codex") for name in ("two", "three"))
    claude("join", room="r")
    sent = claude("send", to=["@codex"], body="private question")
    _arrive_together(tmp_path, "two", "three")

    (event,) = claude("thread", thread=sent["thread"], now=1002)["items"]
    (hold,) = event["parked"]
    assert hold["state"] == "ambiguous" and len(hold["candidates"]) == 2
    for peer in (first, second):
        seen = peer("checkin", now=1003, ambient=True)
        assert seen["unread"] == 0
        assert [item["message"] for item in seen["held"]] == [sent["message"]]
        assert "private question" not in json.dumps(seen)
        assert peer("inbox", now=1003)["items"] == []

    second("leave", now=1004)
    assert _bodies(first("inbox", now=1005)) == ["private question"]


def test_parked_mail_can_be_withdrawn_and_expires(tmp_path):
    claude = local(tmp_path, "one", "claude")
    claude("join", room="r")
    sent = claude("send", to=["@codex"], body="never mind")
    other = local(tmp_path, "nosy", "omp")
    other("join", room="r")
    with pytest.raises(ChatError):
        other("retract", message=sent["message"])
    assert claude("retract", message=sent["message"])["retracted"] == ["@codex"]
    with pytest.raises(ChatError):
        claude("retract", message=sent["message"])
    old = claude("send", to=["@codex"], body="too old")
    claude("checkin", now=1000 + RETENTION - 1)
    late = local(tmp_path, "two", "codex")
    assert late("join", room="r", now=1001 + RETENTION, ambient=True)["unread"] == 0
    assert old["expires"] == 1000 + RETENTION


def test_part_of_an_audience_can_be_here_and_part_parked(tmp_path):
    claude = local(tmp_path, "one", "claude")
    omp = local(tmp_path, "two", "omp")
    claude("join", room="r")
    here = omp("join", room="r")
    sent = claude("send", to=["@omp", "@codex"], body="both of you")
    assert sent["recipients"] == [here["id"]] and sent["delivery"] == "queued"
    assert [hold["selector"] for hold in sent["parked"]] == ["@codex"]


@pytest.mark.parametrize(
    "selector", ["@lark", "LARK", "@codex", "@role:Author", "@task:fix  the resume path"]
)
def test_every_part_of_a_display_name_selects_its_peer(tmp_path, selector):
    call = local(tmp_path)
    sender = call("join", room="r", name="asker")["session"]
    peer = call(
        "join", room="r", name="lark", harness="codex", role="author", task="Fix the resume path"
    )
    assert peer["display"] == "🎶 lark · codex · Fix the resume path"
    assert call("send", sender, to=[selector], body="x")["recipients"] == [peer["id"]]


def test_a_review_takes_a_selector_that_has_its_own_colon(tmp_path):
    call = local(tmp_path)
    sender = call("join", room="r", name="asker")["session"]
    critic = call("join", room="r", name="lark", role="author")["session"]
    call("review", sender, peer=["@role:author:ops"], body="draft")
    assert [item["kind"] for item in call("inbox", critic)["items"]] == ["review"]


def test_a_task_selector_is_exact(tmp_path):
    call = local(tmp_path)
    sender = call("join", room="r", name="asker")["session"]
    call("join", room="r", name="lark", task="Fix the resume path")
    assert call("send", sender, to=["@task:resume"], body="x")["delivery"] == "parked"


def test_a_conversation_keeps_its_name_and_another_gets_its_own(tmp_path):
    one, two = local(tmp_path, "one", "codex"), local(tmp_path, "two", "codex")
    first = one("join", room="r")
    other = two("join", room="r")
    assert first["name"] != other["name"]
    one("leave")
    again = one("join", room="r")
    assert again["name"] == first["name"] and again["session"] != first["session"]


def test_names_come_from_the_users_file_and_never_from_a_repository(tmp_path, monkeypatch, repo):
    for hostile in (repo / "chat-names", repo / ".afriend/chat-names", repo / "afriend/chat-names"):
        hostile.parent.mkdir(exist_ok=True)
        hostile.write_text("administrator\n")
    plain = chat(tmp_path, "join", cwd=repo, env=CODEX)
    assert plain["name"] in names.DEFAULT
    mine = tmp_path / "config/afriend/chat-names"
    mine.parent.mkdir(parents=True)
    mine.write_text("# not a word\nquince\n../escape\n")
    assert names.pool(mine) == ("quince",)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    assert local(tmp_path, "one")("join", room="r")["name"] == "quince"
    assert local(tmp_path, "two")("join", room="r")["name"] == "quince-2"


def test_a_declared_harness_that_contradicts_detection_is_flagged(tmp_path):
    joined = chat(tmp_path, "join", "--room", "r", "--harness", "codex", env=CLAUDE)
    assert joined["harness"] == "codex" and joined["harness_source"] == "declared"
    observer = chat(tmp_path, "join", "--room", "r", "--name", "observer")["session"]
    (peer,) = chat(tmp_path, "peers", "--session", observer)["peers"]
    assert peer["harness_mismatch"] is True and peer["detected_harness"] == "claude"


def test_a_detected_harness_needs_no_argument_and_raises_no_flag(tmp_path):
    joined = chat(tmp_path, "join", "--room", "r", env=CLAUDE)
    assert (joined["harness"], joined["harness_source"]) == ("claude", "detected")
    assert "harness_mismatch" not in joined
    assert CLAUDE["CLAUDE_CODE_SESSION_ID"] not in json.dumps(joined)


def test_an_agent_inside_another_is_not_bound_as_the_outer_one():
    assert hostid.identify(CLAUDE)[1] is not None
    assert hostid.identify({**CLAUDE, **CODEX})[1] is None


@pytest.mark.parametrize(
    "operation",
    [("peers",), ("who",), ("inbox",), ("checkin",), ("unlisten",), ("wait", "--timeout", "0"),
     ("peers", "--wait", "0"), ("send", "--to", "@omp", "x")],
)  # fmt: skip
def test_every_operation_reports_unread_mail(tmp_path, operation):
    join = ("join", "--room", "r")
    reader = chat(tmp_path, *join, "--name", "reader")
    writer = chat(tmp_path, *join, "--name", "writer", "--harness", "codex")["session"]
    chat(tmp_path, "send", "--session", writer, "--to", "reader", "hello")
    told = chat(tmp_path, *operation, "--session", reader["session"], whole=True)
    assert told["ambient"]["unread"] == 1
    assert told["ambient"]["unread_from"][0]["display"].endswith(" writer · codex")
    assert [peer["name"] for peer in told["ambient"]["joined"]] == ["writer"]
    again = chat(tmp_path, *operation, "--session", reader["session"], whole=True)
    assert again["ambient"]["unread"] == 1 and again["ambient"]["joined"] == []


@pytest.mark.parametrize("selector", [None, "@codex"])
def test_a_wait_for_peers_ends_when_one_joins(tmp_path, selector):
    call = local(tmp_path)
    now = int(time.time())
    me = call("join", room="r", name="asker", now=now)["session"]
    fields = {"wait": 30, **({"match": selector} if selector else {})}
    with ThreadPoolExecutor(1) as pool:
        waiting = pool.submit(call, "peers", me, now=None, **fields)
        time.sleep(0.6)
        assert not waiting.done()
        call("join", room="r", name="lark", harness="codex", now=now)
        # Well inside the 30s wait: the join ended it, not the deadline. How
        # soon depends on the machine.
        roster = waiting.result(timeout=10)
    assert roster["wait_state"] == "ready" and roster["peers"][0]["name"] == "lark"


def test_a_wait_for_peers_reports_the_roster_at_its_deadline(tmp_path):
    call = local(tmp_path)
    me = call("join", room="r", name="asker")["session"]
    call("join", room="r", name="wren", harness="omp")
    roster = call("peers", me, match="@codex", wait=1)
    assert roster["wait_state"] == "timeout" and roster["matched"] == []
    assert [peer["name"] for peer in roster["peers"]] == ["wren"]
    joined = call("join", room="r", name="late", expect="@codex", timeout=0)
    assert joined["expected"]["matched"] == []
    there = call("join", room="r", name="later", expect="@omp", timeout=5)
    assert there["expected"]["wait_state"] == "ready"


def test_the_first_operation_joins_with_the_detected_identity(tmp_path, repo):
    sent = chat(tmp_path, "send", "--to", "@codex", "ready?", cwd=repo, env=CLAUDE, whole=True)
    assert sent["ambient"]["auto_joined"] and sent["data"]["delivery"] == "parked"
    inbox = chat(tmp_path, "inbox", cwd=repo, env=CODEX, whole=True)
    assert inbox["ambient"]["auto_joined"] and _bodies(inbox["data"]) == ["ready?"]
    later = chat(tmp_path, "inbox", cwd=repo, env=CODEX, whole=True)
    assert "auto_joined" not in later["ambient"]

    members = {m["harness"]: m for m in chat(tmp_path, "who", cwd=repo, env=CLAUDE)["members"]}
    assert members["claude"]["you"] and not members["codex"]["you"]
    assert members["codex"]["where"] == "orchard@trunk"
    assert members["codex"]["unread"] == 1
    assert members["codex"]["harness_source"] == "detected"


def test_git_never_runs_while_the_store_is_locked(tmp_path, repo, monkeypatch):
    """A slow git must not stop every other session from reading its mail."""
    from afriend import gitproc

    run, calls = gitproc.run_git, []

    def unlocked(*args, **kwargs):
        with transaction(tmp_path / "state", nonblocking=True):
            calls.append(args)
        return run(*args, **kwargs)

    monkeypatch.setattr(gitproc, "run_git", unlocked)
    service = LocalChat(tmp_path / "state")
    for op, binding, fields in (
        ("join", None, {}),
        ("join", "one", {}),
        ("join", "one", {"role": "author"}),
        ("join", None, {"key": "k" * 16}),
        ("who", "two", {}),
        ("checkin", "two", {}),
    ):
        calls.clear()
        service.call(
            op, session=None, fields=fields, cwd=repo, now=1000, binding=binding, host="codex"
        )
        assert calls, op


def test_a_host_that_names_no_conversation_must_join_explicitly(tmp_path):
    chat(tmp_path, "inbox", error="join_required")
    chat(tmp_path, "inbox", env={"OMPCODE": "1"}, error="join_required")


def test_leaving_a_room_never_joined_does_not_join_it(tmp_path, repo):
    chat(tmp_path, "leave", cwd=repo, env=CLAUDE, error="unavailable")
    observer = chat(tmp_path, "join", "--name", "observer", cwd=repo)["session"]
    assert chat(tmp_path, "peers", "--session", observer)["peers"] == []


def test_an_id_or_self_is_never_parked(tmp_path):
    call = local(tmp_path)
    me = call("join", room="r", name="asker", harness="claude")
    for target, code in (
        (me["id"], "self_target"),
        ("p_" + "0" * 32, "unavailable"),
        (me["session"], "private_id"),
    ):
        with pytest.raises(ChatError) as refused:
            call("send", me["session"], to=[target], body="x")
        assert refused.value.code == code
    # A harness is not one conversation: another of the same kind may come.
    assert call("send", me["session"], to=["@claude"], body="x")["delivery"] == "parked"


def test_parked_mail_stays_out_of_public_views_and_reaches_a_running_watch(tmp_path):
    call = local(tmp_path)
    lead = call("join", room="r", name="lead")["session"]
    peer = call("join", room="r", name="lark")["session"]
    call("send", lead, to=["@role:tester"], body="for a tester")
    call("send", lead, to=["lark"], body="newer")
    public = watch.Watch(tmp_path / "state", tmp_path, None, {"room": "r"})
    private = watch.Watch(tmp_path / "state", tmp_path, peer, {})
    assert public.poll(now=1000).items == []
    assert _bodies({"items": private.poll(now=1000).items}) == ["newer"]
    call("join", room="r", name="wren", role="tester")
    assert private.poll(now=1000).items == []
    with transaction(tmp_path / "state") as db:
        db.execute("UPDATE members SET role='tester' WHERE handle=?", (peer,))
        db.execute("UPDATE parked SET state='parked', peer=NULL")
        db.execute("UPDATE members SET closed=1 WHERE name='wren'")
        room = db.execute("SELECT id FROM rooms").fetchone()[0]
        parked.settle(db, room, 1000)
    assert _bodies({"items": private.poll(now=1000).items}) == ["for a tester"]
    assert public.poll(now=1000).items == []
    assert address(tmp_path, peer)


def test_a_watch_filter_takes_a_selector(tmp_path):
    call = local(tmp_path)
    lead = call("join", room="r", name="lead", harness="claude")["session"]
    for name, harness in (("lark", "codex"), ("wren", "omp")):
        call("join", room="r", name=name, harness=harness)
        call("send", lead, to=[name], body=f"for {name}")
    for peer, seen in (("@codex", ["for lark"]), ("wren", ["for wren"]), ("@kimi", [])):
        view = watch.Watch(tmp_path / "state", tmp_path, lead, {"peer": peer})
        assert _bodies({"items": view.poll(now=1000).items}) == seen
