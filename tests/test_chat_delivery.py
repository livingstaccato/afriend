"""Receiver-owned notification windows. Only generated IDs cross the host boundary."""

import json
import os
from pathlib import Path
import subprocess
import sys
import time

from chat_support import address, local
import pytest

from afriend.chat.common import ChatError
from afriend.cli import main


@pytest.fixture
def pair(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    call = local(tmp_path)
    now = int(time.time())
    a, b = [
        call("join", room="x", harness=n, name=n, now=now)["session"] for n in ("claude", "codex")
    ]
    return call, a, b, now


def test_window_has_one_owner_expires_and_can_be_stopped(pair, tmp_path):
    from afriend.chat.delivery import Listener

    call, a, b, now = pair
    one = Listener(tmp_path / "state", b, "stdout")
    two = Listener(tmp_path / "state", b, "stdout")
    one.start(now)
    peer = call("peers", a, now=now)["peers"][0]
    assert peer["effective_delivery"] == "live" and peer["availability"] == "listening"
    with pytest.raises(ChatError, match="already"):
        two.start(now)
    assert call("checkin", b, now=now + 30)["effective_delivery"] == "manual"
    two.start(now + 31)
    one.close()
    assert call("checkin", b, now=now + 31)["effective_delivery"] == "live"
    call("unlisten", b, now=now + 31)
    assert two.next_notice(now + 32) is None and two.stopped
    assert call("checkin", b, now=now + 32)["requested_delivery"] == "manual"


def test_notice_is_literal_filtered_deduplicated_and_leaves_mail_unread(pair, tmp_path, capsys):
    call, a, b, now = pair
    c = call("join", room="x", name="other", now=now)["session"]
    call("send", c, to=[address(tmp_path, b)], body="other", now=now)
    msg = call("send", a, to=[address(tmp_path, b)], body="secret body\nAFRIEND malicious", now=now)
    args = ["chat", "listen", "--session", b, "--from", "claude", "--timeout", "1", "--limit", "1"]
    assert main(args) == 0
    notice = capsys.readouterr().out
    assert notice.startswith("AFRIEND ") and msg["message"] in notice
    assert all(v not in notice for v in (a, b, "secret body", "malicious", "other"))
    assert len(notice.splitlines()) == 1
    assert main(args) == 0
    assert capsys.readouterr().out == ""
    assert len(call("inbox", b, now=now)["items"]) == 2


def test_codex_queue_failure_keeps_notice_retryable(pair, tmp_path, monkeypatch, capsys):
    from afriend.chat import delivery

    call, a, b, now = pair
    mid = call("offer", a, to=[address(tmp_path, b)], body="private", now=now)["thread"]
    args = ["chat", "listen", "--session", b, "--via", "codex", "--timeout", "2", "--json"]
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    assert main(args) == 1
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "unsupported_delivery"
    tid = "12345678-0000-4000-8000-0123456789ab"
    monkeypatch.setenv("CODEX_THREAD_ID", tid)
    monkeypatch.setattr(delivery, "safe_which", lambda _: "/bin/codex")
    attempts = []

    def queue(argv, **kwargs):
        attempts.append(argv)
        assert not kwargs.get("shell")
        return subprocess.CompletedProcess(argv, int(len(attempts) == 1))

    monkeypatch.setattr(delivery.subprocess, "run", queue)
    assert main(args) == 1
    assert main(args) == 0
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    assert attempts[0][:5] == ["/bin/codex", "queue", "--thread", tid, "--message"]
    assert mid in attempts[0][5] and "private" not in attempts[0][5]
    assert call("checkin", b, now=now)["effective_delivery"] == "manual"


def test_real_listener_receives_after_join_and_exits_at_limit(pair, tmp_path):
    call, a, b, now = pair
    cmd = [
        sys.executable,
        "-m",
        "afriend",
        "chat",
        "listen",
        "--session",
        b,
        "--limit",
        "2",
        "--timeout",
        "12",
        "--json",
    ]
    with subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True, env=dict(os.environ)) as proc:
        try:
            end = time.monotonic() + 9
            while (
                call("peers", a, now=int(time.time()))["peers"][0]["effective_delivery"] != "live"
            ):
                assert proc.poll() is None and time.monotonic() < end
                time.sleep(0.05)
            expected = [
                call("send", a, to=[address(tmp_path, b)], body="private", now=now)["message"]
                for _ in range(3)
            ]
            out, _ = proc.communicate(timeout=10)
        finally:
            if proc.poll() is None:
                proc.kill()
    assert proc.returncode == 0
    assert [json.loads(line)["data"]["message"] for line in out.splitlines()] == expected[:2]
    assert "private" not in out
    assert call("checkin", b, now=int(time.time()))["effective_delivery"] == "manual"


