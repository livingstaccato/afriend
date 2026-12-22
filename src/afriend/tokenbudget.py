"""Token ceilings (#22): a run's `--max-tokens` and each provider's shared cap.

A friend's CLI reports its usage only when it finishes, so an in-flight call
cannot be stopped by a token budget -- `--timeout` stays the backstop for
that, and a round's calls run concurrently, so actual spend can exceed the
ceiling. What the budget can do is refuse to START a round that would cross it,
and stop the run at the ceiling once the calls it did make spent more.
Before each round the run compares the tokens spent so far plus that round's
estimate against `--max-tokens`; a round that would not fit is not
dispatched, and the run stops with exit 11 and `max-tokens` as its ceiling,
exactly like `--max-calls`. That stop is terminal: `afriend run --resume`
refuses it, so the next action is a new run with a higher `--max-tokens` (or
none), and every place that reports the stop says so (stopadvice.py).

The estimate for one friend in the next round, first that applies:

* the critique round only: the history estimate the startup roster prints
  (estimate.py), the median of past round-1 runs of the same friend;
* that friend's own tokens per call so far in this run;
* this run's tokens per call so far, over every friend that reported.

With none of them -- the first round of a run with no history -- there is
no estimate. The round is not refused (that would refuse every first run on
a new machine), and the check is recorded as having had no estimate, in
run.json and the report.

The provider cap comes from user configuration only (`afriend providers
set-max-tokens NAME N`), never from the reviewed repository. It is one total
per provider, shared by all of that provider's friends in the run: once
their tokens together reach N, the repeat tracker disables every friend of
that provider with a `token budget:` reason naming the provider and its
total, so none is dispatched again this run, each skip is audited like any
disabled friend, and the disabling survives a resume with the rest of the
tracker. It is a dispatch cutoff, not a hard cap: calls already running
finish, and a round's calls are checked only before it starts, so a provider
can end past N; run.json and the report show its actual spend beside the cap
and the overshoot. A resume also replays the saved friend rows, and recovered
judges' rows, so tokens spent before it count toward the provider's total.

Tokens, not money: afriend has no pricing data. A friend whose CLI reported
no usage, or only part of it (`total_tokens` unknown), counts what it did
report and makes the spent total an estimate, labelled incomplete.
"""

import argparse
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from . import stopadvice
from .adapters import FriendSpec
from .failures import TOKEN_CAP_PREFIX
from .reportescape import _escape_cell as escape_cell, _sanitize_display as sanitize

if TYPE_CHECKING:
    from .failures import RepeatTracker
    from .providerconfig import ProviderPolicy

# Checks kept in run.json: one per round is a handful for any real run, and a
# bound keeps a long loop from growing metadata without limit.
MAX_CHECKS = 64
NO_ESTIMATE = "no estimate"


def resolve_run_budget(args: argparse.Namespace, policy: "ProviderPolicy") -> None:
    """Settle a fresh run's token budget on `args`, where run.json freezes it.

    Precedence: `--max-tokens`, then the profile's `max_tokens` (the profile
    resolution already applied it and named itself as the source), then the
    user configuration's `run_max_tokens`, then none. The per-provider caps
    are the user configuration's alone. A resumed run keeps what it saved.
    """
    if getattr(args, "_resume_dir", None) is not None:
        return
    if getattr(args, "max_tokens", None) is not None:
        if getattr(args, "max_tokens_source", None) is None:
            args.max_tokens_source = "--max-tokens"
    elif policy.run_max_tokens is not None:
        args.max_tokens = policy.run_max_tokens
        args.max_tokens_source = "user config"
    else:
        args.max_tokens_source = None
    args.provider_max_tokens = policy.token_caps() or None


def describe_budget(max_tokens: int | None, source: str | None, caps: Mapping[str, int]) -> str:
    """One line for doctor, the home screen and the report."""
    run = f"{max_tokens:,} tokens per run ({source})" if max_tokens else "no run token budget"
    if not caps:
        return f"{run}; no provider token caps"
    each = ", ".join(f"{name} {cap:,}" for name, cap in sorted(caps.items()))
    return f"{run}; provider caps, each shared by that provider's friends: {each}"


