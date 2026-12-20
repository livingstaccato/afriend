"""Bare `afriend` prints a home screen: the friends on this machine, what a
plain run would do with them, and the commands to reach for.

It used to print only argparse's usage line. The screen reads the same survey
`afriend doctor` prints, so most tests here hand it a fake survey; one goes
through the real probe with faked executables, as the doctor tests do.
"""

import io
import json
import os
from pathlib import Path
import re

import pytest
from test_host_neutral import _verified_deny_probe  # noqa: F401  # the deny-probe shim

from afriend import __version__
from afriend.cli import main
from afriend.commandhelp import COMMAND_HELP, HOME_COMMANDS
from afriend.commands import doctor as doctor_module, home


def _row(name, state, *, schema="enforced", readonly=True, model=None, where="", reason=""):
    return {
        "name": name,
        "state": state,
        "output_schema": schema,
        "readonly": readonly,
        "model": model,
        "where": where,
        "reason": reason,
    }


ROSTER = str(Path.home() / ".config" / "afriend" / "roster.toml")
BLOCKED_REASON = (
    "agy cannot deny external tools; grant them with "
    "`afriend providers grant-external-tools agy` or pass --allow-external-tools agy"
)

ROWS = [
    _row("zeta", "unavailable", where="http://127.0.0.1:11434/api/generate"),
    _row("agy", "disabled", reason="disabled by provider policy"),
    _row("claude", "host-excluded", reason="excluded because it is the detected host"),
    _row("pi", "ready", schema="prompt-only", model="verda/kimi"),
    _row("opencode", "ready", schema="prompt-only", readonly=False, model="verda/kimi"),
    _row("codex", "ready"),
    _row("lmstudio", "reachable-unconfigured", where="http://127.0.0.1:1234/v1"),
    _row("agy2", "policy-blocked", reason=BLOCKED_REASON),
    _row("kimi", "unavailable", reason="executable 'kimi' was not found"),
]


def _run_check(ok=True, **overrides):
    check = {
        "ok": ok,
        "exit_code": 0 if ok else 3,
        "mode": "report",
        "profile": "quick",
        "roster_source": ROSTER if ok else None,
        "friends": ["codex-assumptions", "pi-kimi-ops"] if ok else [],
        "refusal": None if ok else "no usable friends after readiness filtering",
        "downgrades": [],
    }
    check.update(overrides)
    return check


def _survey(rows=ROWS, host="claude", **check):
    return {
        "host": host,
        "friends": rows,
        "usable": sum(row["state"] == "ready" for row in rows),
        "host_only_fallback": None,
        "host_only_fallback_blocked": None,
        "network": {
            "egress": "landlock",
            "base_ports": [53, 443],
            "default_ports": [],
            "provider_ports": {},
        },
        "run_check": _run_check(**check),
    }


@pytest.fixture
def fake_survey(monkeypatch):
    holder = {"survey": _survey()}
    monkeypatch.setattr(doctor_module, "survey", lambda _args: holder["survey"])
    monkeypatch.delenv("NO_COLOR", raising=False)
    return holder


def _bare(capsys, *argv):
    code = main(list(argv))
    return code, capsys.readouterr().out


def _friend_lines(out):
    block = out.split("Friends on this machine", 1)[1].split("\n\n", 1)[0]
    return [line for line in block.splitlines()[1:] if line.startswith("  ") and line[2] != " "]


def test_bare_afriend_lists_every_friend_with_a_short_label(fake_survey, capsys):
    code, out = _bare(capsys)

    assert code == 0
    assert out.startswith(f"afriend {__version__} — send a spec, plan or diff")
    assert "Friends on this machine  (host: claude, detected)" in out
    lines = _friend_lines(out)
    labels = [line.split()[0] for line in lines]
    names = [line[13:].split()[0] for line in lines]
    # Ready first (by name), then the rest in a fixed order.
    assert labels == ["ready", "ready", "ready", "needs", "blocked", "host", "off", "missing",
                      "missing"]  # fmt: skip
    assert names == ["codex", "opencode", "pi", "lmstudio", "agy2", "claude", "agy", "kimi", "zeta"]
    assert "  ready      codex      schema enforced   read-only\n" in out
    assert "  ready      opencode   schema prompt     model verda/kimi\n" in out
    assert "  ready      pi         schema prompt     read-only   model verda/kimi\n" in out
    assert "left out (you're running inside it) — add with --fresh-host-worker" in out
    assert "disabled — enable: afriend providers enable agy" in out
    assert "zeta       http://127.0.0.1:11434 not reachable" in out
    assert "executable 'kimi' was not found" in out
    assert "afriend providers models lmstudio" in out