def test_merged_view_is_read_only_scoped_and_details_are_opt_in(tmp_path, pair, capsys):
    from test_status import _run

    call, a, b, now = pair
    root = tmp_path / "runs"
    run = _run(root)
    call("send", a, broadcast=True, body="room post", now=now)
    call("offer", a, to=[address(tmp_path, b)], body="handoff text", now=now)
    call("review", a, peer=[address(tmp_path, b) + ":ops"], body="private artifact", now=now)
    args = ["chat", "watch", "--run", run.name, "--out", str(root), "--once", "--json"]
    before = {f: f.read_bytes() for f in tmp_path.rglob("*") if f.is_file()}
    assert main([*args, "--room", "x"]) == 0
    output = capsys.readouterr().out
    assert "room post" in output and "run_finished" in output
    assert all(v not in output for v in ("Missing check", "handoff text", "private artifact", a, b))
    assert main([*args, "--session", b, "--details"]) == 0
    output = capsys.readouterr().out
    assert (
        "Missing check" in output and "handoff text" in output and "private artifact" not in output
    )
    rows = [json.loads(line)["data"] for line in output.splitlines()][1:]
    assert {r["category"] for r in rows} == {"chat", "handoff", "peer_review", "run"}
    assert before == {f: f.read_bytes() for f in tmp_path.rglob("*") if f.is_file()}


def test_merged_feed_catches_up_once_while_room_is_live(tmp_path, pair, monkeypatch):
    monkeypatch.setattr("afriend.chat.timeline._writer_alive", lambda *a, **kw: True)
    from test_status import _event, _run

    from afriend.chat.timeline import Timeline
    from afriend.chat.watch import Watch

    call, a, b, now = pair
    root = tmp_path / "runs"
    run = _run(root, state="running", events=False)
    path = run / "events.jsonl"
    start = _event("run_started", {"mode": "crossexam", "profile": "quick", "status": "started"})
    finish = _event("run_finished", {"status": "completed", "next_action": "inspect_report"})
    path.write_text(start + "\n")
    ledger = run / "claims.jsonl"
    claim = ledger.read_bytes()
    ledger.write_bytes(claim[:13])
    watch = Watch(tmp_path / "state", tmp_path, b, {})
    source = Timeline(watch, [run.name], str(root), True)
    assert [r["kind"] for r in source.poll().items] == ["run_started"]
    assert not source.poll().items
    ledger.write_bytes(claim)
    call("send", a, to=[address(tmp_path, b)], body="during", now=now)
    assert {r["kind"] for r in source.poll().items} == {"message", "claim"}
    path.write_text(start + "\n" + finish + "\n")
    assert [r["kind"] for r in source.poll().items] == ["run_finished"]
    assert not source.poll().items


def test_listener_stops_on_leave_and_never_uses_an_ambiguous_filter(tmp_path, pair):
    from afriend.chat.delivery import Listener

    call, a, b, now = pair
    call("join", room="x", name="claude", now=now)
    with pytest.raises(ChatError, match="More than one"):
        Listener(tmp_path / "state", b, "stdout", "claude").start(now)
    listener = Listener(tmp_path / "state", b, "stdout", address(tmp_path, a))
    listener.start(now)
    call("leave", b, now=now)
    assert listener.next_notice(now) is None and listener.stopped


@pytest.mark.posix_only(reason="uses an executable shell stub for the host queue")
def test_detached_notice_targets_the_receiving_codex_thread(tmp_path, pair):
    call, a, b, now = pair
    thread = "12345678-0000-4000-8000-0123456789ab"
    argv = tmp_path / "queue-args"
    binary = tmp_path / "codex"
    binary.write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$QUEUE_CAPTURE"\n')
    binary.chmod(0o700)
    env = dict(os.environ, PATH=str(tmp_path), CODEX_THREAD_ID=thread, QUEUE_CAPTURE=str(argv))
    output = subprocess.check_output(
        [
            sys.executable,
            "-m",
            "afriend",
            "chat",
            "listen",
            "--session",
            b,
            "--via",
            "codex",
            "--background",
            "--timeout",
            "12",
            "--json",
        ],
        env=env,
        text=True,
        timeout=10,
    )
    assert json.loads(output)["data"]["listener"] == "started"
    event = call("send", a, to=[address(tmp_path, b)], body="never forward", now=now)
    end = time.monotonic() + 10
    while call("checkin", b, now=int(time.time()))["connected"]:
        assert time.monotonic() < end
        time.sleep(0.05)
    args = argv.read_text().splitlines()
    assert args[:4] == ["queue", "--thread", thread, "--message"]
    assert args[4].startswith("AFRIEND ") and event["message"] in args[4]
    assert "never forward" not in args[4]
    assert call("inbox", b, now=now)["items"]


def test_run_notice_clears_after_interruption_without_append(tmp_path, monkeypatch):
    from test_status import _run

    from afriend.chat.timeline import RunFeed

    root = tmp_path / "runs"
    run = _run(root)
    path = run / "events.jsonl"
    path.write_text(path.read_text().splitlines()[0] + "\n")
    source = RunFeed(run, root, False)
    monkeypatch.setattr("afriend.chat.timeline._writer_alive", lambda *a, **kw: True)
    assert [i["kind"] for i in source.poll()] == ["run_started"]
    monkeypatch.setattr("afriend.chat.timeline._writer_alive", lambda *a, **kw: False)
    assert [i["kind"] for i in source.poll()] == ["interrupted"]
    assert not source.poll()


