"""Targeted regression tests for orchestration, state machine, locking, and layering fixes."""

import argparse
import concurrent.futures
import errno
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

from afriend import (
    events as events_mod,
    ledger as ledger_mod,
    resolutions,
    reviewcompleteness,
    rounds as rounds_mod,
)
from afriend.adapters import Capability, FriendSpec
from afriend.authority import ExternalToolPolicy
from afriend.ceilings import Budget
from afriend.cliargs import build_parser
from afriend.commands import (
    crossexam as crossexam_mod,
    environment,
    haltstate,
    resolve as resolve_mod,
    resume as resume_mod,
    run as run_mod,
    runmeta_checkpoint,
    runmeta_outcome,
)
from afriend.commands.crossexam import CrossexamOutcome, run_rounds
from afriend.errors import UsageError
from afriend.events import EventRecord, EventWriter
from afriend.judgebatch import recover_judging_batch
from afriend.ledger import Alias, Claim, Ledger, Verdict
from afriend.normalize import NormalizeResult
from afriend.orchestrator import NeedsOrchestrator, write_extract_request, write_request
from afriend.outcomes import StopReason
from afriend.reviewstate import ReviewState
from afriend.rounds import persist_result
from afriend.runmeta_contract import normalize_friend_rows
from afriend.runstore import RunLocked, RunStore
from afriend.spawn import SpawnResult


def _spec(
    name: str = "first-ops-0",
    lens: str = "ops",
    *,
    scope: str = "doc",
    independent: bool = True,
    host_self_review: bool = False,
) -> FriendSpec:
    return FriendSpec(
        name=name,
        cli="fake",
        lens=lens,
        model=None,
        effort=None,
        scope=scope,
        timeout=30,
        independent=independent,
        host_self_review=host_self_review,
    )


def _claim(
    cid: str = "c-0001@1", *, origin: list[str] | None = None, advisory: bool = False
) -> Claim:
    return Claim(
        id=cid,
        supersedes=None,
        origin=origin if origin is not None else ["other/ops"],
        lens="ops",
        round=1,
        advisory=advisory,
        severity="high",
        claim=f"issue {cid}",
        location="src/a.py:1",
        evidence="src/a.py:1",
        failure_scenario="bad thing happens",
        suggested_fix="fix it",
    )


def _vote(claim_id: str, verdict: str = "upheld", amended: str | None = None) -> dict[str, object]:
    return {
        "claim_id": claim_id,
        "verdict": verdict,
        "confidence": "high",
        "evidence_assessment": "confirmed",
        "reasoning": f"{verdict} {claim_id}",
        "counter_evidence": None,
        "amended_claim": amended,
    }


def _ok_spawn(votes: list[dict[str, object]]) -> SpawnResult:
    return SpawnResult(
        argv=["fake"],
        exit_code=0,
        stdout=json.dumps({"verdicts": votes}),
        stderr="",
        duration_s=0.1,
        timed_out=False,
        result=NormalizeResult({"verdicts": votes}, [], True),
        failure_reason=None,
        orphans_suspected=False,
    )


def _failed_spawn(
    reason: str = "exit 1", *, stderr: str = "", provider_error: str | None = None
) -> SpawnResult:
    return SpawnResult(
        argv=["fake"],
        exit_code=1,
        stdout="raw output",
        stderr=stderr,
        duration_s=0.1,
        timed_out=False,
        result=NormalizeResult(None, [reason], False),
        failure_reason=reason,
        orphans_suspected=False,
        provider_error=provider_error,
    )


# --- 1. Judging crash recovery for failed judges, omissions, downgrades -----


def test_failed_v1_judge_audit_recovers_without_bricking_resume(monkeypatch, tmp_path):
    first = _spec("first-ops-0", "first")
    second = _spec("second-ops-0", "second")
    claim = _claim()
    store = RunStore(tmp_path, "run-failed-v1-recover")
    store.ledger.append(claim)
    artifact = tmp_path / "artifact.md"
    artifact.write_text("# artifact\n", encoding="utf-8")

    # Round 2 attempt 1: `first` fails (writes v1 audit), `second` succeeds (writes v2 audit),
    # then crashes during ledger append before verdicts reach claims.jsonl.
    def dispatch_once(specs, *_args, **_kwargs):
        return rounds_mod.DispatchRoundOutcome(
            [
                (
                    first,
                    Capability(False, True, "none"),
                    _failed_spawn("exit 1"),
                    ExternalToolPolicy.DENY,
                ),
                (
                    second,
                    Capability(False, True, "none"),
                    _ok_spawn([_vote(claim.id)]),
                    ExternalToolPolicy.DENY,
                ),
            ]
        )

    monkeypatch.setattr(crossexam_mod, "dispatch_round", dispatch_once)
    original_append = store.ledger.append

    def crash_on_verdict(record):
        if isinstance(record, Verdict):
            raise RuntimeError("crash mid-append")
        original_append(record)

    monkeypatch.setattr(store.ledger, "append", crash_on_verdict)
    with pytest.raises(RuntimeError, match="crash mid-append"):
        run_rounds(
            [first, second],
            [claim],
            store,
            ReviewState.replay(store.ledger.records()),
            {},
            None,
            tmp_path / "schema.json",
            artifact,
            artifact.read_text(),
            None,
            None,
            threading.Event(),
            Budget(max_calls=10, started=0.0),
            2,
            now=lambda: 0.0,
        )

    assert json.loads(store.friend_audit_path(2, first.name).read_text())["version"] == 1
    assert json.loads(store.friend_audit_path(2, second.name).read_text())["version"] == 2

    # Resume: neither judge is redispatched; failed v1 audit recovers cleanly!
    monkeypatch.setattr(store.ledger, "append", original_append)
    monkeypatch.setattr(
        crossexam_mod,
        "dispatch_round",
        lambda *_args, **_kwargs: pytest.fail("recovered round should not redispatch"),
    )
    outcome = run_rounds(
        [first, second],
        [claim],
        store,
        ReviewState.replay(store.ledger.records()),
        {},
        None,
        tmp_path / "schema.json",
        artifact,
        artifact.read_text(),
        None,
        None,
        threading.Event(),
        Budget(max_calls=10, started=0.0),
        2,
        now=lambda: 0.0,
    )

    assert outcome.incomplete is True
    assert [row["name"] for row in outcome.friends_meta] == [first.name, second.name]
    assert outcome.friends_meta[0]["status"].startswith("failed: ")
    assert len(store.ledger.verdicts_for(claim.id)) == 1


