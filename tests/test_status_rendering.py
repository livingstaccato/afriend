"""Rendering and lifecycle status checks split from the core status contract."""

import json

import pytest
from test_status import _args, _event, _hold_lock_in_child, _run

from afriend.commands import status


def test_status_and_watch_use_only_the_latest_lifecycle_invocation(tmp_path, capsys):
    root = tmp_path / "runs"
    run = _run(root, state="waiting-for-orchestrator", events=False)
    first_start = _event(
        "run_started", {"mode": "report", "profile": "quick", "scope": "doc", "status": "started"}
    )
    first_finish = _event("run_finished", {"status": "halted", "next_action": "resume"})
    resumed_start = _event(
        "run_started",
        {"mode": "crossexam", "profile": "balanced", "scope": "repo", "status": "started"},
    )
    resumed_finish = _event(
        "run_finished", {"status": "completed", "next_action": "inspect_report"}
    )
    (run / "events.jsonl").write_text(
        first_start + "\n" + first_finish + "\n" + resumed_start + "\n", encoding="utf-8"
    )
    child = _hold_lock_in_child(run)  # the resumed invocation's live writer
    try:
        assert status.cmd_status(_args("run-status", out=root, json_output=True)) == 0
    finally:
        child.communicate(input="", timeout=10)
    summary = json.loads(capsys.readouterr().out)
    assert (summary["state"], summary["mode"], summary["profile"], summary["scope"]) == (
        "live",
        "crossexam",
        "balanced",
        "repo",
    )
    observed = list(
        status.watch_events(
            run / "events.jsonl",
            root=root,
            poll_s=0,
            start_at_end=True,
            snapshots=[
                first_start + "\n" + first_finish + "\n" + resumed_start + "\n",
                first_start
                + "\n"
                + first_finish
                + "\n"
                + resumed_start
                + "\n"
                + resumed_finish
                + "\n",
            ],
        )
    )
    assert [event.type for event in observed] == ["run_finished"]


def test_status_surfaces_safe_scope_rounds_and_finished_friend_rows(tmp_path, capsys):
    root = tmp_path / "runs"
    run = _run(root)
    meta = json.loads((run / "run.json").read_text(encoding="utf-8"))
    meta["rounds_run"] = 2
    meta["roster"] = [
        {
            "name": "fake-doc-0",
            "cli": "fake",
            "lens": "security",
            "scope": "doc",
            "model": None,
            "effort": None,
            "timeout": 1,
        },
        {
            "name": "fake-repo-0",
            "cli": "fake",
            "lens": "ops",
            "scope": "repo",
            "model": None,
            "effort": None,
            "timeout": 1,
        },
    ]
    (run / "run.json").write_text(json.dumps(meta), encoding="utf-8")
    (run / "events.jsonl").write_text(
        _event("run_started", {"mode": "report", "profile": "quick", "status": "started"})
        + "\n"
        + _event(
            "friend_finished",
            {
                "friend": "fake-doc-0",
                "provider": "fake",
                "lens": "configured",
                "round": 1,
                "duration_s": 1.0,
                "status": "succeeded",
            },
        )
        + "\n"
        + _event(
            "friend_failed",
            {
                "friend": "fake-repo-0",
                "provider": "fake",
                "lens": "configured",
                "round": 2,
                "duration_s": 2.0,
                "status": "failed",
            },
        )
        + "\n"
        + _event("round_finished", {"round": 2, "status": "completed"})
        + "\n"
        + _event("run_finished", {"status": "completed", "next_action": "inspect_report"})
        + "\n",
        encoding="utf-8",
    )
    assert status.cmd_status(_args("run-status", out=root, json_output=True)) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["scope"] == "repo"
    assert summary["rounds"] == {"current": 2, "final": 2}
    assert [row["status"] for row in summary["friends"]["rows"]] == ["succeeded", "failed"]


@pytest.mark.parametrize("state", ["terminal", "running"])
def test_watch_reports_unavailable_events_and_returns(tmp_path, capsys, state):
    root = tmp_path / "runs"
    _run(root, state=state, events=False)
    assert status.cmd_status(_args("run-status", out=root, watch=True)) == 0
    assert "live events unavailable" in capsys.readouterr().err


def test_watch_details_replays_complete_ledger_once_with_quoted_text(tmp_path, capsys):
    from afriend.cli import main

    root = tmp_path / "runs"
    run = _run(root)
    ledger = run / "claims.jsonl"
    verdict = {
        "type": "verdict",
        "claim_id": "c-0001@1",
        "judge": "other/ops",
        "round": 2,
        "verdict": "upheld",
        "confidence": "high",
        "evidence_assessment": "supported",
        "reasoning": "Confirmed\n\033[2Jbad\u202e",
        "counter_evidence": None,
        "amended_claim": None,
    }
    with ledger.open("a") as out:
        print(json.dumps(verdict), file=out)
    events = run / "events.jsonl"
    start, finish = events.read_text().splitlines()
    completed = _event("round_finished", {"round": 1, "status": "completed"})
    events.write_text("\n".join([start, finish, start, completed, finish]) + "\n")
    args = ["status", run.name, "--out", str(root), "--watch"]
    assert main(args) == 0
    captured = capsys.readouterr()
    assert not captured.err
    assert "Missing check" not in captured.out
    assert main([*args, "--details"]) == 0
    output = capsys.readouterr().err
    assert output.count("inspect_report") == 1
    assert output.count("Missing check") == output.count("Confirmed") == 1
    assert (
        output.index("Missing check") < output.index("other/ops") < output.index("inspect_report")
    )
    assert "upheld" in output and "missing check" not in output
    assert "\033" not in output and "\u202e" not in output
    assert main([*args, "--details", "--json"]) == 2


