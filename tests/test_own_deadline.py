"""A friend CLI that stops itself at the deadline afriend gave it (#21).

omp exited 1 in round 1 of a crossexam run and answered normally in rounds 2
and 3. Its saved stream ended on an assistant turn with stopReason "aborted"
and errorMessage "Deadline exceeded" after 902 s under `--max-time 900s`:
the review simply took longer than its timeout. afriend recorded only
`failed: exit 1`, with an empty stderr, so the cause was invisible.
"""

from __future__ import annotations

from pathlib import Path
import sys

from afriend import dispatch, envelopes, sandbox
from afriend.adapters import FriendSpec, load_adapters
from afriend.normalize import NormalizeResult
from afriend.paths import ADAPTER_DIR
from afriend.spawn import SpawnResult

FIXTURE = Path(__file__).parent / "fixtures" / "omp_deadline_exceeded.ndjson"


def test_omp_reports_its_own_deadline_as_a_provider_error():
    omp = load_adapters(ADAPTER_DIR)["omp"]
    assert omp.envelope is not None

    raw = FIXTURE.read_text(encoding="utf-8")

    assert envelopes.envelope_error(raw, omp.envelope) == "Deadline exceeded"


def test_omp_stopping_at_its_own_max_time_is_dispatched_as_a_timeout(monkeypatch, tmp_path):
    monkeypatch.setattr(dispatch.execresolve, "safe_which", lambda _name: sys.executable)
    monkeypatch.setattr(sandbox, "detect", lambda: None)
    raw = FIXTURE.read_text(encoding="utf-8")
    seen: dict[str, list[str]] = {}

    def deadline(argv, _stdin, timeout_s, *_args, **_kwargs):
        seen["argv"] = argv
        seen["kill_after"] = [str(timeout_s)]
        return SpawnResult(
            argv,
            1,
            raw,
            "",
            902.25,
            False,
            NormalizeResult(None, ["no answer"], False),
            "exit 1",
            False,
            provider_error="Deadline exceeded",
        )

    monkeypatch.setattr(dispatch, "run_process", deadline)
    workdir = tmp_path / "work"
    workdir.mkdir()
    prompt_file = tmp_path / "review.prompt"
    prompt_file.write_text("Review", encoding="utf-8")
    spec = FriendSpec("omp-spec-vs-reality-0", "omp", "spec-vs-reality", None, None, "doc", 900)

    _spec, _cap, outcome, _policy = dispatch._dispatch(
        spec,
        workdir,
        load_adapters(ADAPTER_DIR),
        None,
        prompt_file,
        tmp_path / "s.json",
        allow_unsandboxed=True,
    )

    assert "--max-time" in seen["argv"]
    assert outcome.timed_out is True
    assert outcome.failure_reason is not None
    assert outcome.failure_reason.startswith("timeout: ")
    assert "--max-time 900s" in outcome.failure_reason
    assert "exit 1" in outcome.failure_reason
