"""A refused judging batch whose verdicts already reached the ledger still
resumes (code review of r015).

The batch is persisted, then its verdicts are appended, and only then does
the round commit. A process that dies in between leaves durable verdicts
behind. If the resumed afriend then reads the raw capture differently -- a
newer normalizer or screen -- the batch is refused and every shown claim is
returned as omitted, and the omitted-but-durable check used to refuse the
whole resume, so the run could never finish.
"""

import threading

from test_judging_recovery import _claim, _judge_for_real, _spec, _vote

from afriend import judgebatch
from afriend.ceilings import Budget
from afriend.commands import crossexam as crossexam_mod
from afriend.commands.crossexam import run_rounds
from afriend.ledger import Verdict
from afriend.normalize import NormalizeResult
from afriend.reviewstate import ReviewState
from afriend.runstore import RunStore


def test_a_refused_batch_with_durable_verdicts_resumes(monkeypatch, tmp_path):
    first = _spec("first-ops-0", "first")
    claim = _claim()
    store = RunStore(tmp_path, "run-refused-durable")
    store.ledger.append(claim)
    artifact = tmp_path / "artifact.md"
    artifact.write_text("# artifact\n")
    _judge_for_real(
        monkeypatch, store, [first], [claim], artifact, {first.name: [_vote(claim.id)]}, 2
    )
    durable = [r for r in store.ledger.records() if isinstance(r, Verdict)]
    assert len(durable) == 1

    # The resumed version no longer parses what the judge printed.
    monkeypatch.setattr(
        judgebatch,
        "reparse_judge_output",
        lambda *_args, **_kwargs: NormalizeResult(None, ["shape changed"], False),
    )
    monkeypatch.setattr(
        crossexam_mod,
        "dispatch_round",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("refused judge redispatched")),
    )
    outcome = run_rounds(
        [first],
        [claim],
        store,
        ReviewState.replay(store.ledger.records()),
        {},
        None,
        artifact.parent / "schema.json",
        artifact,
        artifact.read_text(),
        None,
        None,
        threading.Event(),
        Budget(max_calls=20, started=0.0),
        2,
        now=lambda: 0.0,
    )

    [row] = [row for row in outcome.friends_meta if row["name"] == first.name]
    assert row["status"].startswith("failed: ")
    # The ledger is append-only: the verdict it already holds stands, and
    # nothing is appended twice.
    assert [r for r in store.ledger.records() if isinstance(r, Verdict)] == durable
    assert any("already in the ledger" in note and "stand" in note for note in outcome.downgrades)