def test_a_policy_block_keeps_doctors_grant_hint_and_lines_stay_short(fake_survey, capsys):
    _, out = _bare(capsys)

    joined = " ".join(out.split())
    assert "`afriend providers grant-external-tools agy`" in joined
    assert all(len(line) <= home.WIDTH for line in out.splitlines())


def test_the_planned_run_and_commands_are_shown(fake_survey, capsys):
    _, out = _bare(capsys)

    assert "A plain `afriend run FILE` here would use:\n  codex-assumptions, pi-kimi-ops\n" in out
    roster = "~" + os.sep + str(Path(".config") / "afriend" / "roster.toml")
    assert (
        f"  mode report · profile quick · roster {roster} · egress landlock, ports 53,443\n" in out
    )
    for usage, text in HOME_COMMANDS:
        assert f"  {usage:<15} {text}\n" in out
    assert out.endswith("Next: afriend run docs/plan.md\n")
    assert "afriend -h lists every command, including runs, plan and context." in out


def test_a_refused_run_shows_the_reason_and_the_fix(fake_survey, capsys):
    fake_survey["survey"] = _survey(ok=False)
    code, out = _bare(capsys)

    assert code == 0
    assert "A plain `afriend run FILE` here would refuse (exit 3):" in out
    assert "  no usable friends after readiness filtering\n" in out
    assert "afriend init --guided" in out
    assert "would use:" not in out
    assert out.endswith("Next: afriend init --guided\n")


def test_no_ready_friend_still_exits_zero_and_points_at_setup(fake_survey, capsys):
    rows = [row for row in ROWS if row["state"] != "ready"]
    fake_survey["survey"] = _survey(rows=rows, host=None, ok=False)
    code, out = _bare(capsys)

    assert code == 0
    assert "Friends on this machine  (no host detected)" in out
    assert "No friend is ready here. `afriend init --guided` shows how to set one up." in out
    assert not [line for line in _friend_lines(out) if line.split()[0] == "ready"]


def test_downgrades_are_noted(fake_survey, capsys):
    fake_survey["survey"] = _survey(downgrades=["host-only: a fresh claude worker"])
    _, out = _bare(capsys)
    assert "  note: host-only: a fresh claude worker\n" in out


class _Tty(io.StringIO):
    def isatty(self):
        return True


def test_colour_only_on_a_tty_without_no_color(fake_survey, capsys, monkeypatch):
    _, plain = _bare(capsys)
    assert "\x1b[" not in plain

    tty = _Tty()
    monkeypatch.setattr("sys.stdout", tty)
    assert main([]) == 0
    coloured = tty.getvalue()
    assert "  \x1b[32mready     \x1b[0m codex" in coloured
    assert "\x1b[31mmissing   \x1b[0m" in coloured
    assert "\x1b[2mhost      \x1b[0m" in coloured
    # Only the labels are coloured: strip the codes and the text is the plain screen.
    stripped = coloured
    for code in ("\x1b[32m", "\x1b[31m", "\x1b[2m", "\x1b[0m"):
        stripped = stripped.replace(code, "")
    assert stripped == plain

    monkeypatch.setenv("NO_COLOR", "1")
    tty = _Tty()
    monkeypatch.setattr("sys.stdout", tty)
    assert main([]) == 0
    assert tty.getvalue() == plain