def test_failed_v1_judge_audit_refuses_tampered_prompt_and_forged_verdicts(tmp_path):
    spec = _spec("first-ops-0", "first")
    claim = _claim()
    store = RunStore(tmp_path, "run-failed-v1-tamper")
    store.write_sensitive(store.friend_prompt_path(2, spec.name), "original prompt")
    persist_result(
        store,
        2,
        spec,
        Capability(False, True, "none"),
        _failed_spawn("exit 1"),
        "fake",
        ExternalToolPolicy.DENY,
    )

    with pytest.raises(UsageError, match="prompt disagrees"):
        recover_judging_batch(store, 2, spec, [claim.id], "different prompt", adapter=None)

    recovered = recover_judging_batch(store, 2, spec, [claim.id], "original prompt", adapter=None)
    assert recovered is not None
    assert recovered.verdicts == ()
    assert recovered.omitted_claim_ids == (claim.id,)


def test_recovered_v2_batch_with_omissions_marks_incomplete_and_flushes_downgrades(
    monkeypatch, tmp_path
):
    spec = _spec("first-missinglens-0", "nonexistent_lens_xyz")
    c1 = _claim("c-0001@1")
    c2 = _claim("c-0002@1")
    store = RunStore(tmp_path, "run-v2-omissions")
    store.ledger.append(c1)
    store.ledger.append(c2)
    artifact = tmp_path / "artifact.md"
    artifact.write_text("# artifact\n", encoding="utf-8")

    # Live run: judge returns verdict only for c1 (omitting c2), persists v2 batch,
    # then crashes before ledger append.
    monkeypatch.setattr(
        crossexam_mod,
        "dispatch_round",
        lambda specs, *_args, **_kwargs: rounds_mod.DispatchRoundOutcome(
            [
                (
                    specs[0],
                    Capability(False, True, "none"),
                    _ok_spawn([_vote(c1.id)]),
                    ExternalToolPolicy.DENY,
                )
            ]
        ),
    )
    original_append = store.ledger.append

    def crash_on_verdict(record):
        if isinstance(record, Verdict):
            raise RuntimeError("crash before append")
        original_append(record)

    monkeypatch.setattr(store.ledger, "append", crash_on_verdict)
    with pytest.raises(RuntimeError, match="crash before append"):
        run_rounds(
            [spec],
            [c1, c2],
            store,
            ReviewState.replay(store.ledger.records()),
            {},
            None,
            tmp_path / "schema.json",
            artifact,
            artifact.read_text(),
            None,
            None,
            threading.Event(),
            Budget(max_calls=10, started=0.0),
            2,
            now=lambda: 0.0,
        )

    monkeypatch.setattr(store.ledger, "append", original_append)
    monkeypatch.setattr(
        crossexam_mod,
        "dispatch_round",
        lambda *_args, **_kwargs: pytest.fail("should recover without redispatch"),
    )
    outcome = run_rounds(
        [spec],
        [c1, c2],
        store,
        ReviewState.replay(store.ledger.records()),
        {},
        None,
        tmp_path / "schema.json",
        artifact,
        artifact.read_text(),
        None,
        None,
        threading.Event(),
        Budget(max_calls=10, started=0.0),
        2,
        now=lambda: 0.0,
    )

    assert outcome.incomplete is True
    assert any("no lens file found" in note for note in outcome.downgrades)


# --- 2. Resolutions: POSIX relpath, bare filename precedence, commit validation


