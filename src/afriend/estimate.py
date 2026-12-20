"""Predict a friend's token usage from the run store's own history (#7).

Informational only: an estimate never blocks a run and never asks anything.

A sample is one past friend run whose CLI reported usage (#6): its
`total_tokens` divided by that run's `artifact_bytes`, keyed by the friend's
identity -- cli, model, lens, effort and scope. Only round-1 rows count:
round 1 is always the critique, and later rounds are judging prompts of a
different size and shape, which would skew what the startup roster is
predicting. Only rows whose friend answered (status `ok`) with a nonzero
total count too: a failed or timed-out run can still report usage, from a
few tokens before an early error to a runaway loop cut off at its limit,
and neither is what a completed critique costs. A total above
MAX_TOTAL_TOKENS is not a reading any CLI reports; it is skipped rather than
allowed to overflow the arithmetic.

The estimate is a range: the first and third quartiles (p25 to p75) of the
tokens-per-artifact-byte of the most recent matching samples, times this
artifact's size, with the median kept as the point value. Quartiles, not
p10-p90, because of what the author's own run store showed when each friend's
next round-1 run was predicted from the runs before it (752 predictions): the
interquartile range held the actual figure 44% of the time at a median spread
of 2.9x from low end to high end, where p10-p90 held it 69% of the time at
8.0x (p90 over p10 reached 89x). With MIN_SAMPLES samples p10 and p90 are
close to the extremes anyway. So the range is the typical spread, about half
of past runs, not a bound. It needs MIN_SAMPLES samples
of the exact identity; failing that, MIN_SAMPLES of the same cli and model
whatever their lens, effort and scope, and it says so; failing that, there
is no estimate yet. A number from too little data would read as knowledge.

The scan is bounded and never raises. The run store is private and can hold
partial runs, foreign files and anything a crash left behind, so every entry
that is not a readable, regular, reasonably sized run.json of the expected
shape is skipped -- through the same no-follow, owned-path reads as every
other run store access.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import statistics
import sys
from typing import Any, Literal

from .adapters import FriendSpec
from .secureio import secure_open_directory, secure_read_bytes, secure_validate_directory

MIN_SAMPLES = 3
MAX_SAMPLES = 20
MAX_HISTORY_RUNS = 50
MAX_RUN_JSON_BYTES = 4 * 1024 * 1024
# Far above any single run's real usage, far below what overflows a float
# once scaled by an artifact's size.
MAX_TOTAL_TOKENS = 10**12
NO_ESTIMATE = "no estimate yet"
_RUN_NAME = re.compile(r"\Arun-\d{8}T\d{6}-[0-9a-f]{8}\Z")

Basis = Literal["exact", "cli+model"]


@dataclass(frozen=True)
class Sample:
    cli: str
    model: str | None
    lens: str
    effort: str | None
    scope: str
    tokens_per_byte: float


@dataclass(frozen=True)
class Estimate:
    name: str
    tokens: int | None
    samples: int
    basis: Basis | None
    exact_samples: int
    cli: str = ""
    model: str | None = None
    # The quartile range around `tokens` (the median). None for an estimate
    # built without one, which then reads as a point.
    low: int | None = None
    high: int | None = None


def _run_names(root: Path) -> list[str]:
    """Run directory names under `root`, newest first, without following links."""
    try:
        if sys.platform == "win32":
            secure_validate_directory(root, root=root)
            with os.scandir(root) as entries:
                names = [entry.name for entry in entries]
        else:
            descriptor = secure_open_directory(root, root=root)
            try:
                names = os.listdir(descriptor)  # noqa: PTH208 -- descriptor avoids races
            finally:
                os.close(descriptor)
    except (OSError, ValueError):
        return []
    # Run ids start with a UTC timestamp, so name order is age order.
    return sorted((name for name in names if _RUN_NAME.match(name)), reverse=True)


def _read_meta(root: Path, name: str) -> Mapping[str, Any] | None:
    try:
        payload = secure_read_bytes(
            root / name / "run.json", root=root, max_bytes=MAX_RUN_JSON_BYTES
        )
        meta = json.loads(payload)
    except (OSError, ValueError, RecursionError):
        return None
    return meta if isinstance(meta, dict) else None


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) else None


def _samples(meta: Mapping[str, Any]) -> list[Sample]:
    size = meta.get("artifact_bytes")
    roster = meta.get("roster")
    friends = meta.get("friends")
    if type(size) is not int or size <= 0 or not isinstance(roster, list):
        return []
    if not isinstance(friends, list):
        return []
    lenses = {
        entry["name"]: entry["lens"]
        for entry in roster
        if isinstance(entry, dict)
        and isinstance(entry.get("name"), str)
        and isinstance(entry.get("lens"), str)
    }
    found: list[Sample] = []
    for row in friends:
        if not isinstance(row, dict) or row.get("round") != 1:
            continue
        usage = row.get("usage")
        total = usage.get("total_tokens") if isinstance(usage, dict) else None
        cli = row.get("cli")
        scope = row.get("declared_scope", row.get("scope"))
        lens = lenses.get(str(row.get("name")))
        if type(total) is not int or not 0 < total <= MAX_TOTAL_TOKENS:
            continue
        status = str(row.get("status", ""))
        if not (status == "ok" or status.startswith("ok (")) or not isinstance(cli, str):
            continue
        if not isinstance(scope, str) or lens is None:
            continue
        found.append(
            Sample(
                cli=cli,
                model=_optional_str(row.get("model")),
                lens=lens,
                effort=_optional_str(row.get("effort")),
                scope=scope,
                tokens_per_byte=total / size,
            )
        )
    return found


def load_history(
    root: Path, *, exclude: str | None = None, max_runs: int = MAX_HISTORY_RUNS
) -> list[Sample]:
    """Samples from the `max_runs` most recent runs under `root`, newest first."""
    samples: list[Sample] = []
    scanned = 0
    for name in _run_names(root):
        if scanned >= max_runs:
            break
        if name == exclude:
            continue
        scanned += 1
        meta = _read_meta(root, name)
        if meta is not None:
            samples.extend(_samples(meta))
    return samples


def _round(tokens: float) -> int:
    """Two significant figures: an estimate is not a measurement."""
    whole = max(0, round(tokens))
    if whole < 100:
        return whole
    return int(round(whole, 2 - len(str(whole))))


def _predict(rates: Iterable[float], artifact_bytes: int) -> tuple[int, int, int]:
    """(low, median, high) tokens: p25, p50 and p75 of the newest samples."""
    recent = list(rates)[:MAX_SAMPLES]
    low, middle, high = (
        _round(rate * artifact_bytes)
        for rate in statistics.quantiles(recent, n=4, method="inclusive")
    )
    return low, middle, high


def estimate(spec: FriendSpec, artifact_bytes: int, history: list[Sample]) -> Estimate:
    """This friend's estimate, falling back to cli+model only when needed."""
    broad = [s for s in history if s.cli == spec.cli and s.model == spec.model]
    exact = [
        s
        for s in broad
        if s.lens == spec.lens and s.effort == spec.effort and s.scope == spec.scope
    ]
    basis: Basis | None = None
    chosen: list[Sample] = []
    if len(exact) >= MIN_SAMPLES:
        basis, chosen = "exact", exact
    elif len(broad) >= MIN_SAMPLES:
        basis, chosen = "cli+model", broad
    low = middle = high = None
    if chosen:
        low, middle, high = _predict((s.tokens_per_byte for s in chosen), artifact_bytes)
    return Estimate(
        name=spec.name,
        tokens=middle,
        samples=min(len(chosen), MAX_SAMPLES),
        basis=basis,
        exact_samples=len(exact),
        cli=spec.cli,
        model=spec.model,
        low=low,
        high=high,
    )


