"""Re-run a CI run's jobs that GitHub cancelled without ever acquiring a runner.

Why: GitHub's hosted macOS pools often have no free machine
(actions/runner-images#15291, since 2026-11). Such a job waits 15 minutes,
is cancelled having run nothing, and blocks the release gate.
When to remove: once that issue is fixed.
"""

import argparse
import os
from pathlib import Path
import sys
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from verify_release_ci import GitHub, never_acquired

MAX_ATTEMPTS = 4


def should_rerun(jobs: list[dict[str, Any]], attempt: int) -> bool:
    """Re-run only when every unsuccessful job is one GitHub never started."""
    if attempt >= MAX_ATTEMPTS:
        return False
    unsuccessful = [job for job in jobs if job.get("conclusion") not in ("success", "skipped")]
    return bool(unsuccessful) and all(never_acquired(job) for job in unsuccessful)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True)
    parser.add_argument("--run-id", required=True, type=int)
    parser.add_argument("--attempt", required=True, type=int)
    args = parser.parse_args(argv)
    token = os.environ.get("GH_TOKEN")
    if not token:
        print("GH_TOKEN with actions:write is required", file=sys.stderr)
        return 1
    client = GitHub(token)
    root = f"repos/{args.repository}/actions/runs/{args.run_id}"
    try:
        jobs = client.collection(root + "/jobs", "jobs", filter="latest")
        if not should_rerun(jobs, args.attempt):
            print(f"run {args.run_id} attempt {args.attempt}: nothing to re-run")
            return 0
        client.post(root + "/rerun-failed-jobs")
    except RuntimeError as exc:
        print(f"re-run failed: {exc}", file=sys.stderr)
        return 1
    print(f"run {args.run_id} attempt {args.attempt}: re-ran jobs GitHub never started")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