def stop_advice(max_tokens: object) -> str:
    """What to do about a run its `--max-tokens` stopped (stopadvice.advice)."""
    advice = stopadvice.advice("max-tokens", max_tokens)
    assert advice is not None
    return advice


def row_tokens(row: Mapping[str, Any]) -> tuple[int, bool]:
    """Tokens one friend row reported, and whether that count is complete."""
    found = row.get("usage")
    if type(found) is not dict:
        return 0, False
    total = found.get("total_tokens")
    if type(total) is int and total >= 0:
        return total, True
    parts = (found.get("input_tokens"), found.get("output_tokens"))
    return sum(part for part in parts if type(part) is int and part >= 0), False


def _skipped(row: Mapping[str, Any]) -> bool:
    status = row.get("status")
    return isinstance(status, str) and status.startswith("skipped: ")


@dataclass
class TokenLedger:
    """What a run has spent in tokens, and the ceilings it spends against."""

    max_tokens: int | None = None
    # Where max_tokens came from: "--max-tokens", "profile NAME", "user config".
    source: str | None = None
    # Provider name -> its cap, shared by all its friends; frozen from user
    # config at run start.
    provider_caps: dict[str, int] = field(default_factory=dict)
    # Friend name -> the history estimate for its critique round.
    critique_estimates: dict[str, int] = field(default_factory=dict)
    spent: int = 0
    by_friend: dict[str, int] = field(default_factory=dict)
    # Calls whose usage was reported, per friend: the denominator of an average.
    reported_calls: dict[str, int] = field(default_factory=dict)
    incomplete: set[str] = field(default_factory=set)
    # Friend name -> provider, so the payload can show each friend's cap.
    friend_cli: dict[str, str] = field(default_factory=dict)
    checks: list[dict[str, Any]] = field(default_factory=list)
    _seen: set[tuple[str, object]] = field(default_factory=set)

    @property
    def complete(self) -> bool:
        return not self.incomplete

    def spend(self, rows: Iterable[Mapping[str, Any]]) -> None:
        """Charge every row not charged before; offering a row twice is harmless."""
        for row in rows:
            name = row.get("name")
            if not isinstance(name, str) or _skipped(row):
                continue
            identity = (name, row.get("round"))
            if identity in self._seen:
                continue
            self._seen.add(identity)
            if isinstance(row.get("cli"), str):
                self.friend_cli[name] = str(row["cli"])
            tokens, complete = row_tokens(row)
            self.spent += tokens
            self.by_friend[name] = self.by_friend.get(name, 0) + tokens
            if type(row.get("usage")) is dict:
                self.reported_calls[name] = self.reported_calls.get(name, 0) + 1
            if not complete:
                self.incomplete.add(name)

    def _per_call(self, name: str | None = None) -> float | None:
        if name is not None:
            calls = self.reported_calls.get(name, 0)
            return self.by_friend.get(name, 0) / calls if calls else None
        calls = sum(self.reported_calls.values())
        reported = sum(self.by_friend[n] for n in self.reported_calls)
        return reported / calls if calls else None

    def estimate(
        self, specs: Sequence[FriendSpec], *, critique: bool
    ) -> tuple[int | None, list[str]]:
        """The next round's tokens, and the friends it has no estimate for."""
        run_average = self._per_call()
        total = 0.0
        known = False
        missing: list[str] = []
        for spec in specs:
            value: float | None = self.critique_estimates.get(spec.name) if critique else None
            if value is None:
                value = self._per_call(spec.name)
            if value is None:
                value = run_average
            if value is None:
                missing.append(spec.name)
                continue
            total += value
            known = True
        return (round(total) if known else None), missing

    def check(self, specs: Sequence[FriendSpec], label: str, *, critique: bool) -> str | None:
        """Why the round `label` must not start, or None when it may."""
        if self.max_tokens is None or not specs:
            return None
        estimate, missing = self.estimate(specs, critique=critique)
        entry: dict[str, Any] = {
            "before": label,
            "spent": self.spent,
            "estimate": estimate,
            "calls": len(specs),
        }
        if missing and estimate is not None:
            entry["without_estimate"] = sorted(missing)
        reason = None
        if self.spent >= self.max_tokens:
            reason = (
                f"--max-tokens={self.max_tokens} reached before {label} ({self.spent} tokens spent)"
            )
        elif estimate is not None and self.spent + estimate > self.max_tokens:
            reason = (
                f"--max-tokens={self.max_tokens} reached before {label} "
                f"({self.spent} tokens spent, ~{estimate} estimated for its "
                f"{len(specs)} calls)"
            )
        entry["result"] = "stopped" if reason else ("ok" if estimate is not None else NO_ESTIMATE)
        self.checks = [*self.checks, entry][-MAX_CHECKS:]
        return reason

    def overspent(self, label: str) -> str | None:
        """Why a run that has finished dispatching is over `--max-tokens`, or None.

        The check before a round is an estimate, and a round with no estimate
        is not refused, so the calls a run made can together exceed the
        ceiling. Spending exactly the ceiling fits it; spending more stops
        the run at `max-tokens` even though no further round would have run.
        """
        if self.max_tokens is None or self.spent <= self.max_tokens:
            return None
        entry = {"after": label, "spent": self.spent, "estimate": None, "result": "exceeded"}
        self.checks = [*self.checks, entry][-MAX_CHECKS:]
        return (
            f"--max-tokens={self.max_tokens} exceeded by {label} "
            f"({self.spent} tokens spent; calls already running are not stopped)"
        )

    def provider_spent(self, cli: str) -> int:
        """Tokens every friend of provider `cli` has spent this run."""
        return sum(
            spent for name, spent in self.by_friend.items() if self.friend_cli.get(name) == cli
        )

    def disable_capped(self, specs: Sequence[FriendSpec], tracker: "RepeatTracker | None") -> None:
        """Disable every friend of each provider whose friends' tokens together
        have reached that provider's cap."""
        if tracker is None:
            return
        for spec in specs:
            self.friend_cli[spec.name] = spec.cli
        for spec in specs:
            cap = self.provider_caps.get(spec.cli)
            if cap is None or tracker.is_disabled(spec.name):
                continue
            used = self.provider_spent(spec.cli)
            if used < cap:
                continue
            tracker.disable(
                spec.name,
                f"{TOKEN_CAP_PREFIX} provider {spec.cli} has used {used:,} of its "
                f"{cap:,}-token cap, shared by its friends, so {spec.name} stops here "
                f"(`afriend providers set-max-tokens {spec.cli}`)",
            )

    def payload(self) -> dict[str, Any]:
        """run.json's `token_budget`."""
        names = sorted(set(self.by_friend) | set(self.incomplete))
        providers = {
            cli: {
                "spent": self.provider_spent(cli),
                "cap": cap,
                "capped": self.provider_spent(cli) >= cap,
                # Tokens spent past the cap: calls already running finish.
                "overshoot": max(0, self.provider_spent(cli) - cap),
            }
            for cli, cap in sorted(self.provider_caps.items())
        }

        def provider(name: str) -> str | None:
            cli = self.friend_cli.get(name)
            return cli if cli in self.provider_caps else None

        return {
            "max_tokens": self.max_tokens,
            "source": self.source,
            "spent_tokens": self.spent,
            # Tokens spent past --max-tokens, 0 when under it or with none.
            "overshoot": max(0, self.spent - self.max_tokens) if self.max_tokens else 0,
            "complete": self.complete,
            "incomplete_friends": sorted(self.incomplete),
            "provider_caps": dict(sorted(self.provider_caps.items())),
            # One total per capped provider, shared by all of its friends.
            "providers": providers,
            "friends": {
                name: {
                    "spent": self.by_friend.get(name, 0),
                    # The capped provider this friend spends against, if any.
                    "provider": provider(name),
                    "capped": bool(
                        (cli := provider(name)) is not None and providers[cli]["capped"]
                    ),
                }
                for name in names
            },
            "checks": list(self.checks),
        }