def roster_estimates(
    specs: list[FriendSpec], artifact_bytes: int, root: Path, *, exclude: str | None = None
) -> list[Estimate]:
    """One estimate per friend about to run, from a single bounded scan."""
    history = load_history(root, exclude=exclude)
    return [estimate(spec, artifact_bytes, history) for spec in specs]


def _amount(tokens: int, low: int | None, high: int | None) -> str:
    """`~2,100\u20139,800 tokens`, or `~3,000 tokens` when there is no spread to show."""
    if low is None or high is None or low == high:
        return f"~{tokens:,} tokens"
    return f"~{low:,}\u2013{high:,} tokens"


def describe(result: Estimate) -> str:
    """One friend's estimate in words, for the startup roster."""
    if result.tokens is None:
        return NO_ESTIMATE
    amount = _amount(result.tokens, result.low, result.high)
    if result.basis == "exact":
        return f"{amount} ({result.samples} past runs)"
    model = result.model or "cli-default"
    return (
        f"{amount} ({result.cli}+{model} history only: {result.samples} past runs; "
        f"{result.exact_samples} with this lens/effort/scope)"
    )


def total_line(results: list[Estimate]) -> str:
    """The roster's total, naming every friend it leaves out.

    The sum of each friend's own range: a plain sum of lows and of highs, not
    a range for the total itself.
    """
    known = [r for r in results if r.tokens is not None]
    if not known:
        return f"total: {NO_ESTIMATE}"
    amount = _amount(
        sum(r.tokens or 0 for r in known),
        sum(r.tokens if r.low is None else r.low for r in known if r.tokens is not None),
        sum(r.tokens if r.high is None else r.high for r in known if r.tokens is not None),
    )
    text = f"total: {amount} for {len(known)} of {len(results)} friends"
    missing = [r.name for r in results if r.tokens is None]
    if missing:
        text += f" ({', '.join(missing)}: {NO_ESTIMATE})"
    return text
