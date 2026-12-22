"""Issue #12 end to end: a kimi prompt that cannot reach kimi.

kimi passes its prompt as one argv element, so over the OS limit the exec
fails before kimi starts. The run must refuse that friend at preflight,
before a run directory exists, and -- if one gets through anyway -- must not
send it the larger judging prompt in the next round.

Only the executable is substituted, and the stand-in is never run: every
case here stops before or at exec.
"""

import json
from pathlib import Path
import subprocess
import sys

from e2e_helpers import AF, _env
import pytest

pytestmark = pytest.mark.posix_only(reason="the agent stand-ins use a POSIX shebang")

KIMI_STUB = "#!/bin/sh\necho 'kimi stand-in must never run in these tests' >&2\nexit 3\n"
# Disables only the preflight, to model a prompt that got past it (a
# resumed run, or an exec that fails for the size of the whole argv).
NO_PREFLIGHT = (
    "import sys; import afriend.dispatch as d; d.LINUX_MAX_ARG_STRLEN = 1 << 40; "
    "d.os.sysconf = lambda _k: 1 << 40; "
    "from afriend.cli import main; sys.exit(main(sys.argv[1:]))"
)


def _setup(tmp_path: Path, size: int) -> tuple[dict[str, str], Path]:
    env = _env()
    home = tmp_path / "home"
    home.mkdir()
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / "config"))
    executable = Path(env["PATH"]) / "kimi"
    executable.write_text(KIMI_STUB)
    executable.chmod(0o700)
    artifact = tmp_path / "big.md"
    line = "The service retries a failed write three times.\n"
    artifact.write_text("# Design\n\n" + line * (size // len(line) + 1))
    return env, artifact


def _af(env, tmp_path, artifact, *args, preflight=True):
    entry = [str(AF)] if preflight else ["-c", NO_PREFLIGHT]
    return subprocess.run(
        [
            sys.executable,
            *entry,
            "run",
            str(artifact),
            "--out",
            str(tmp_path / "runs"),
            "--qualification-policy",
            "distinct-sessions",
            "--no-progress",
            *args,
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        cwd=tmp_path,
    )


def _meta(tmp_path):
    run_dir = next((tmp_path / "runs").glob("run-*"))
    return json.loads((run_dir / "run.json").read_text())


KIMI = ("--friend", "kimi:assumptions:kimi-k3-1-pro", "--allow-external-tools=kimi")


def test_a_kimi_prompt_over_the_cap_is_refused_before_the_run_exists(tmp_path):
    env, artifact = _setup(tmp_path, 1_500_000)
    result = _af(env, tmp_path, artifact, "--mode", "report", *KIMI, "--allow-unsandboxed-friend")

    assert result.returncode != 0
    assert "kimi-assumptions-0" in result.stderr
    assert "bytes" in result.stderr
    assert "smaller artifact" in result.stderr
    assert not (tmp_path / "runs").exists() or not list((tmp_path / "runs").glob("run-*"))


def test_the_refused_friend_is_dropped_and_the_rest_of_the_roster_runs(tmp_path):
    env, artifact = _setup(tmp_path, 1_500_000)
    result = _af(
        env,
        tmp_path,
        artifact,
        "--mode",
        "report",
        *KIMI,
        "--friend",
        "fake:good",
        "--allow-unsandboxed-friend",
    )

    assert result.returncode == 0, result.stderr
    meta = _meta(tmp_path)
    assert {row["cli"] for row in meta["roster"]} == {"fake"}
    assert any(
        "kimi-assumptions-0" in note and "refused before dispatch" in note
        for note in meta["downgrades"]
    ), meta["downgrades"]


def test_require_friends_fails_before_paying_for_the_others(tmp_path):
    env, artifact = _setup(tmp_path, 1_500_000)
    result = _af(
        env,
        tmp_path,
        artifact,
        "--mode",
        "report",
        *KIMI,
        "--friend",
        "fake:good",
        "--require-friends",
        "2",
        "--allow-unsandboxed-friend",
    )

    assert result.returncode != 0
    assert "--require-friends" in result.stderr
    assert not list((tmp_path / "runs").glob("run-*")) if (tmp_path / "runs").exists() else True


def test_an_e2big_friend_is_not_sent_the_judging_prompt(tmp_path):
    """The safety net. 1.5 MB in one element exceeds Linux's per-element cap
    and macOS's ARG_MAX, so the kernel refuses kimi's exec in round 1."""
    env, artifact = _setup(tmp_path, 1_500_000)
    result = _af(
        env,
        tmp_path,
        artifact,
        "--mode",
        "crossexam",
        *KIMI,
        "--friend",
        "fake:judge_uphold_a",
        "--friend",
        "fake:judge_uphold_b",
        "--allow-unsandboxed-friend",
        preflight=False,
    )

    meta = _meta(tmp_path)
    kimi_rows = [row for row in meta["friends"] if row["cli"] == "kimi"]
    round_one = [row for row in kimi_rows if row["round"] == 1]
    assert round_one and "Argument list too long" in round_one[0]["status"], kimi_rows
    later = [row for row in kimi_rows if row["round"] > 1]
    assert later, (kimi_rows, result.stderr)
    assert all(row["status"].startswith("skipped") for row in later), later
    assert any("deterministic" in note for note in meta["downgrades"]), meta["downgrades"]
