"""Interactive TTY claim picker tests for `afriend resolve <run-id> --interactive` / `-i`."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import replace
import io
import json
from pathlib import Path
import subprocess

import pytest

from afriend.cliargs import build_parser
from afriend.commands.resolve import cmd_resolve
from afriend.errors import UsageError
from afriend.ledger import Claim, Ledger, Resolution
from afriend.resolutions import resolve_form_error


def _claim(
    claim_id: str,
    severity: str,
    *,
    location: str = "auth.py:2",
    text: str | None = None,
) -> Claim:
    return Claim(
        id=claim_id,
        supersedes=None,
        origin=["fake/security"],
        lens="security",
        round=1,
        advisory=False,
        severity=severity,
        claim=text if text is not None else f"{severity} problem in guard",
        location=location,
        evidence=f"{location} demonstrates the problem",
        failure_scenario="untrusted input reaches handler",
        suggested_fix="validate before dispatch",
    )


def _git_repo(tmp_path: Path) -> tuple[Path, str]:
    root = tmp_path / "repo"
    root.mkdir()

    def git(*args: str) -> str:
        res = subprocess.run(
            ["git", "-c", "commit.gpgsign=false", *args],
            cwd=root,
            check=True,
            capture_output=True,
            text=True,
        )
        return res.stdout.strip()

    git("init", "-q")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "T")
    (root / "auth.py").write_text("line1\nline2\nline3\n", encoding="utf-8")
    (root / "other.py").write_text("a\nb\nc\n", encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    return root, git("rev-parse", "HEAD")


def _make_run(
    tmp_path: Path,
    claims: list[Claim],
    *,
    states: dict[str, str] | None = None,
    repo_root: Path | None = None,
    snapshot_sha: str | None = None,
    friends: list[dict[str, object]] | None = None,
) -> tuple[Path, Ledger]:
    run = tmp_path / "run-interactive"
    run.mkdir()
    meta: dict[str, object] = {"rounds_run": 1}
    if states is not None:
        meta["claim_states"] = states
    if repo_root is not None and snapshot_sha is not None:
        meta["snapshot"] = {"repo_root": str(repo_root), "commit": snapshot_sha}
    if friends is not None:
        meta["friends"] = friends
    (run / "run.json").write_text(json.dumps(meta), encoding="utf-8")
    ledger = Ledger(run / "claims.jsonl")
    for claim in claims:
        ledger.append(claim)
    return run, ledger


def _scripted_input(responses: list[str | BaseException]) -> Callable[[str], str]:
    items = iter(responses)

    def _read(_prompt: str = "") -> str:
        try:
            item = next(items)
        except StopIteration as exc:
            raise AssertionError("picker asked for more input than scripted") from exc
        if isinstance(item, BaseException):
            raise item
        return item

    return _read


def _patch_tty(monkeypatch: pytest.MonkeyPatch, answers: list[str | BaseException]) -> None:
    from afriend.commands import resolve_picker

    monkeypatch.setattr(resolve_picker, "_is_interactive_tty", lambda: True)
    monkeypatch.setattr(resolve_picker, "_read_input", _scripted_input(answers))


def test_resolve_parser_accepts_interactive_and_author():
    parser = build_parser()
    parsed = parser.parse_args(["resolve", "run-1", "--interactive"])
    assert parsed.interactive is True
    assert parsed.list is False
    assert parsed.next is False

    short = parser.parse_args(["resolve", "run-1", "-i", "--author", "alice"])
    assert short.interactive is True
    assert short.author == "alice"


@pytest.mark.parametrize(
    "argv",
    [
        ["resolve", "run-1", "--interactive", "--list"],
        ["resolve", "run-1", "--interactive", "--next"],
        ["resolve", "run-1", "--interactive", "--claim", "c-0001@1"],
        ["resolve", "run-1", "--interactive", "--disposition", "fixed"],
        ["resolve", "run-1", "--interactive", "--evidence", "auth.py:2"],
        [
            "resolve",
            "run-1",
            "-i",
            "--claim",
            "c-0001@1",
            "--disposition",
            "rejected",
            "--evidence",
            "auth.py:2",
        ],
    ],
)
def test_resolve_parser_rejects_interactive_combined_with_conflicting_flags(argv):
    with pytest.raises(SystemExit) as raised:
        build_parser().parse_args(argv)
    assert raised.value.code == 2


@pytest.mark.parametrize(
    "kwargs",
    [
        {"discovery": True, "interactive": True},
        {"interactive": True, "claim": "c-0001@1"},
        {"interactive": True, "disposition": "fixed"},
        {"interactive": True, "evidence": "auth.py:2"},
    ],
)
def test_resolve_form_error_and_cmd_resolve_refuse_conflicting_interactive_flags(tmp_path, kwargs):
    run, _ = _make_run(tmp_path, [_claim("c-0001@1", "high")])
    error = resolve_form_error(
        discovery=kwargs.get("discovery", False),
        interactive=kwargs.get("interactive", False),
        claim=kwargs.get("claim"),
        disposition=kwargs.get("disposition"),
        evidence=kwargs.get("evidence"),
        author=None,
    )
    assert error is not None
    ns = argparse.Namespace(
        run_id=str(run),
        out=None,
        list=kwargs.get("discovery", False),
        next=False,
        interactive=kwargs.get("interactive", False),
        claim=kwargs.get("claim"),
        disposition=kwargs.get("disposition"),
        evidence=kwargs.get("evidence"),
        author=None,
    )
    with pytest.raises(UsageError, match="--interactive"):
        cmd_resolve(ns)


def test_resolve_interactive_refuses_non_tty_without_mutating(tmp_path, monkeypatch):
    run, _ = _make_run(tmp_path, [_claim("c-0001@1", "high")])
    before = (run / "claims.jsonl").read_bytes()
    monkeypatch.setattr("sys.stdin", io.StringIO(""))

    args = build_parser().parse_args(["resolve", str(run), "--interactive"])
    with pytest.raises(UsageError, match=r"TTY|terminal"):
        cmd_resolve(args)
    assert (run / "claims.jsonl").read_bytes() == before


def test_resolve_interactive_empty_claims_checks_review_completeness(tmp_path, monkeypatch, capsys):
    _patch_tty(monkeypatch, [])

    # Answered friend, no claims -> exit 0
    clean_parent = tmp_path / "clean"
    clean_parent.mkdir()
    clean_run, _ = _make_run(
        clean_parent,
        [],
        friends=[{"name": "codex-ops", "status": "ok"}],
    )
    assert cmd_resolve(build_parser().parse_args(["resolve", str(clean_run), "-i"])) == 0
    assert "No unresolved claims. No resolution action is needed." in capsys.readouterr().out

    # Failed friend, no claims -> exit 1
    failed_parent = tmp_path / "failed"
    failed_parent.mkdir()
    failed_run, _ = _make_run(
        failed_parent,
        [],
        friends=[{"name": "codex-ops", "status": "failed: timeout"}],
    )
    assert cmd_resolve(build_parser().parse_args(["resolve", str(failed_run), "-i"])) == 1
    out = capsys.readouterr().out
    assert "did not complete a review" in out
    assert "Resolution cannot clear a gate that never gathered evidence." in out


@pytest.mark.git
def test_resolve_interactive_records_fixed_resolution_and_clears_gate(
    tmp_path, monkeypatch, capsys
):
    repo_root, sha = _git_repo(tmp_path)
    (repo_root / "auth.py").write_text("line1\nFIXED\nline3\n", encoding="utf-8")
    claim = _claim("c-0001@1", "high", location="auth.py:2")
    run, ledger = _make_run(
        tmp_path,
        [claim],
        states={claim.id: "settled-upheld"},
        repo_root=repo_root,
        snapshot_sha=sha,
    )
    _patch_tty(
        monkeypatch,
        [
            "1",  # select claim 1
            "1",  # fixed
            "auth.py:2",  # evidence
            "y",  # confirm record
        ],
    )

    rc = cmd_resolve(
        build_parser().parse_args(["resolve", str(run), "--interactive", "--author", "alice"])
    )

    assert rc == 0
    captured = capsys.readouterr()
    assert "c-0001@1 fixed (location-changed)" in captured.out
    assert "gate clear" in captured.out
    assert "c-0001@1 fixed (location-changed) -- evidence: auth.py:2" in captured.err

    resolutions = [r for r in ledger.records() if isinstance(r, Resolution)]
    assert len(resolutions) == 1
    assert resolutions[0].claim_id == "c-0001@1"
    assert resolutions[0].disposition == "fixed"
    assert resolutions[0].author == "alice"
    assert resolutions[0].evidence == "auth.py:2"
    assert resolutions[0].verified == "location-changed"


@pytest.mark.git
def test_resolve_interactive_refuses_fixed_on_unchanged_and_allows_recovery(
    tmp_path, monkeypatch, capsys
):
    repo_root, sha = _git_repo(tmp_path)
    claim = _claim("c-0001@1", "high", location="auth.py:2")
    run, ledger = _make_run(
        tmp_path,
        [claim],
        states={claim.id: "settled-upheld"},
        repo_root=repo_root,
        snapshot_sha=sha,
    )
    _patch_tty(
        monkeypatch,
        [
            "1",  # select claim 1
            "fixed",  # try fixed on unchanged file
            "auth.py:2",  # unchanged -> refused!
            "accepted-risk",  # loop back to disposition -> pick accepted-risk
            "auth.py:2",  # unchanged is allowed for accepted-risk
            "y",  # confirm
        ],
    )

    rc = cmd_resolve(build_parser().parse_args(["resolve", str(run), "-i"]))

    assert rc == 0
    captured = capsys.readouterr()
    assert "has not changed" in captured.err
    assert "c-0001@1 accepted-risk (location-unchanged)" in captured.out
    assert "gate clear" in captured.out

    resolutions = [r for r in ledger.records() if isinstance(r, Resolution)]
    assert len(resolutions) == 1
    assert resolutions[0].disposition == "accepted-risk"


def test_resolve_interactive_refuses_fixed_on_unverifiable_and_never_records_refused(
    tmp_path, monkeypatch, capsys
):
    claim = _claim("c-0001@1", "high", location="auth.py:2")
    run, ledger = _make_run(tmp_path, [claim], states={claim.id: "settled-upheld"})
    _patch_tty(
        monkeypatch,
        [
            "1",  # select claim 1
            "1",  # fixed -> unverifiable (no snapshot) -> refused!
            "auth.py:2",
            "b",  # back to claim picker
            "q",  # quit without recording
        ],
    )

    rc = cmd_resolve(build_parser().parse_args(["resolve", str(run), "-i"]))

    assert rc == 1
    captured = capsys.readouterr()
    assert "accepted-risk" in captured.err
    assert [r for r in ledger.records() if isinstance(r, Resolution)] == []


def test_resolve_interactive_multi_claim_clears_gate_and_stopping_early_exits_1(
    tmp_path, monkeypatch, capsys
):
    c1 = _claim("c-0001@1", "critical", location="auth.py:1")
    c2 = _claim("c-0002@1", "medium", location="other.py:2")
    run, ledger = _make_run(
        tmp_path,
        [c2, c1],
        states={c1.id: "settled-upheld", c2.id: "settled-upheld"},
    )

    # First session: resolve only c-0001@1 (highest severity -> index 1), then stop early.
    _patch_tty(
        monkeypatch,
        [
            "1",  # c-0001@1
            "2",  # rejected
            "auth.py:1",
            "y",  # confirm
            "n",  # Resolve another claim? -> stop early
        ],
    )
    rc1 = cmd_resolve(build_parser().parse_args(["resolve", str(run), "-i"]))
    assert rc1 == 1
    out1 = capsys.readouterr().out
    assert "c-0001@1 rejected (unverifiable)" in out1
    assert "gate clear" not in out1
    assert len([r for r in ledger.records() if isinstance(r, Resolution)]) == 1

    # Second session: remaining claim c-0002@1 clears the gate.
    _patch_tty(
        monkeypatch,
        [
            "1",  # only c-0002@1 remains
            "3",  # accepted-risk
            "other.py:2",
            "y",
        ],
    )
    rc2 = cmd_resolve(build_parser().parse_args(["resolve", str(run), "-i"]))
    assert rc2 == 0
    out2 = capsys.readouterr().out
    assert "c-0002@1 accepted-risk (unverifiable)" in out2
    assert "gate clear" in out2
    assert len([r for r in ledger.records() if isinstance(r, Resolution)]) == 2


def test_resolve_interactive_clears_multiple_claims_in_single_session(
    tmp_path, monkeypatch, capsys
):
    c1 = _claim("c-0001@1", "critical", location="auth.py:1")
    c2 = _claim("c-0002@1", "low", location="other.py:2")
    run, ledger = _make_run(
        tmp_path,
        [c2, c1],
        states={c1.id: "settled-upheld", c2.id: "settled-upheld"},
    )
    _patch_tty(
        monkeypatch,
        [
            "1",  # c-0001@1
            "rejected",
            "auth.py:1",
            "y",
            "",  # Resolve another claim? [Y/n] -> default Yes
            "1",  # c-0002@1
            "accepted-risk",
            "other.py:2",
            "yes",
        ],
    )

    rc = cmd_resolve(build_parser().parse_args(["resolve", str(run), "-i"]))

    assert rc == 0
    out = capsys.readouterr().out
    assert "c-0001@1 rejected (unverifiable)" in out
    assert "c-0002@1 accepted-risk (unverifiable)" in out
    assert "gate clear" in out
    assert len([r for r in ledger.records() if isinstance(r, Resolution)]) == 2


def test_resolve_interactive_reprompts_back_cancel_and_eof(tmp_path, monkeypatch, capsys):
    claim = _claim("c-0001@1", "high", location="auth.py:2")
    run, ledger = _make_run(tmp_path, [claim], states={claim.id: "settled-upheld"})
    _patch_tty(
        monkeypatch,
        [
            "99",  # out of range -> re-prompt
            "abc",  # non-number -> re-prompt
            "1",  # valid claim
            "nope",  # invalid disposition -> re-prompt
            "2",  # rejected
            "just prose no path",  # invalid location -> re-prompt
            "b",  # back to disposition
            "b",  # back to claim picker
            "1",  # pick claim 1 again
            "rejected",
            "auth.py:2",
            "maybe",  # invalid confirm -> re-prompt
            "",  # default N -> do not record
            EOFError(),  # EOF on next claim prompt -> clean exit 1
        ],
    )

    rc = cmd_resolve(build_parser().parse_args(["resolve", str(run), "-i"]))

    assert rc == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert [r for r in ledger.records() if isinstance(r, Resolution)] == []


def test_resolve_interactive_sanitizes_adversarial_control_chars(tmp_path, monkeypatch, capsys):
    hostile = "bad\x1b]8;;https://evil.test\x07LINK\x1b]8;;\x07\u202eflip\x00\nsecond-line"
    claim = replace(
        _claim("c-0001@1", "high"),
        claim=hostile,
        location=hostile,
        evidence=hostile,
    )
    run, _ = _make_run(tmp_path, [claim], states={claim.id: "settled-upheld"})
    _patch_tty(monkeypatch, ["q"])

    rc = cmd_resolve(build_parser().parse_args(["resolve", str(run), "-i"]))

    assert rc == 1
    captured = capsys.readouterr()
    combined = captured.out + captured.err
    assert "1) c-0001@1 [high]" in captured.err
    assert "\x1b" not in combined
    assert "\u202e" not in combined
    assert "\x00" not in combined
    # Claim text stays on one line (embedded newline was sanitized)
    claim_line = next(line for line in captured.err.splitlines() if "1) c-0001@1 [high]" in line)
    assert "second-line" in claim_line


def test_resolve_interactive_handles_keyboard_interrupt_without_writing(tmp_path, monkeypatch):
    claim = _claim("c-0001@1", "high", location="auth.py:2")
    run, ledger = _make_run(tmp_path, [claim], states={claim.id: "settled-upheld"})
    _patch_tty(
        monkeypatch,
        [
            "1",
            "rejected",
            "auth.py:2",
            KeyboardInterrupt(),
        ],
    )

    rc = cmd_resolve(build_parser().parse_args(["resolve", str(run), "-i"]))

    assert rc == 1
    assert [r for r in ledger.records() if isinstance(r, Resolution)] == []


def test_resolve_interactive_does_not_hold_lock_while_prompting(tmp_path, monkeypatch):
    from afriend.commands import resolve as resolve_module, resolve_picker

    claim = _claim("c-0001@1", "high", location="auth.py:2")
    run, _ = _make_run(tmp_path, [claim], states={claim.id: "settled-upheld"})
    lock_events: list[str] = []

    orig_lock = resolve_module.RunStore.lock
    orig_release = resolve_module.RunStore.release_lock

    def tracked_lock(self):
        lock_events.append("lock")
        return orig_lock(self)

    def tracked_release(self):
        lock_events.append("release")
        return orig_release(self)

    monkeypatch.setattr(resolve_module.RunStore, "lock", tracked_lock)
    monkeypatch.setattr(resolve_module.RunStore, "release_lock", tracked_release)

    answers = iter(["1", "rejected", "auth.py:2", "y"])

    def spy_input(_prompt: str = "") -> str:
        # Must never be holding the store lock while awaiting human TTY input.
        assert lock_events == []
        return next(answers)

    monkeypatch.setattr(resolve_picker, "_is_interactive_tty", lambda: True)
    monkeypatch.setattr(resolve_picker, "_read_input", spy_input)

    assert cmd_resolve(build_parser().parse_args(["resolve", str(run), "-i"])) == 0
    assert lock_events == ["lock", "release"]
