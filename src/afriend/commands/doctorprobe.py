"""`afriend doctor --probe`: run one small review through every friend a plain
run would dispatch, the way a run would launch it.

Readiness (`doctor`'s table) is a lookup: the executable exists and policy
admits it. It cannot see what happens when the CLI starts under confinement,
and that is where friends actually break -- a resolver the sandbox does not
reach, an install the read grants miss, state the CLI wants to lock. Each of
those read `ready` and then cost a whole review round to discover. The probe
is that launch, on an artifact of a few lines, in one `report` round.

It makes real model calls on the operator's own logins, so it is opt-in and
never part of a plain `afriend doctor`. It leaves no run behind.
"""

import argparse
import contextlib
import io
import json
from pathlib import Path
import re
import tempfile
from typing import Any

from .. import telemetry
from ..cliargs import build_parser
from ..errors import AfError
from .run import cmd_run

DEFAULT_TIMEOUT_S = 180

# Small, and with something wrong in it: a friend that answers has read the
# artifact, reached its model and returned the claim schema.
ARTIFACT = (
    "# Retry plan\n\n"
    "The client retries a failed POST /charge up to 5 times with no idempotency key "
    "and no backoff. Timeouts count as failures.\n"
)


# A run's status points at its saved diagnostics; the probe's run is gone by
# the time anyone reads the line, so the pointer would lead nowhere.
_SAVED_POINTER = re.compile(r"; full text in [^)]*")
_META_DURATION = re.compile(r"^duration_s=([0-9.]+)$", re.MULTILINE)


def _duration_s(meta: Path) -> float | None:
    """The wall-clock time one friend took, from its saved `.meta`.

    The run is gone by the time anyone reads the probe, so this is the only
    place the number still exists; a friend that never got a `.meta` (one
    the runner refused before launch) has none.
    """
    try:
        found = _META_DURATION.search(meta.read_text(encoding="utf-8"))
    except OSError:
        return None
    return round(float(found.group(1)), 2) if found else None


def _rows(run_root: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for record in sorted(run_root.glob("*/run.json")):
        saved = json.loads(record.read_text(encoding="utf-8"))
        for friend in saved.get("friends", []):
            status = _SAVED_POINTER.sub("", str(friend.get("status", "unknown")))
            name = str(friend.get("name"))
            round_no = int(friend.get("round") or 1)
            rows.append(
                {
                    "name": friend.get("name"),
                    "provider": friend.get("cli"),
                    "model": friend.get("model"),
                    "ok": status == "ok" or status.startswith("ok "),
                    "confined": bool(friend.get("os_confined")),
                    "status": status,
                    "duration_s": _duration_s(record.parent / f"round-{round_no}" / f"{name}.meta"),
                }
            )
    return rows


def probe(*, profile: str | None, timeout: int, pass_env: list[str]) -> dict[str, Any]:
    """Dispatch the probe artifact once; return each friend's outcome.

    `refusal` is the reason no friend was dispatched at all, when the run
    itself was refused (the same refusal a plain run would give).
    """
    with tempfile.TemporaryDirectory(prefix="afriend-probe-") as scratch, telemetry.marked_probe():
        artifact = Path(scratch) / "probe.md"
        artifact.write_text(ARTIFACT, encoding="utf-8")
        run_root = Path(scratch) / "runs"
        argv = ["run", str(artifact), "--mode", "report", "--out", str(run_root)]
        argv += ["--timeout", str(timeout)]
        if profile is not None:
            argv += ["--profile", profile]
        for name in pass_env:
            argv += ["--pass-env", name]
        args: argparse.Namespace = build_parser().parse_args(argv)
        refusal: str | None = None
        # The run narrates itself; doctor reports only the outcome.
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            try:
                cmd_run(args)
            except AfError as exc:
                refusal = str(exc)
        return {"friends": _rows(run_root), "refusal": refusal}


def lines(result: dict[str, Any]) -> list[str]:
    """The probe as doctor prints it."""
    if result["refusal"] is not None and not result["friends"]:
        return [f"probe: no friend was dispatched: {result['refusal']}"]
    out: list[str] = []
    for row in result["friends"]:
        who = row["provider"] if row["model"] is None else f"{row['provider']}, {row['model']}"
        took = f" in {_format_duration(row.get('duration_s'))}" if row.get("duration_s") else ""
        if row["ok"]:
            how = "OS-confined" if row["confined"] else "not OS-confined"
            out.append(f"probe: {row['name']} ({who}) answered, {how}{took}")
        else:
            out.append(f"probe: {row['name']} ({who}) {row['status']}{took}")
    answered = sum(1 for row in result["friends"] if row["ok"])
    out.append(
        f"probe: {answered} of {len(result['friends'])} friends answered a test review; "
        "a friend that failed here fails a run"
    )
    return out


def _format_duration(seconds: float | None) -> str:
    """`12.4` -> `12s`, `75.0` -> `1m15s`; the same shape a run's progress uses."""
    if seconds is None:
        return ""
    total = int(seconds)
    if total < 60:
        return f"{total}s"
    return f"{total // 60}m{total % 60:02d}s"


def failed(result: dict[str, Any]) -> bool:
    return not result["friends"] or any(not row["ok"] for row in result["friends"])
