"""The `afriend doctor` argument parser.

Split out of cliargs.py, which is at the file-size cap.
"""

import argparse
from collections.abc import Sequence


def configure_doctor_parser(doctor_p: argparse.ArgumentParser, run_modes: Sequence[str]) -> None:
    doctor_p.add_argument(
        "--chat",
        action="store_true",
        help="inspect receiver setup, listener counts and last live checks",
    )
    doctor_p.add_argument("--json", action="store_true", help="machine-readable output")
    doctor_p.add_argument(
        "--gc",
        action="store_true",
        help=(
            "remove run directories left by abandoned runs and release the git "
            "worktrees runs left registered (including --keep ones of finished runs)"
        ),
    )
    doctor_p.add_argument("--out", default=None, help="run root, if not the default")
    # The run doctor answers for: `afriend run --profile NAME --mode MODE`.
    doctor_p.add_argument(
        "--profile",
        default=None,
        metavar="NAME",
        help="answer for a run with this review profile (default: your default profile)",
    )
    doctor_p.add_argument(
        "--mode",
        default=None,
        choices=list(run_modes),
        help="answer for a run in this mode (default: the profile's mode)",
    )
    # The one part of doctor that calls a model: readiness cannot see what a
    # CLI does once it starts under confinement, and a launch can.
    doctor_p.add_argument(
        "--probe",
        action="store_true",
        help=(
            "also run one small test review through every friend a run would dispatch, "
            "confined as a run confines it; makes real model calls on your own logins"
        ),
    )
    doctor_p.add_argument(
        "--probe-timeout",
        type=int,
        default=180,
        metavar="SECONDS",
        help="per-friend timeout for --probe (default: 180)",
    )
    doctor_p.add_argument(
        "--pass-env",
        action="append",
        default=[],
        metavar="VAR",
        help="with --probe, also pass VAR to every friend, as `afriend run --pass-env` does",
    )
