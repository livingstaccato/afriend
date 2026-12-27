"""Print one finished run as ``afriend.review-export/1`` JSON for code review.

Read-only by construction: it runs no git and no subprocess, makes no network
or model call, and never writes inside the run directory. With ``--output`` the
only write is the one new file the caller named, created exclusively.
"""

import argparse
import json
from pathlib import Path
import time

from .. import telemetry
from ..errors import UsageError
from ..reviewrender import render_export
from ..secureio import secure_create_bytes
from . import status


def _inside(path: Path, directory: Path) -> bool:
    return path == directory or directory in path.parents


def _output_target(output: str, run_dir: Path) -> Path:
    """Resolve ``--output`` and refuse any place inside the run directory."""
    target = Path(output).expanduser()
    if not target.name or target.name in {".", ".."}:
        raise UsageError(f"--output {output!r} does not name a file")
    parent = target.parent.resolve()
    if _inside(parent, run_dir.resolve()):
        raise UsageError(
            f"--output {output!r} is inside the run directory; the export never writes there"
        )
    if not parent.is_dir():
        raise UsageError(f"--output {output!r}: {parent} is not a directory")
    return parent / target.name


def cmd_export(args: argparse.Namespace) -> int:
    """Print the export JSON, or create ``--output`` once with it."""
    run_dir, root = status.find_run(args.run_id, getattr(args, "out", None))
    if args.output == "":
        raise UsageError("--output needs a file name; omit it to print to stdout")
    target = _output_target(args.output, run_dir) if args.output is not None else None
    started = time.monotonic()
    export = render_export(run_dir, root=root)
    payload = (json.dumps(export, indent=2) + "\n").encode("utf-8")
    if target is None:
        print(payload.decode("utf-8"), end="")
        telemetry.record_export(
            run_dir.name,
            duration_s=time.monotonic() - started,
            wrote_file=False,
            bytes_out=len(payload),
        )
        return 0
    try:
        secure_create_bytes(target, payload, root=target.parent)
    except FileExistsError as exc:
        raise UsageError(f"{target} already exists; refusing to overwrite it") from exc
    except OSError as exc:
        raise UsageError(f"cannot write export {target}: {exc}") from exc
    telemetry.record_export(
        run_dir.name, duration_s=time.monotonic() - started, wrote_file=True, bytes_out=len(payload)
    )
    return 0
