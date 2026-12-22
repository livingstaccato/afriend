"""A resumed judging round charges the judges it recovers before it decides
whether the rest may run (#22 review r015 B1 c-0002).

Recovery appends a captured judge's row to the round, and that row carries
the tokens the judge spent before the process died. Charged only at the next
round's start, they were invisible to the run ceiling and to the shared
provider cap that decide whether the round's remaining judges are dispatched.
"""

import dataclasses
import threading

from test_judging_recovery import _claim, _judge_for_real, _spawn, _spec, _vote

from afriend import rounds as rounds_mod
from afriend.adapters import Capability
from afriend.authority import ExternalToolPolicy
from afriend.ceilings import Budget
from afriend.commands import crossexam as crossexam_mod, crossexam_phases
from afriend.commands.crossexam import run_rounds
from afriend.failures import RepeatTracker
from afriend.reviewstate import ReviewState
from afriend.runstore import RunStore
from afriend.tokenbudget import TokenLedger

SPENT = 1_500


def _interrupted_round(monkeypatch, tmp_path):
    """Round 2 with the first judge's batch captured and the second pending."""
    first = _spec("first-ops-0", "first")
    second = _spec("second-ops-0", "second")
    claim = _claim()
    store = RunStore(tmp_path, "run-recovered-usage")
    store.ledger.append(claim)
    artifact = tmp_path / "artifact.md"
    artifact.write_text("# artifact\n")
    _judge_for_real(
        monkeypatch, store, [first, second], [claim], artifact, {first.name: [_vote(claim.id)]}, 2
    )
    real = crossexam_phases.recover_judging_batch

    def with_usage(*args, **kwargs):
        captured = real(*args, **kwargs)
        if captured is None:
            return None
        row = {**captured.row, "usage": {"total_tokens": SPENT}}
        return dataclasses.replace(captured, row=row)

    monkeypatch.setattr(crossexam_phases, "recover_judging_batch", with_usage)
    dispatched: list[str] = []

    def dispatch(specs, *_args, **_kwargs):
        dispatched.extend(spec.name for spec in specs)
        capability = Capability(False, True, "none")
        return rounds_mod.DispatchRoundOutcome(
            [
                (spec, capability, _spawn([_vote(claim.id)]), ExternalToolPolicy.DENY)
                for spec in specs
            ]
        )

    monkeypatch.setattr(crossexam_mod, "dispatch_round", dispatch)
    return store, artifact, [first, second], claim, dispatched


def _resume(store, artifact, specs, claim, budget, tracker):
    return run_rounds(
        specs,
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
        budget,
        2,
        now=lambda: 0.0,
        tracker=tracker,
    )


def test_a_recovered_judge_s_tokens_count_against_its_provider_s_cap(monkeypatch, tmp_path):
    store, artifact, specs, claim, dispatched = _interrupted_round(monkeypatch, tmp_path)
    budget = Budget(max_calls=20, started=0.0, tokens=TokenLedger(provider_caps={"fake": 1_000}))
    tracker = RepeatTracker()
    outcome = _resume(store, artifact, specs, claim, budget, tracker)

    assert dispatched == []
    assert budget.tokens.provider_spent("fake") == SPENT
    assert tracker.is_disabled("second-ops-0")
    skipped = [
        row
        for row in outcome.friends_meta
        if row["name"] == "second-ops-0" and str(row["status"]).startswith("skipped: ")
    ]
    assert len(skipped) == 1 and skipped[0]["round"] == 2
    assert "second-ops-0" in outcome.dropped
    assert any("token budget" in note and "second-ops-0" in note for note in outcome.downgrades)


def test_a_recovered_judge_s_tokens_count_against_max_tokens(monkeypatch, tmp_path):
    store, artifact, specs, claim, dispatched = _interrupted_round(monkeypatch, tmp_path)
    budget = Budget(max_calls=20, started=0.0, tokens=TokenLedger(max_tokens=1_000))
    _resume(store, artifact, specs, claim, budget, RepeatTracker())

    assert dispatched == []
    assert budget.tokens.spent == SPENT
    assert budget.exhausted_by is not None and "max-tokens" in budget.exhausted_by


def test_under_its_caps_the_pending_judge_still_runs(monkeypatch, tmp_path):
    store, artifact, specs, claim, dispatched = _interrupted_round(monkeypatch, tmp_path)
    budget = Budget(
        max_calls=20,
        started=0.0,
        tokens=TokenLedger(max_tokens=100_000, provider_caps={"fake": 100_000}),
    )
    _resume(store, artifact, specs, claim, budget, RepeatTracker())

    assert dispatched == ["second-ops-0"]
    assert budget.exhausted_by is None