def _cell(value: object) -> str:
    return escape_cell(sanitize(str(value), single_line=True))


def _check_line(check: Mapping[str, Any]) -> str:
    spent = check.get("spent")
    estimate = check.get("estimate")
    spent_text = f"{spent:,}" if type(spent) is int else "?"
    if check.get("result") == "exceeded":
        after = _cell(check.get("after", "?"))
        return f"- after {after}: {spent_text} spent, over the budget: stopped the run"
    before = _cell(check.get("before", "?"))
    if estimate is None:
        return (
            f"- before {before}: {spent_text} spent; **no estimate** (no history for "
            "these friends and nothing spent yet), so the round was not checked"
        )
    result = "stopped the run" if check.get("result") == "stopped" else "dispatched"
    line = f"- before {before}: {spent_text} spent + ~{estimate:,} estimated: {result}"
    missing = check.get("without_estimate")
    if isinstance(missing, list) and missing:
        line += f" (no estimate for {_cell(', '.join(map(str, missing)))}; counted as 0)"
    return line


def report_lines(run_meta: Mapping[str, Any]) -> list[str]:
    """report.md's token budget section: the effective budget, what was
    spent against it, and each check made before a round."""
    budget = run_meta.get("token_budget")
    if not isinstance(budget, dict):
        return []
    max_tokens = budget.get("max_tokens")
    caps = budget.get("provider_caps") or {}
    spent = budget.get("spent_tokens", 0)
    lines = ["## Token budget", ""]
    if type(max_tokens) is int:
        over = f", **{spent - max_tokens:,} over it**" if spent > max_tokens else ""
        lines.append(
            f"Run budget: **{max_tokens:,} tokens** ({_cell(budget.get('source') or 'unknown')}); "
            f"{spent:,} spent{over}."
        )
    else:
        lines.append(f"No token budget was set for this run; {spent:,} tokens spent.")
    providers = budget.get("providers")
    if isinstance(providers, dict) and providers:
        each = ", ".join(
            f"{_cell(name)} {row.get('spent', 0):,} of {row.get('cap', 0):,}"
            + (" (reached)" if row.get("capped") else "")
            + (f", {extra:,} over" if type(extra := row.get("overshoot")) is int and extra else "")
            for name, row in sorted(providers.items())
            if isinstance(row, dict)
        )
        lines.append(
            f"Per-provider cutoffs from user configuration, each shared by its friends: {each}. "
            "No new call once reached; calls already running finish."
        )
    elif isinstance(caps, dict) and caps:
        each = ", ".join(f"{_cell(name)} {cap:,}" for name, cap in sorted(caps.items()))
        lines.append(
            f"Per-provider cutoffs from user configuration, each shared by its friends: {each}. "
            "No new call once reached; calls already running finish."
        )
    incomplete = budget.get("incomplete_friends") or []
    if incomplete:
        lines.append(
            f"Estimated: {_cell(', '.join(map(str, incomplete)))} reported no or partial "
            "usage, so the spent total counts only what was reported."
        )
    capped = [
        name
        for name, row in sorted((budget.get("friends") or {}).items())
        if isinstance(row, dict) and row.get("capped")
    ]
    if capped:
        lines.append(
            "Not dispatched again once their provider's shared cap was reached: "
            f"{_cell(', '.join(capped))}."
        )
    checks = budget.get("checks") or []
    if checks:
        lines.extend(["", "Checks before each round, and of the final spend:", ""])
        lines.extend(_check_line(check) for check in checks if isinstance(check, dict))
    lines.append("")
    return lines