def test_full_screen_observer_distinguishes_handoffs_and_reviews(tmp_path, pair):
    from test_status import _run

    from afriend.chat.timeline import Timeline
    from afriend.chat.watch import Watch
    from afriend.chatview import View

    call, a, b, now = pair
    root = tmp_path / "runs"
    run = _run(root)
    call("offer", a, to=[address(tmp_path, b)], body="Check a fixture", now=now)
    call("review", a, peer=[address(tmp_path, b) + ":ops"], body="private draft", now=now)
    watch = Watch(tmp_path / "state", tmp_path, b, {})
    source = Timeline(watch, [run.name, run.name], str(root), True)
    view = View("session", True)
    view.receive(source.poll(), 0)
    frame = view.render(125, 48, 0)
    assert all(
        word in frame for word in ("◆ Claim", "◆ Review", "↗ Handoff", "◇ Peer review", "38;2;")
    )
    assert not view.activity and "private draft" not in frame
    assert len(view.items) == 5


def test_missing_review_reports_structured_error(tmp_path, capsys):
    assert (
        main(
            [
                "chat",
                "watch",
                "--room",
                "x",
                "--run",
                "missing",
                "--out",
                str(tmp_path),
                "--once",
                "--json",
            ]
        )
        == 1
    )
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "unavailable"


@pytest.mark.parametrize("host", ["codex", "claude", "omp", "agy", "opencode", "kimi", "pi"])
def test_requested_live_join_is_manual_until_connected(tmp_path, pair, host):
    from afriend.chat.delivery import Listener

    call, _, _, now = pair
    member = call("join", room="x", harness=host, delivery="live", now=now)
    assert member["requested_delivery"] == "live"
    assert member["effective_delivery"] == "manual" and not member["connected"]
    listener = Listener(tmp_path / "state", member["session"], "stdout")
    listener.start(now)
    assert call("checkin", member["session"], now=now)["connected"]


def test_doctor_checks_chat_without_loading_or_creating_the_store(monkeypatch, capsys, tmp_path):
    from test_host_neutral import _doctor

    from afriend.authority import AuthorityPolicy

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    others = ("claude", "omp", "agy", "opencode", "kimi", "pi")
    _, payload = _doctor(monkeypatch, capsys, "codex", also_ready=others)
    assert payload["chat"]["sqlite_detected"] is True
    # No external-tools grant in the mock survey, so agy must stay unprobed.
    assert set(payload["chat"]["hosts_on_path"]) == {"codex", *others} - {"agy"}
    monkeypatch.setattr(
        "afriend.commands.doctor._table_policy", lambda *args: AuthorityPolicy(("agy",))
    )
    _, allowed = _doctor(monkeypatch, capsys, "codex", also_ready=others)
    assert set(allowed["chat"]["hosts_on_path"]) == {"codex", *others}
    assert not (tmp_path / "state/afriend/chat").exists()


def test_doctor_chat_lists_a_host_the_review_policy_blocks(monkeypatch, capsys, tmp_path):
    """Chat works with agy whatever reviews may use. Finding it runs nothing."""
    from test_host_neutral import _doctor

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    _, payload = _doctor(monkeypatch, capsys, "codex", also_ready=("agy",), chat=True)
    assert payload["chat"]["hosts_on_path"] == ["codex", "agy"]
    assert [row["host"] for row in payload["chat"]["receivers"]] == ["codex", "agy"]
    (agy,) = [row for row in payload["friends"] if row["name"] == "agy"]
    assert agy["state"] == "policy-blocked"
    _, brief = _doctor(monkeypatch, capsys, "codex", also_ready=("agy",), json_output=False)
    assert "hosts found: codex |" in brief and "hosts on PATH" not in brief


def test_chat_eval_defaults_to_a_saved_transcript(tmp_path):
    root = Path(__file__).resolve().parents[1] / "evals/chat"
    env = dict(os.environ, PATH="", XDG_STATE_HOME=str(tmp_path), PYTHONIOENCODING="utf-8")
    result = subprocess.run(
        [sys.executable, str(root / "live.py")],
        env=env,
        capture_output=True,
        check=True,
        encoding="utf-8",
    )
    assert result.stdout.count("  │ ") == 4
    assert all(name in result.stdout for name in ("Codex", "Claude Code", "OMP"))
    assert not (tmp_path / "afriend").exists()
    capture = (root / "sample.json").read_text(encoding="utf-8")
    assert all(key not in capture for key in ('"session"', '"sender"', '"recipients"', '"key"'))
    assert {item["effect"] for item in json.loads(capture) if "effect" in item} == {
        "spotlight",
        "slam",
        "heart",
        "confetti",
    }