def test_json_carries_the_same_information(fake_survey, capsys):
    code, out = _bare(capsys, "--json")

    assert code == 0
    payload = json.loads(out)
    assert set(payload) == {"version", "host", "providers", "ready", "planned_run", "commands",
                            "next"}  # fmt: skip
    assert payload["version"] == __version__
    assert payload["host"] == "claude"
    assert payload["ready"] == 3
    first = payload["providers"][0]
    assert set(first) == {"name", "state", "label", "schema", "readonly", "model", "where", "hint"}
    assert first == {
        "name": "codex",
        "state": "ready",
        "label": "ready",
        "schema": "enforced",
        "readonly": True,
        "model": None,
        "where": None,
        "hint": None,
    }
    disabled = next(entry for entry in payload["providers"] if entry["name"] == "agy")
    assert disabled["label"] == "off"
    assert "afriend providers enable agy" in disabled["hint"]
    plan = payload["planned_run"]
    assert plan["ok"] is True
    assert plan["friends"] == ["codex-assumptions", "pi-kimi-ops"]
    assert plan["ports"] == [53, 443]
    assert plan["roster_source"].startswith("~")
    assert payload["commands"][0] == {"usage": "run FILE", "description": COMMAND_HELP["run"]}
    assert payload["next"] == "afriend run docs/plan.md"


def test_json_before_a_command_is_refused(capsys):
    with pytest.raises(SystemExit) as excinfo:
        main(["--json", "doctor"])
    assert excinfo.value.code == 2
    assert "--json before a command" in capsys.readouterr().err


def test_help_describes_every_command(capsys, monkeypatch):
    monkeypatch.setenv("COLUMNS", "200")
    with pytest.raises(SystemExit) as excinfo:
        main(["-h"])
    assert excinfo.value.code == 0
    out = capsys.readouterr().out
    for name, text in COMMAND_HELP.items():
        # Older Pythons put a long command name on its own line, help below it.
        assert re.search(rf"^ +{name}\s+{re.escape(text)}$", out, re.MULTILINE), name


def test_tilde_abbreviates_only_the_home_directory():
    inside = Path.home() / "x" / "y.toml"
    assert home._tilde(str(inside)) == "~" + os.sep + str(Path("x") / "y.toml")
    assert home._tilde(str(Path.home())) == "~"
    assert home._tilde(None) is None
    outside = str(Path(Path.home().anchor) / "elsewhere-afriend-test" / "r.toml")
    assert home._tilde(outside) == outside


def test_the_real_probe_feeds_the_home_screen(monkeypatch, capsys):
    """No fake survey: the same readiness probe doctor uses, with only the
    adapter executables faked, so the two stay one answer."""
    from afriend.adapters import load_adapters
    from afriend.paths import ADAPTER_DIR
    from afriend.providerconfig import ProviderPolicy, ProviderSetting

    registry = load_adapters(ADAPTER_DIR)
    monkeypatch.setattr(doctor_module, "load_adapters", lambda _path: registry)
    monkeypatch.setattr(
        doctor_module.providerconfig,
        "load",
        lambda *_a, **_k: ProviderPolicy(
            {name: ProviderSetting(enabled=True) for name in registry}
        ),
    )
    real_which = doctor_module.execresolve.safe_which
    monkeypatch.setattr(
        doctor_module.execresolve,
        "safe_which",
        lambda name: (
            str(Path("/usr/bin") / name)
            if name in ("claude", "codex", "omp")
            else real_which(name)
            if name == "git"
            else None
        ),
    )
    monkeypatch.setenv("AF_NO_HTTP_DISCOVERY", "1")
    monkeypatch.setenv("CLAUDECODE", "1")

    code, out = _bare(capsys)
    assert code == 0
    states = {line[13:].split()[0]: line.split()[0] for line in _friend_lines(out)}
    assert states["claude"] == "host"
    assert states["codex"] == "ready"
    assert states["omp"] == "ready"
    assert states["kimi"] == "missing"
    assert "Friends on this machine  (host: claude, detected)" in out

    code, out = _bare(capsys, "--json")
    payload = json.loads(out)
    assert code == 0
    assert payload["host"] == "claude"
    by_name = {entry["name"]: entry for entry in payload["providers"]}
    assert by_name["claude"]["state"] == "host-excluded"
    assert by_name["codex"]["schema"] == "enforced"