def test_watch_details_idle_tick_finishes_partial_append(tmp_path, monkeypatch, capsys):
    from types import SimpleNamespace

    from afriend.cli import main

    root = tmp_path / "runs"
    run = _run(root, state="running", events=False)
    ledger = run / "claims.jsonl"
    claim = ledger.read_bytes()
    ledger.write_bytes(claim[:36])
    events = run / "events.jsonl"
    start = _event("run_started", {"mode": "report", "profile": "quick", "status": "started"})
    finish = _event("run_finished", {"status": "completed", "next_action": "inspect_report"})
    events.write_text(start + "\n")
    taps = []

    def advance(seconds):
        taps.append(seconds)
        if len(taps) == 1:
            ledger.write_bytes(claim)
        else:
            assert len(taps) == 2
            assert "Missing check" in capsys.readouterr().err
            events.write_text(start + "\n" + finish + "\n")

    child = _hold_lock_in_child(run)
    try:
        monkeypatch.setattr(status, "time", SimpleNamespace(sleep=advance))
        assert main(["status", run.name, "--out", str(root), "--watch", "--details"]) == 0
    finally:
        child.communicate(input="", timeout=10)
    tail = capsys.readouterr().err
    assert "Missing check" not in tail and "inspect_report" in tail


def test_interrupted_watch_recovers_complete_claims_once(tmp_path, monkeypatch, capsys):
    from afriend import reviewwatch

    root = tmp_path / "runs"
    run = _run(root, state="running", events=False)
    start = _event("run_started", {"mode": "report", "profile": "quick", "status": "started"})
    (run / "events.jsonl").write_text(start + "\n")
    args = _args(run.name, out=root, watch=True)
    args.details = True
    ledger = run / "claims.jsonl"
    records = ledger.read_bytes() + b'{"type":'
    ledger.write_bytes(records)
    assert status.cmd_status(args) == 1
    assert capsys.readouterr().err.count("Missing check") == 1

    def die(**kwargs):
        ledger.write_bytes(records)
        return False

    ledger.write_bytes(b"")
    monkeypatch.setattr(status, "_writer_alive", lambda *a, **k: True)
    monkeypatch.setattr(reviewwatch, "_writer_alive", lambda *a, **k: die())
    assert status.cmd_status(args) == 1
    output = capsys.readouterr().err
    assert output.count("Missing check") == 1 and "without run_finished" in output


def test_terminal_watch_timer_and_no_color_heartbeat(tmp_path, monkeypatch):
    import io
    from types import SimpleNamespace

    from afriend import reviewwatch

    stream = io.StringIO()
    monkeypatch.setattr(stream, "isatty", lambda: True)
    monkeypatch.setattr("sys.stderr", stream)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.delenv("NO_COLOR", raising=False)
    clock = [0.0]
    monkeypatch.setattr(
        reviewwatch, "time", SimpleNamespace(time=lambda: clock[0], monotonic=lambda: clock[0])
    )
    view = reviewwatch.ReviewWatch(tmp_path, root=tmp_path, details=False)
    view.tick()
    view.clear()
    text = stream.getvalue()
    assert "38;2;" in text and "LIVE" in text and text.endswith("\r\033[K")
    monkeypatch.setenv("NO_COLOR", "1")
    view = reviewwatch.ReviewWatch(tmp_path, root=tmp_path, details=False)
    clock[0] = 14.99
    view.tick()
    assert stream.getvalue() == text
    clock[0] = 15
    view.tick()
    plain = stream.getvalue()[len(text) :]
    assert "last event 15s ago" in plain and "\033" not in plain


def test_judging_queue_visible_before_first_verdict(tmp_path, capsys):
    from afriend.progress import Progress
    from afriend.runstore import RunStore

    root = tmp_path / "runs"
    store = RunStore(root, "run-status")
    progress = Progress(event_writer=store.events_writer(), enabled=False)
    progress.run_started("crossexam", "quick", "doc")
    progress.round_started(2, "judging", ["a", "b"])
    progress.friend_dispatched("b", 30, provider="fake", lens="ops", round_no=2)
    child = _hold_lock_in_child(store.run_dir)
    try:
        summary = status.summarize(store.run_dir, root=root)
        assert summary["rounds"]["current"] == 2
        assert [r["status"] for r in summary["friends"]["rows"]] == ["waiting", "judging"]
    finally:
        child.communicate(input="", timeout=10)
    progress.friend_finished("b", "answered")
    progress.friend_dispatched("a", 30, provider="fake", round_no=2)
    progress.friend_finished("a", "answered")
    progress.round_finished(2, "done")
    progress.run_finished("completed", "inspect_report", duration_s=2)
    args = _args("run-status", out=root, watch=True)
    args.details = True
    assert status.cmd_status(args) == 0
    feed = capsys.readouterr().err
    assert "ops  ·  b  judging" in feed
    assert feed.index("b  waiting") < feed.index("b  judging") < feed.index("b  succeeded")