@pytest.mark.git
def test_verify_location_prefers_repo_root_file_over_nested_artifact_basename(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "T"], cwd=repo, check=True)
    (repo / "README.md").write_text("root-before\n", encoding="utf-8")
    (repo / "docs").mkdir()
    (repo / "docs" / "README.md").write_text("artifact-v1\n", encoding="utf-8")
    (repo / "docs" / "only-nested.md").write_text("nested-v1\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(
        ["git", "-c", "commit.gpgsign=false", "commit", "-q", "-m", "init"], cwd=repo, check=True
    )
    sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True, check=True
    ).stdout.strip()

    frozen_readme = tmp_path / "frozen-readme.md"
    frozen_readme.write_text("artifact-v1\n", encoding="utf-8")
    (repo / "README.md").write_text("root-after\n", encoding="utf-8")

    # Root README.md changed while docs/README.md did not -> must check root README.md.
    assert (
        resolutions.verify_location(
            resolutions.Location("README.md"),
            repo,
            sha,
            frozen_artifact=frozen_readme,
            artifact_path=repo / "docs" / "README.md",
        )
        == resolutions.LOCATION_CHANGED
    )

    # When no root file exists, bare filename still falls back to nested artifact.
    frozen_nested = tmp_path / "frozen-nested.md"
    frozen_nested.write_text("nested-v1\n", encoding="utf-8")
    (repo / "docs" / "only-nested.md").write_text("nested-v2\n", encoding="utf-8")
    assert (
        resolutions.verify_location(
            resolutions.Location("only-nested.md"),
            repo,
            sha,
            frozen_artifact=frozen_nested,
            artifact_path=repo / "docs" / "only-nested.md",
        )
        == resolutions.LOCATION_CHANGED
    )


def test_verify_location_passes_posix_relpath_to_git_show(monkeypatch, tmp_path):
    repo = tmp_path / "repo"
    (repo / "sub").mkdir(parents=True)
    (repo / "sub" / "auth.py").write_text("after\n", encoding="utf-8")
    seen_relpaths: list[str] = []

    def fake_git_show(_repo, _sha, relpath):
        seen_relpaths.append(relpath)
        return "before\n"

    monkeypatch.setattr(resolutions, "_git_show", fake_git_show)
    verified = resolutions.verify_location(
        resolutions.Location("sub/auth.py"),
        repo,
        "a" * 40,
    )
    assert verified == resolutions.LOCATION_CHANGED
    assert seen_relpaths == ["sub/auth.py"]


@pytest.mark.parametrize("bad_commit", ["--upload-pack=evil", "not-a-sha", 12345, ""])
def test_resolve_rejects_malformed_snapshot_commit(tmp_path, bad_commit):
    run = tmp_path / "run-bad-commit"
    run.mkdir()
    (run / "run.json").write_text(
        json.dumps({"snapshot": {"repo_root": str(tmp_path), "commit": bad_commit}}),
        encoding="utf-8",
    )
    ledger = Ledger(run / "claims.jsonl")
    ledger.append(_claim("c-0001@1"))
    args = argparse.Namespace(
        run_id=str(run),
        out=None,
        list=False,
        next=False,
        claim="c-0001@1",
        disposition="accepted-risk",
        evidence="src/a.py:1",
        author="tester",
    )
    with pytest.raises(UsageError, match=r"snapshot\.commit"):
        resolve_mod.cmd_resolve(args)


# --- 3. Provider-error status validation & reviewcompleteness ---------------


def test_provider_error_status_validates_with_stderr_underscores_and_long_reason(tmp_path):
    spec = _spec("codex_with_underscore-0", "ops")
    store = RunStore(tmp_path, "run-provider-status")
    long_reason = "exit 1: " + "failure_detail_" * 30
    row = persist_result(
        store,
        1,
        spec,
        Capability(False, True, "none"),
        _failed_spawn(
            long_reason,
            stderr="Reading prompt from stdin...",
            provider_error="usage limit exceeded for account",
        ),
        "exec",
        ExternalToolPolicy.DENY,
    )

    assert " (provider: " in row["status"]
    assert row["status"].endswith("round-1/codex_with_underscore-0.raw)")

    # Validates with diagnostics + diagnostics_path present
    normalized = normalize_friend_rows([row], {spec.name})
    assert normalized[0]["status"] == row["status"]

    # Also validates when diagnostics fields are stripped
    stripped = {k: v for k, v in row.items() if k not in {"diagnostics", "diagnostics_path"}}
    normalized_stripped = normalize_friend_rows([stripped], {spec.name})
    assert normalized_stripped[0]["status"] == row["status"]

    # Tampered provider file reference is still refused
    tampered = dict(row)
    tampered["status"] = "failed: exit 1 (provider: quota; full text in /etc/passwd)"
    with pytest.raises(UsageError, match="provider diagnostic reference is malformed"):
        normalize_friend_rows([tampered], {spec.name})

    # reviewcompleteness strips (provider: ...) cleanly
    did_answer, summary = reviewcompleteness._terminal_status(row["status"]) or (True, None)
    assert did_answer is False
    assert summary is not None
    assert "(provider:" not in summary


# --- 4. Lock-free signal handling & worktree cleanup ------------------------


