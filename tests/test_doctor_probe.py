"""`afriend doctor --probe` runs one small confined review through each friend.

Readiness is a lookup: the executable exists and policy admits it. Five
providers once read `ready` here and all five then failed the moment they ran
confined (a resolver socket the sandbox did not allow, an install the read
grants missed, state the CLI wanted to lock). The probe is the launch itself.
"""

import argparse
import json
from pathlib import Path

import pytest

from afriend.commands import doctor, doctorprobe
from afriend.errors import AfError


def _fake_run(friends, code=0, durations=None):
    """Stand in for `afriend run`: write the run.json (and .meta files) it leaves."""
    seen: dict[str, object] = {}

    def run(args: argparse.Namespace) -> int:
        seen["args"] = args
        seen["artifact"] = Path(args.artifact).read_text(encoding="utf-8")
        run_dir = Path(args.out) / "run-1"
        run_dir.mkdir(parents=True)
        (run_dir / "run.json").write_text(json.dumps({"friends": friends}), encoding="utf-8")
        for name, seconds in (durations or {}).items():
            meta = run_dir / "round-1" / f"{name}.meta"
            meta.parent.mkdir(parents=True, exist_ok=True)
            meta.write_text(
                f"argv=['x']\nexit=0\nduration_s={seconds:.2f}\ntimed_out=False\n", encoding="utf-8"
            )
        print(run_dir)
        return code

    return run, seen


def test_the_probe_is_one_report_round_and_names_who_answered(monkeypatch, capsys):
    run, seen = _fake_run(
        [
            {"name": "codex-assumptions-0", "cli": "codex", "status": "ok", "os_confined": True,
             "model": None},
            {"name": "pi-ops-1", "cli": "pi", "os_confined": True, "model": "verda/glm-5-4",
             "status": "failed: exit 1 (stderr: EPERM: operation not permitted, mkdir "
                       "'/h/.pi/agent/auth.json.lock'; full text in round-1/pi-ops-1.err)"},
        ],
        code=1,
    )  # fmt: skip
    monkeypatch.setattr(doctorprobe, "cmd_run", run)

    result = doctorprobe.probe(profile=None, timeout=60, pass_env=["VERDA_API_KEY"])

    args = seen["args"]
    assert args.mode == "report"
    assert args.timeout == 60
    assert args.pass_env == ["VERDA_API_KEY"]
    assert "idempotency" in seen["artifact"]
    assert result["refusal"] is None
    assert [(row["provider"], row["ok"]) for row in result["friends"]] == [
        ("codex", True),
        ("pi", False),
    ]
    assert "auth.json.lock" in result["friends"][1]["status"]
    # The run it points into no longer exists.
    assert "full text in" not in result["friends"][1]["status"]
    # The run's own output is not doctor's.
    assert capsys.readouterr().out == ""
    # A probe is not a review: it leaves no run behind.
    assert not Path(args.out).exists()


def test_each_friend_reports_how_long_it_took(monkeypatch):
    run, _seen = _fake_run(
        [
            {"name": "codex-a-0", "cli": "codex", "status": "ok", "os_confined": True, "model": None,
             "round": 1},
            {"name": "pi-o-1", "cli": "pi", "os_confined": True, "model": None,
             "status": "failed: exit 1", "round": 1},
        ],
        durations={"codex-a-0": 75.4, "pi-o-1": 3.2},
    )  # fmt: skip
    monkeypatch.setattr(doctorprobe, "cmd_run", run)

    result = doctorprobe.probe(profile=None, timeout=60, pass_env=[])

    assert [row["duration_s"] for row in result["friends"]] == [75.4, 3.2]
    assert doctorprobe.lines(result)[:2] == [
        "probe: codex-a-0 (codex) answered, OS-confined in 1m15s",
        "probe: pi-o-1 (pi) failed: exit 1 in 3s",
    ]


def test_a_friend_the_runner_refused_before_launch_has_no_duration(monkeypatch):
    run, _seen = _fake_run(
        [{"name": "codex-a-0", "cli": "codex", "status": "failed: no sandbox", "model": None,
          "round": 1}],
    )  # fmt: skip
    monkeypatch.setattr(doctorprobe, "cmd_run", run)

    result = doctorprobe.probe(profile=None, timeout=60, pass_env=[])

    assert result["friends"][0]["duration_s"] is None
    assert doctorprobe.lines(result)[0] == "probe: codex-a-0 (codex) failed: no sandbox"


def test_a_run_that_is_refused_is_reported_not_raised(monkeypatch):
    def refuse(_args):
        raise AfError("no usable friend found", 3)

    monkeypatch.setattr(doctorprobe, "cmd_run", refuse)

    result = doctorprobe.probe(profile=None, timeout=60, pass_env=[])

    assert result == {"friends": [], "refusal": "no usable friend found"}


def test_the_lines_say_which_friend_cannot_run_confined():
    lines = doctorprobe.lines(
        {
            "refusal": None,
            "friends": [
                {"name": "codex-a-0", "provider": "codex", "model": None, "ok": True,
                 "confined": True, "status": "ok"},
                {"name": "pi-o-1", "provider": "pi", "model": "verda/glm-5-4", "ok": False,
                 "confined": True, "status": "failed: exit 1"},
            ],
        }
    )  # fmt: skip

    assert lines == [
        "probe: codex-a-0 (codex) answered, OS-confined",
        "probe: pi-o-1 (pi, verda/glm-5-4) failed: exit 1",
        "probe: 1 of 2 friends answered a test review; a friend that failed here fails a run",
    ]


@pytest.mark.parametrize(("friends_ok", "expected"), [(True, 0), (False, 1)])
def test_doctor_runs_the_probe_only_when_asked_and_fails_with_it(
    monkeypatch, capsys, friends_ok, expected
):
    calls: list[dict] = []

    def probe(**kwargs):
        calls.append(kwargs)
        return {
            "refusal": None,
            "friends": [
                {"name": "codex-a-0", "provider": "codex", "model": None, "ok": friends_ok,
                 "confined": True, "status": "ok" if friends_ok else "failed: exit 1"}
            ],
        }  # fmt: skip

    monkeypatch.setattr(doctor.doctorprobe, "probe", probe)
    monkeypatch.setattr(
        doctor,
        "survey",
        lambda _args: {
            "friends": [], "usable": [], "host_only_fallback": None,
            "host_only_fallback_blocked": None, "chat_hosts": [],
            "network": {"base_ports": [53, 443], "default_ports": [], "provider_ports": {},
                        "egress": "sbpl", "non_tcp": None},
            "run_check": {"ok": True, "exit_code": 0, "mode": "report", "profile": "quick",
                          "friends": ["codex-a"], "roster_source": None, "refusal": None},
        },
    )  # fmt: skip
    monkeypatch.setenv("AFRIEND_SKILLS_CHECK", "0")
    base = {"json": False, "gc": False, "out": None, "chat": False, "profile": None, "mode": None}

    assert doctor.cmd_doctor(argparse.Namespace(**base, probe=False)) == 0
    assert calls == []
    capsys.readouterr()

    code = doctor.cmd_doctor(
        argparse.Namespace(**base, probe=True, probe_timeout=90, pass_env=["K"])
    )

    assert code == expected
    assert calls == [{"profile": None, "timeout": 90, "pass_env": ["K"]}]
    assert "probe: codex-a-0 (codex)" in capsys.readouterr().out
