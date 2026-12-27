"""Interactive TTY claim picker for `afriend resolve <run-id> --interactive` / `-i`.

Reads unresolved claims, prompts the operator on stderr/stdin, verifies each
named evidence location with the exact non-interactive verification and refusal
rules, and records a resolution only after explicit confirmation.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import sys
from typing import TextIO

from .. import termstyle
from ..ledger import Claim
from ..reportescape import _sanitize_display
from ..resolutions import Location, parse_location, rejection_reason

_DISPOSITION_MAP: dict[str, str] = {
    "1": "fixed",
    "fixed": "fixed",
    "2": "rejected",
    "rejected": "rejected",
    "3": "accepted-risk",
    "accepted-risk": "accepted-risk",
}


class _InterruptedError(Exception):
    """Internal control-flow signal when stdin hits EOF or Ctrl-C."""


def _is_interactive_tty() -> bool:
    """Return True when stdin is attached to an interactive terminal."""
    stream = sys.stdin
    isatty = getattr(stream, "isatty", None)
    return bool(callable(isatty) and isatty())


def _read_input(prompt: str = "") -> str:
    """Wrapper around built-in input so tests can inject scripted replies."""
    return input(prompt)


def _display(value: object) -> str:
    """Keep adversarial ledger prose to one safe terminal line."""
    return _sanitize_display(value, single_line=True)


def _prompt(message: str, *, input_fn: Callable[[str], str], err: TextIO) -> str:
    print(message, end="", flush=True, file=err)
    try:
        return input_fn("")
    except (EOFError, KeyboardInterrupt) as exc:
        raise _InterruptedError from exc


def _prompt_yes_no(
    message: str,
    *,
    default: bool,
    input_fn: Callable[[str], str],
    err: TextIO,
) -> bool:
    while True:
        raw = _prompt(message, input_fn=input_fn, err=err).strip().lower()
        if not raw:
            return default
        if raw in {"y", "yes"}:
            return True
        if raw in {"n", "no"}:
            return False
        print("  please answer y or n.", file=err)


def _print_claims(claims: list[Claim], *, err: TextIO) -> None:
    color = termstyle.wants_color(err)
    print("", file=err)
    if color:
        print(
            f"{termstyle.heading('Unresolved claims', enabled=True)}  "
            f"{termstyle.dim(f'({len(claims)} remaining)', enabled=True)}",
            file=err,
        )
        print(termstyle.rule(60, enabled=True), file=err)
    for index, claim in enumerate(claims, start=1):
        loc = claim.location or "not recorded"
        if color:
            num = termstyle.paint(f"{index:>2})", termstyle.BLUE, enabled=True, bold=True)
            cid = termstyle.bold(claim.id, enabled=True)
            sev = termstyle.severity_badge(claim.severity, enabled=True)
            print(f"{num} {cid}  {sev}  {_display(claim.claim)}", file=err)
            print(termstyle.dim(f"    location: {_display(loc)}", enabled=True), file=err)
            print(
                termstyle.dim(f"    evidence: {_display(claim.evidence)}", enabled=True), file=err
            )
            print("", file=err)
        else:
            print(f"{index}) {claim.id} [{claim.severity}] {_display(claim.claim)}", file=err)
            print(f"   location: {_display(loc)}", file=err)
            print(f"   evidence: {_display(claim.evidence)}", file=err)


def _prompt_claim_index(
    count: int,
    *,
    input_fn: Callable[[str], str],
    err: TextIO,
) -> int | None:
    color = termstyle.wants_color(err)
    raw_prompt = f"Select claim [1-{count}] (or q to quit): "
    prompt = termstyle.paint(raw_prompt, termstyle.GOLD, enabled=color, bold=True)
    while True:
        raw = _prompt(prompt, input_fn=input_fn, err=err).strip().lower()
        if not raw or raw in {"q", "quit"}:
            return None
        if raw.isascii() and raw.isdecimal():
            choice = int(raw)
            if 1 <= choice <= count:
                return choice - 1
        msg = f"  invalid selection {raw!r}; enter 1-{count} or q to quit."
        print(termstyle.paint(msg, termstyle.PINK, enabled=color), file=err)


def _prompt_disposition(
    *,
    input_fn: Callable[[str], str],
    err: TextIO,
) -> str | None:
    color = termstyle.wants_color(err)
    raw_prompt = "Disposition [1=fixed, 2=rejected, 3=accepted-risk, b=back]: "
    prompt = termstyle.paint(raw_prompt, termstyle.GOLD, enabled=color, bold=True)
    while True:
        raw = _prompt(prompt, input_fn=input_fn, err=err).strip().lower()
        if raw in {"b", "back"}:
            return None
        mapped = _DISPOSITION_MAP.get(raw)
        if mapped is not None:
            return mapped
        msg = f"  invalid disposition {raw!r}; choose 1/fixed, 2/rejected, 3/accepted-risk, or b."
        print(termstyle.paint(msg, termstyle.PINK, enabled=color), file=err)


def _prompt_evidence(
    claim: Claim,
    *,
    input_fn: Callable[[str], str],
    err: TextIO,
) -> tuple[str, Location] | None:
    color = termstyle.wants_color(err)
    example = _display(claim.location) if claim.location else "src/file.py:10"
    raw_prompt = f"Evidence location (PATH[:LINE], e.g. {example}, b=back): "
    prompt = termstyle.paint(raw_prompt, termstyle.GOLD, enabled=color, bold=True)
    while True:
        raw = _prompt(prompt, input_fn=input_fn, err=err).strip()
        if raw.lower() in {"b", "back"}:
            return None
        location = parse_location(raw)
        if location is not None:
            return raw, location
        msg = (
            "  evidence must name a location (e.g. src/auth.py:38); "
            "a resolution with no location cannot be checked."
        )
        print(termstyle.paint(msg, termstyle.PINK, enabled=color), file=err)


@dataclass(frozen=True)
class PickerHooks:
    """Verification and locked-persistence callbacks from `commands/resolve.py`."""

    verify: Callable[[Location], str]
    record: Callable[[str, str, str, Location, str], list[Claim]]


def _resolve_one_claim(
    claim: Claim,
    hooks: PickerHooks,
    *,
    input_fn: Callable[[str], str],
    err: TextIO,
) -> list[Claim] | None:
    color = termstyle.wants_color(err)
    while True:
        disposition = _prompt_disposition(input_fn=input_fn, err=err)
        if disposition is None:
            return None
        evidence_pair = _prompt_evidence(claim, input_fn=input_fn, err=err)
        if evidence_pair is None:
            continue
        raw_evidence, location = evidence_pair
        verified = hooks.verify(location)
        refusal = rejection_reason(disposition, verified)
        if refusal is not None:
            print(termstyle.paint(f"afriend: {refusal}", termstyle.PINK, enabled=color), file=err)
            continue
        if color:
            print("", file=err)
            print(
                f"  {termstyle.paint('✓', termstyle.MINT, enabled=True, bold=True)} "
                f"{termstyle.bold(claim.id, enabled=True)}  "
                f"{termstyle.status_badge(disposition, enabled=True)} "
                f"{termstyle.dim(f'({verified})', enabled=True)}  "
                f"{termstyle.dim('evidence:', enabled=True)} {_display(raw_evidence)}",
                file=err,
            )
        else:
            print(
                f"{claim.id} {disposition} ({verified}) -- evidence: {_display(raw_evidence)}",
                file=err,
            )
        confirmed = _prompt_yes_no(
            termstyle.paint(
                "Record this resolution? [y/N]: ", termstyle.GOLD, enabled=color, bold=True
            ),
            default=False,
            input_fn=input_fn,
            err=err,
        )
        if not confirmed:
            print(termstyle.dim("not recorded", enabled=color), file=err)
            return None
        return hooks.record(claim.id, disposition, raw_evidence, location, verified)


def run_resolve_picker(
    initial_claims: list[Claim],
    hooks: PickerHooks,
    *,
    input_fn: Callable[[str], str] | None = None,
    err: TextIO | None = None,
) -> int:
    """Run the interactive claim-resolution loop until gate clears or user quits."""
    reader = _read_input if input_fn is None else input_fn
    out_err = sys.stderr if err is None else err
    claims = list(initial_claims)
    while claims:
        _print_claims(claims, err=out_err)
        try:
            index = _prompt_claim_index(len(claims), input_fn=reader, err=out_err)
            if index is None:
                return 1
            remaining = _resolve_one_claim(claims[index], hooks, input_fn=reader, err=out_err)
            if remaining is None:
                continue
            claims = remaining
            if not claims:
                print("gate clear")
                return 0
            more = _prompt_yes_no(
                "Resolve another claim? [Y/n]: ",
                default=True,
                input_fn=reader,
                err=out_err,
            )
        except _InterruptedError:
            print("", file=out_err)
            return 1 if claims else 0
        if not more:
            print(
                f"afriend: gate blocked -- {len(claims)} claim(s) still need a "
                "resolution: " + ", ".join(c.id for c in claims),
                file=out_err,
            )
            return 1
    print("gate clear")
    return 0