def test_abort_handler_does_not_call_pool_shutdown():
    abort_event = threading.Event()
    abort_signum: dict[str, int | None] = {"value": None}
    shutdown_called: list[bool] = []

    class SpyPool:
        def shutdown(self, *args, **kwargs):
            shutdown_called.append(True)

    active_pool: list[concurrent.futures.ThreadPoolExecutor | None] = [SpyPool()]  # type: ignore[list-item]
    installed = environment.install_abort_handlers(abort_event, abort_signum, active_pool)
    try:
        import signal

        handler = signal.getsignal(signal.SIGTERM)
        assert callable(handler)
        handler(int(signal.SIGTERM), None)
    finally:
        for sig, prev in installed.items():
            signal.signal(sig, prev)

    assert abort_event.is_set()
    assert abort_signum["value"] == int(signal.SIGTERM)
    assert shutdown_called == []


def test_dispatch_round_cancels_queued_futures_without_cancelled_error(monkeypatch, tmp_path):
    specs = [_spec(f"friend-{i}-0", f"lens{i}") for i in range(3)]
    store = RunStore(tmp_path, "run-abort-cancel")
    artifact = tmp_path / "artifact.md"
    artifact.write_text("# spec\n", encoding="utf-8")
    prompt_for = {
        spec.name: store.write_sensitive(store.friend_prompt_path(1, spec.name), "prompt")
        for spec in specs
    }
    abort_event = threading.Event()

    def fake_dispatch(
        spec, cwd, registry, fake_cmd, prompt_path, schema_file, abort, *args, **kwargs
    ):
        # First worker triggers abort while other futures are queued.
        abort.set()
        time.sleep(0.05)
        return (
            spec,
            Capability(False, True, "none"),
            _failed_spawn("aborted"),
            ExternalToolPolicy.DENY,
        )

    monkeypatch.setattr(rounds_mod, "_dispatch", fake_dispatch)
    outcome = rounds_mod.dispatch_round(
        specs,
        1,
        prompt_for,
        store,
        {},
        None,
        tmp_path / "schema.json",
        artifact,
        None,
        None,
        abort_event,
        max_concurrency=1,
    )

    assert outcome.error is None
    assert len(outcome.results) == 1


def test_dispatch_round_worktree_cleanup_continues_after_oserror(monkeypatch, tmp_path):
    specs = [_spec("a-ops-0", "a", scope="repo"), _spec("b-ops-0", "b", scope="repo")]
    store = RunStore(tmp_path, "run-worktree-cleanup")
    artifact = tmp_path / "artifact.md"
    artifact.write_text("# spec\n", encoding="utf-8")
    prompt_for = {
        spec.name: store.write_sensitive(store.friend_prompt_path(1, spec.name), "prompt")
        for spec in specs
    }
    removed: list[str] = []

    monkeypatch.setattr(
        rounds_mod.isolation,
        "add_worktree",
        lambda _r, _s, dest, **_kw: dest.mkdir(parents=True, exist_ok=True) or dest,
    )

    def flaky_remove(_repo, dest, **_kw):
        removed.append(dest.name)
        if dest.name == "a-ops-0":
            raise OSError("busy worktree")

    monkeypatch.setattr(rounds_mod.isolation, "remove_worktree", flaky_remove)
    monkeypatch.setattr(
        rounds_mod,
        "_dispatch",
        lambda spec, *_args, **_kwargs: (
            spec,
            Capability(False, True, "none"),
            _ok_spawn([]),
            ExternalToolPolicy.DENY,
        ),
    )

    outcome = rounds_mod.dispatch_round(
        specs,
        1,
        prompt_for,
        store,
        {},
        None,
        tmp_path / "schema.json",
        artifact,
        tmp_path,
        "a" * 40,
        threading.Event(),
    )
    assert len(outcome.results) == 2
    assert removed == ["a-ops-0", "b-ops-0"]


def test_worktree_teardown_is_not_cut_to_the_friends_spent_budget(monkeypatch, tmp_path):
    """A round's friend budget can be seconds once the wall clock is nearly
    spent; teardown must still get git's full per-call default."""
    import dataclasses

    specs = [dataclasses.replace(_spec("a-ops-0", "a", scope="repo"), timeout=2)]
    store = RunStore(tmp_path, "run-worktree-teardown")
    artifact = tmp_path / "artifact.md"
    artifact.write_text("# spec\n", encoding="utf-8")
    prompt_for = {
        spec.name: store.write_sensitive(store.friend_prompt_path(1, spec.name), "prompt")
        for spec in specs
    }
    add_timeouts: list[float] = []
    remove_kwargs: list[dict[str, object]] = []

    def fake_add(_repo, _sha, dest, **kw):
        add_timeouts.append(kw["timeout_s"])
        dest.mkdir(parents=True, exist_ok=True)
        return dest

    monkeypatch.setattr(rounds_mod.isolation, "add_worktree", fake_add)
    monkeypatch.setattr(
        rounds_mod.isolation, "remove_worktree", lambda _r, _d, **kw: remove_kwargs.append(kw)
    )
    monkeypatch.setattr(
        rounds_mod,
        "_dispatch",
        lambda spec, *_args, **_kwargs: (
            spec,
            Capability(False, True, "none"),
            _ok_spawn([]),
            ExternalToolPolicy.DENY,
        ),
    )

    rounds_mod.dispatch_round(
        specs, 1, prompt_for, store, {}, None, tmp_path / "schema.json", artifact,
        tmp_path, "a" * 40, threading.Event(),
    )  # fmt: skip
    assert add_timeouts and add_timeouts[0] <= 2
    assert remove_kwargs == [{}]


# --- 5. Contradictory unresolved outcome ------------------------------------


def test_build_terminal_outcome_excludes_advisory_and_unjudgeable_claims():
    advisory = _claim("c-0001@1", origin=["fake/a"], advisory=True)
    coauthored = _claim("c-0002@1", origin=["fake/a", "fake/b"], advisory=False)
    cross = CrossexamOutcome(
        states={advisory.id: "unproven", coauthored.id: "unproven"},
        rounds_run=2,
        incomplete=False,
    )
    budget = Budget(max_calls=10, started=0.0)
    common = dict(
        cross=cross,
        loop_exhausted=False,
        budget=budget,
        any_success=True,
        auth_abort=None,
        abort_signum=None,
        runtime_error=None,
        require_friends=None,
        succeeded_friends=2,
        started_at="2026-08-31T00:00:00Z",
        finished_at="2026-08-31T00:00:01Z",
        active_elapsed_s=1.0,
        iterations_run=1,
        rounds_reached=2,
        streak=2,
        repeat_tracker={},
        roster=["fake/a", "fake/b"],
    )

    # Loop converged: must NOT contradict with stop_reason="incomplete"!
    loop_outcome, _ = runmeta_outcome.build_terminal_outcome(
        mode="loop",
        loop_converged=True,
        blocking_ids=[],
        claims=[advisory, coauthored],
        **common,
    )
    assert loop_outcome.converged is True
    assert loop_outcome.stop_reason == StopReason.COMPLETED
    assert loop_outcome.exit_code == 0

    # Gate with only advisory claim: gate must be clear!
    gate_advisory_cross = CrossexamOutcome(states={advisory.id: "unproven"}, rounds_run=2)
    gate_clear, _ = runmeta_outcome.build_terminal_outcome(
        **{
            **common,
            "mode": "gate",
            "cross": gate_advisory_cross,
            "loop_converged": False,
            "blocking_ids": [],
            "claims": [advisory],
        }
    )
    assert gate_clear.stop_reason == StopReason.COMPLETED
    assert gate_clear.gate_decision == "clear"
    assert gate_clear.exit_code == 0

    # Gate with co-authored non-advisory claim: blocks cleanly as gate-blocked!
    gate_blocked, _ = runmeta_outcome.build_terminal_outcome(
        mode="gate",
        loop_converged=False,
        blocking_ids=[coauthored.id],
        claims=[advisory, coauthored],
        **common,
    )
    assert gate_blocked.stop_reason == StopReason.GATE_BLOCKED
    assert gate_blocked.gate_decision == "blocked"
    assert gate_blocked.exit_code == 1


# --- 6. Locking, TOCTOU, Ledger/Events durability, atomic halt pairs --------


def test_runstore_lock_preserves_holder_pid_on_contention(tmp_path):
    holder = RunStore(tmp_path, "run-lock-pid")
    holder.lock()
    try:
        contender = RunStore(tmp_path, "run-lock-pid", resume=True)
        with pytest.raises(RunLocked):
            contender.lock()
    finally:
        holder.release_lock()
    # Read after releasing so Windows mandatory byte-range locking on byte 0
    # permits opening `.lock`; contending lock must never have truncated it.
    pid_text = (holder.run_dir / ".lock").read_text(encoding="utf-8")
    assert pid_text.strip() == str(os.getpid())


def test_resolve_locks_ledger_and_refuses_symlinks_and_escapes(tmp_path):
    runs_root = tmp_path / "runs"
    runs_root.mkdir()
    store = RunStore(runs_root, "run-resolve-lock")
    store.write_run_json({"claim_states": {"c-0001@1": "settled-upheld"}})
    store.ledger.append(_claim("c-0001@1"))

    # Contention while run is locked -> RunLocked
    store.lock()
    try:
        args = argparse.Namespace(
            run_id="run-resolve-lock",
            out=str(runs_root),
            list=False,
            next=False,
            claim="c-0001@1",
            disposition="accepted-risk",
            evidence="src/a.py:1",
            author="tester",
        )
        with pytest.raises(RunLocked):
            resolve_mod.cmd_resolve(args)
    finally:
        store.release_lock()

    # Once unlocked, resolve succeeds AND releases its lock afterwards.
    assert resolve_mod.cmd_resolve(args) == 0
    store.lock()
    store.release_lock()

    # Symlinked run dir is refused.
    link = runs_root / "run-link"
    link.symlink_to(store.run_dir, target_is_directory=True)
    with pytest.raises(UsageError, match="cannot use run directory"):
        resolve_mod._find_run("run-link", str(runs_root))

    # Out-of-root path is refused when --out is given.
    outside = tmp_path / "outside"
    outside.mkdir()
    with pytest.raises(UsageError, match="outside the run root"):
        resolve_mod._find_run(str(outside), str(runs_root))


def test_ledger_and_events_suppress_sync_directory_oserror(monkeypatch, tmp_path):
    store = RunStore(tmp_path, "run-sync-oserror")
    monkeypatch.setattr(
        ledger_mod,
        "secure_sync_directory",
        lambda *_a, **_k: (_ for _ in ()).throw(OSError(errno.EINVAL, "no dir fsync")),
    )
    monkeypatch.setattr(
        events_mod,
        "secure_sync_directory",
        lambda *_a, **_k: (_ for _ in ()).throw(OSError(errno.EINVAL, "no dir fsync")),
    )

    record_to_dict_calls = 0
    real_record_to_dict = ledger_mod.record_to_dict

    def spy_record_to_dict(record):
        nonlocal record_to_dict_calls
        record_to_dict_calls += 1
        return real_record_to_dict(record)

    monkeypatch.setattr(ledger_mod, "record_to_dict", spy_record_to_dict)
    store.ledger.append(_claim("c-0001@1"))
    assert record_to_dict_calls == 1

    writer = EventWriter(store.events_path(), store.root, store.run_id)
    writer.append(
        EventRecord.create(
            "round_finished",
            {"round": 1, "status": "completed"},
            run_id=store.run_id,
        )
    )
    assert len(list(store.ledger.records())) == 1


def test_write_halt_commits_report_and_run_json_as_rollback_safe_pair(monkeypatch, tmp_path):
    store = RunStore(tmp_path, "run-halt-atomic")
    store.write_run_json({"lifecycle_state": "waiting-for-orchestrator", "prior": True})
    store.write_report("# prior report\n")
    real_replace = run_mod.RunStore.write_run_artifacts

    # Fail replacing run.json while allowing report.md replace -> prior report must roll back.
    from afriend import runstore as runstore_mod

    orig_secure_replace = runstore_mod.secure_replace

    def fail_on_run_json(source, target, *, root):
        if Path(target).name == "run.json":
            raise OSError("disk full on run.json")
        return orig_secure_replace(source, target, root=root)

    monkeypatch.setattr(runstore_mod, "secure_replace", fail_on_run_json)
    with pytest.raises(OSError, match=r"disk full on run\.json"):
        haltstate.write_halt(
            argparse.Namespace(mode="report", require_friends=None),
            store,
            {
                "artifact": "spec.md",
                "mode": "report",
                "preset": "inherit",
                "friends": [],
                "downgrades": [],
            },
            ReviewState(),
            iteration=1,
            streak=0,
            carry_over=None,
        )

    assert (store.run_dir / "report.md").read_text(encoding="utf-8") == "# prior report\n"
    assert json.loads((store.run_dir / "run.json").read_text(encoding="utf-8"))["prior"] is True
    _ = real_replace


# --- 7. State machine bugs --------------------------------------------------


def test_successor_id_uses_full_review_claims_by_id(tmp_path):
    store = RunStore(tmp_path, "run-successor-taken")
    c1 = _claim("c-0001@1", origin=["other/ops"])
    c2_existing = Claim(**{**c1.__dict__, "id": "c-0001@2", "supersedes": c1.id, "round": 1})
    review = ReviewState()
    for c in (c1, c2_existing):
        store.ledger.append(c)
        review.apply(c)
    # Alias c-0001@2 away so it is in review.claims_by_id but NOT in outcome.claims
    alias = Alias(c1.id, c2_existing.id, 1, "exact", "aliased")
    store.ledger.append(alias)
    review.apply(alias)

    spec_a = _spec("a-ops-0", "a")
    spec_b = _spec("b-ops-0", "b")
    v_a = Verdict(
        c1.id, "fake/a", 2, "amended", "high", "confirmed", "rewrite", None, "new wording"
    )
    v_b = Verdict(
        c1.id, "fake/b", 2, "amended", "high", "confirmed", "rewrite", None, "new wording"
    )
    outcome = CrossexamOutcome(claims=[c1], verdicts=[v_a, v_b], states={c1.id: "contested"})

    crossexam_mod._settle_round(
        outcome, [c1], [spec_a, spec_b], store, review, 2, 3, {}, final_block=True
    )
    assert "c-0001@3" in review.claims_by_id
    assert any(c.id == "c-0001@3" for c in outcome.claims)


def test_checkpoint_validates_resume_iteration_against_mode_and_max_loop_iterations():
    base = {
        "spent_calls": 1,
        "attempted_calls": 1,
        "iterations_run": 2,
        "rounds_run": 2,
        "dry_streak": 0,
        "resume_iteration": 2,
        "successful_friend_ids": [],
        "succeeded_friends": 0,
        "friends": [],
    }
    with pytest.raises(UsageError, match="must be 1 for non-loop modes"):
        runmeta_checkpoint._normalized_checkpoint(
            base,
            roster_names={"a"},
            roster_roles={"a": (True, False)},
            max_calls=10,
            max_rounds=2,
            require_friends=None,
            mode="crossexam",
            max_loop_iterations=5,
        )

    with pytest.raises(UsageError, match="exceeds saved max_loop_iterations"):
        runmeta_checkpoint._normalized_checkpoint(
            {**base, "iterations_run": 4, "resume_iteration": 4},
            roster_names={"a"},
            roster_roles={"a": (True, False)},
            max_calls=10,
            max_rounds=2,
            require_friends=None,
            mode="loop",
            max_loop_iterations=3,
        )


def test_oversized_verdict_and_successor_and_resume_records_degrade_cleanly(monkeypatch, tmp_path):
    # 1. Oversized live verdict degrades instead of raising UsageError
    spec = _spec("first-ops-0", "first")
    claim = _claim()
    store = RunStore(tmp_path, "run-oversized-verdict")
    store.ledger.append(claim)
    artifact = tmp_path / "artifact.md"
    artifact.write_text("# spec\n", encoding="utf-8")
    monkeypatch.setattr(
        crossexam_mod,
        "dispatch_round",
        lambda specs, *_a, **_k: rounds_mod.DispatchRoundOutcome(
            [
                (
                    specs[0],
                    Capability(False, True, "none"),
                    _ok_spawn([_vote(claim.id)]),
                    ExternalToolPolicy.DENY,
                )
            ]
        ),
    )
    monkeypatch.setattr(
        store.ledger,
        "rejection_reason",
        lambda record: "too big" if isinstance(record, Verdict) else None,
    )
    outcome = run_rounds(
        [spec],
        [claim],
        store,
        ReviewState.replay(store.ledger.records()),
        {},
        None,
        tmp_path / "schema.json",
        artifact,
        artifact.read_text(),
        None,
        None,
        threading.Event(),
        Budget(max_calls=10, started=0.0),
        2,
        now=lambda: 0.0,
    )
    assert outcome.incomplete is True
    assert any("was dropped" in note for note in outcome.downgrades)
    assert store.ledger.verdicts_for(claim.id) == []

    # 2. Oversized successor degrades cleanly to incomplete instead of raising
    store2 = RunStore(tmp_path, "run-oversized-successor")
    store2.ledger.append(claim)
    review2 = ReviewState.replay(store2.ledger.records())
    v_a = Verdict(claim.id, "fake/a", 2, "amended", "high", "confirmed", "r", None, "new text")
    v_b = Verdict(claim.id, "fake/b", 2, "amended", "high", "confirmed", "r", None, "new text")
    outcome2 = CrossexamOutcome(claims=[claim], verdicts=[v_a, v_b], states={claim.id: "contested"})
    monkeypatch.setattr(
        store2.ledger,
        "rejection_reason",
        lambda record: "too big" if isinstance(record, Claim) and record.supersedes else None,
    )
    crossexam_mod._settle_round(
        outcome2,
        [claim],
        [_spec("a-0", "a"), _spec("b-0", "b")],
        store2,
        review2,
        2,
        3,
        {},
        final_block=True,
    )
    assert outcome2.incomplete is True
    assert outcome2.states[claim.id] == "incomplete"
    assert any("was dropped" in note for note in outcome2.downgrades)

    # 3. Oversized extracted claim during resume degrades cleanly
    store3 = RunStore(tmp_path, "run-oversized-extract")
    round_dir = store3.round_dir(1)
    write_extract_request(round_dir, store3.run_id, 1, [])
    (round_dir / "RESPONSE.json").write_text(
        json.dumps(
            {
                "version": 1,
                "unparseable": [
                    {
                        "friend": "fake/a",
                        "findings": [
                            {
                                "severity": "high",
                                "claim": "oversized finding",
                                "location": "a.py:1",
                                "evidence": "a.py:1",
                                "failure_scenario": "fails",
                                "suggested_fix": "fix",
                            }
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(store3.ledger, "rejection_reason", lambda _r: "too big")
    args = argparse.Namespace(
        mode="report",
        max_rounds=1,
        attributed=False,
        allow_unsandboxed_friend=False,
        _resume_meta={"friends": [], "spent_calls": 0},
    )
    resumed = resume_mod.resume_round_one(
        args,
        store3,
        ReviewState(),
        [],
        {},
        None,
        artifact,
        artifact.read_text(),
        None,
        None,
        threading.Event(),
        Budget(max_calls=10, started=0.0),
        1,
        lambda _p: None,
    )
    assert resumed.claims == []
    assert any("was dropped" in note for note in resumed.downgrades)


def test_extraction_halt_resume_marks_any_success_true(monkeypatch, tmp_path):
    from e2e_helpers import FAKE

    artifact = tmp_path / "spec.md"
    artifact.write_text("# spec\n", encoding="utf-8")
    monkeypatch.setenv("AF_FAKE_FRIEND", f"{sys.executable} {FAKE}")
    monkeypatch.setenv("AF_NO_HTTP_DISCOVERY", "1")
    out = tmp_path / "runs"

    halted_args = build_parser().parse_args(
        [
            "run",
            str(artifact),
            "--mode",
            "report",
            "--friend",
            "fake:offtopic",
            "--merge",
            "orchestrator",
            "--out",
            str(out),
        ]
    )
    with pytest.raises(NeedsOrchestrator):
        run_mod.cmd_run(halted_args)

    run_dir = next(out.iterdir())
    req = json.loads((run_dir / "round-1" / "REQUEST.json").read_text(encoding="utf-8"))
    assert req["question"] == "extract"
    req["unparseable"][0]["findings"] = [
        {
            "severity": "high",
            "claim": "extracted defect",
            "location": "spec.md:1",
            "evidence": "spec.md:1",
            "failure_scenario": "breaks",
            "suggested_fix": "fix",
        }
    ]
    (run_dir / "round-1" / "RESPONSE.json").write_text(json.dumps(req), encoding="utf-8")

    resume_args = build_parser().parse_args(["run", "--resume", run_dir.name, "--out", str(out)])
    assert run_mod.cmd_run(resume_args) == 0
    meta = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    assert meta["stop_reason"] == "completed"
    assert meta["exit_code"] == 0


def test_resume_forwards_custom_now_clock_to_run_rounds(monkeypatch, tmp_path):
    store = RunStore(tmp_path, "run-resume-now")
    claim = _claim()
    store.ledger.append(claim)
    round_dir = store.round_dir(1)
    write_request(round_dir, store.run_id, 1, [claim])
    (round_dir / "RESPONSE.json").write_text(
        json.dumps({"version": 1, "merges": []}), encoding="utf-8"
    )
    artifact = tmp_path / "artifact.md"
    artifact.write_text("# spec\n", encoding="utf-8")

    # Budget started at 0.0 with max_wall_clock_s=10.0, custom clock reports 99.0 -> must exhaust immediately!
    monkeypatch.setattr(
        crossexam_mod,
        "dispatch_round",
        lambda *_a, **_k: pytest.fail("should exhaust wall-clock before dispatch"),
    )
    args = argparse.Namespace(
        mode="crossexam",
        max_rounds=2,
        attributed=False,
        allow_unsandboxed_friend=False,
        _resume_meta={"friends": [], "spent_calls": 0},
    )
    budget = Budget(max_calls=10, max_wall_clock_s=10.0, started=0.0)
    resumed = resume_mod.resume_round_one(
        args,
        store,
        ReviewState.replay(store.ledger.records()),
        [_spec("a-0", "a"), _spec("b-0", "b")],
        {},
        None,
        artifact,
        artifact.read_text(),
        None,
        None,
        threading.Event(),
        budget,
        1,
        lambda _p: None,
        now=lambda: 99.0,
    )
    assert resumed.cross is not None
    assert budget.exhausted_by is not None
    assert "max-wall-clock" in budget.exhausted_by


def test_resume_revalidates_run_json_under_lock(monkeypatch, tmp_path):
    from e2e_helpers import FAKE

    artifact = tmp_path / "spec.md"
    artifact.write_text("# spec\n", encoding="utf-8")
    monkeypatch.setenv("AF_FAKE_FRIEND", f"{sys.executable} {FAKE}")
    monkeypatch.setenv("AF_NO_HTTP_DISCOVERY", "1")
    out = tmp_path / "runs"

    halted_args = build_parser().parse_args(
        [
            "run",
            str(artifact),
            "--mode",
            "report",
            "--friend",
            "fake:good",
            "--merge",
            "orchestrator",
            "--out",
            str(out),
        ]
    )
    with pytest.raises(NeedsOrchestrator):
        run_mod.cmd_run(halted_args)
    run_dir = next(out.iterdir())
    req = json.loads((run_dir / "round-1" / "REQUEST.json").read_text(encoding="utf-8"))
    req["merges"] = []
    (run_dir / "round-1" / "RESPONSE.json").write_text(json.dumps(req), encoding="utf-8")

    # Simulate a concurrent resumer finishing the run right before this resumer acquires lock.
    real_lock = RunStore.lock
    locked_stores: list[RunStore] = []

    def transition_then_lock(self):
        locked_stores.append(self)
        meta_path = self.run_dir / "run.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["lifecycle_state"] = "terminal"
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        return real_lock(self)

    monkeypatch.setattr(RunStore, "lock", transition_then_lock)
    resume_args = build_parser().parse_args(["run", "--resume", run_dir.name, "--out", str(out)])
    with pytest.raises(UsageError, match="lifecycle_state"):
        run_mod.cmd_run(resume_args)

    # Lock must be released in finally even when revalidation fails.
    assert locked_stores and locked_stores[0]._lock_handle is None


# --- 8. No circular imports & no core->commands layer inversion -------------


@pytest.mark.parametrize(
    "import_order",
    [
        "import afriend.rounds, afriend.commands.runmeta_restore, afriend.commands.runmeta",
        "import afriend.commands.runmeta_restore, afriend.commands.runmeta, afriend.commands.checkpoint",
        "import afriend.commands.runmeta, afriend.commands.runmeta_restore, afriend.commands.runmeta_checkpoint",
        "import afriend.commands.checkpoint, afriend.commands.runmeta_schema, afriend.commands.resumevalidation",
    ],
)
def test_no_circular_imports_and_no_rounds_to_commands_inversion(import_order):
    script = (
        f"{import_order}\n"
        "import sys\n"
        "if 'afriend.rounds' in sys.modules and 'afriend.commands.runmeta' not in "
        f"{import_order!r}:\n"
        "    assert not any(m.startswith('afriend.commands') for m in sys.modules)\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=False
    )
    assert proc.returncode == 0, proc.stderr

    # Explicit standalone check that importing afriend.rounds never imports afriend.commands
    standalone = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys, afriend.rounds; "
            "bad = [m for m in sys.modules if m == 'afriend.commands' or m.startswith('afriend.commands.')]; "
            "assert not bad, bad",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert standalone.returncode == 0, standalone.stderr
