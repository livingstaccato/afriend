"""Every host harness is first class, and the host-only machine still works.

afriend runs under Claude Code, Codex, OpenCode, oh-my-pi, Kimi Code,
Antigravity and others. One rule applies to all of them: the invoking host is
left out of its own roster unless `--include-self` adds it as an advisory
friend. Codex used to be the exception (included by default), so the same
machine behaved differently depending on which agent drove it.

When the host's own provider is the only one ready, `report` runs a fresh
worker of that provider as a recorded downgrade, and judging modes refuse with
remedies that work for that host.
"""

from dataclasses import replace
import json
from pathlib import Path
import shutil

import pytest

from afriend import adapters, execresolve, readiness, roster
from afriend.authority import AuthorityPolicy
from afriend.cliargs import build_parser
from afriend.commands import friends as friends_module
from afriend.errors import NoFriendsError
from afriend.paths import ADAPTER_DIR
from afriend.providerconfig import ProviderPolicy, ProviderSetting

HOSTS = ["codex", "claude", "opencode", "omp", "kimi", "agy"]
MARKERS = {
    "codex": "CODEX_SESSION_ID",
    "claude": "CLAUDECODE",
    "opencode": "OPENCODE_SERVER_PASSWORD",
    "omp": "OMPCODE",
    "agy": "ANTIGRAVITY_CONVERSATION_ID",
}


@pytest.fixture(autouse=True)
def _verified_deny_probe(monkeypatch):
    monkeypatch.setattr(
        readiness,
        "probe_deny_argv",
        lambda *_args: readiness.DenyProbeResult(True, "verified test shim"),
    )


@pytest.mark.parametrize("host", [*HOSTS, None])
def test_inclusion_rule_is_identical_for_every_host(host):
    assert readiness.effective_host_inclusion(host) is False
    assert readiness.effective_host_inclusion(host, None) is False
    assert readiness.effective_host_inclusion(host, True) is True
    assert readiness.effective_host_inclusion(host, False) is False


@pytest.mark.parametrize("host", HOSTS)
def test_discovery_treats_every_host_the_same(host):
    """With every CLI installed, the host's provider is the one left out --
    by default and with --exclude-self -- and --include-self marks it advisory.
    """
    registry = adapters.load_adapters(ADAPTER_DIR)
    env = {"AF_NO_HTTP_DISCOVERY": "1"}

    def which_all(name):
        return f"/usr/bin/{name}"

    def clis(include_self):
        return [
            (spec.cli, spec.independent)
            for spec in roster.resolve(
                registry,
                ["assumptions", "ops"],
                env,
                which_all,
                include_self=include_self,
                host_provider=host,
                authority_policy=None,
            )
        ]

    default = clis(None)
    assert host not in {cli for cli, _ in default}
    assert default == clis(False)
    included = clis(True)
    assert (host, False) in included


def _only(monkeypatch, host):
    """A machine where the host's provider is the only one installed."""
    registry = adapters.load_adapters(ADAPTER_DIR)
    monkeypatch.setattr(
        friends_module.providerconfig,
        "load",
        lambda *_a, **_k: ProviderPolicy(
            {name: ProviderSetting(enabled=name == host, model=None) for name in registry}
        ),
    )
    real_git = shutil.which("git")
    monkeypatch.setattr(
        friends_module.execresolve,
        "safe_which",
        lambda name: real_git if name == "git" else f"/usr/bin/{name}" if name == host else None,
    )
    # `execresolve` caches the git lookup for the process; restore whatever
    # it held so this file cannot leave a stale answer for later tests.
    monkeypatch.setattr(execresolve, "_git_cache", execresolve._git_cache)
    monkeypatch.setenv("AF_NO_HTTP_DISCOVERY", "1")
    if host in MARKERS:
        monkeypatch.setenv(MARKERS[host], "session")
    return registry


def _args(tmp_path, host, *extra):
    artifact = tmp_path / "spec.md"
    artifact.write_text("# spec\n")
    return build_parser().parse_args(
        ["run", str(artifact), "--out", str(tmp_path / "runs"), "--host-provider", host, *extra]
    )


@pytest.mark.parametrize("host", HOSTS)
def test_host_only_report_runs_a_fresh_worker_as_a_recorded_downgrade(monkeypatch, tmp_path, host):
    registry = _only(monkeypatch, host)
    downgrades: list[str] = []
    # agy cannot deny external tools, so under the default deny-all authority
    # it is policy-blocked as any friend, host or not; the grant is the same
    # one it needs everywhere else.
    denies = {"none", "deny-argv", "isolated-config"}
    grants = [] if registry[host].external_tools in denies else [host]
    args = _args(tmp_path, host, *(f"--allow-external-tools={name}" for name in grants))

    resolved, specs = friends_module.roster_for_run(
        args, registry, None, downgrades, AuthorityPolicy.from_grants(grants, registry)
    )

    assert [spec.cli for spec in specs] == [host]
    worker = specs[0]
    assert worker.fresh_host_worker is True
    assert worker.independent is True
    assert worker.host_self_review is False
    assert resolved.effective_include_self is False
    assert any(
        note.startswith(f"host-only fallback: {host} is the only ready provider")
        for note in downgrades
    )


@pytest.mark.parametrize("mode", ["crossexam", "gate", "loop"])
@pytest.mark.parametrize("host", ["codex", "claude"])
def test_host_only_judging_refuses_naming_the_ways_out(monkeypatch, tmp_path, host, mode):
    registry = _only(monkeypatch, host)

    with pytest.raises(NoFriendsError) as excinfo:
        friends_module.roster_for_run(_args(tmp_path, host, "--mode", mode), registry, None, [])
    message = str(excinfo.value)

    assert excinfo.value.exit_code == 3
    assert f"the only ready provider is {host}" in message
    assert f"--friend {host}:" in message
    assert "--fresh-host-worker" in message
    assert "--qualification-policy distinct-sessions" in message
    assert f"provider other than {host}" in message
    assert "--mode report" in message
    assert not (tmp_path / "runs").exists()


@pytest.mark.parametrize("host", ["codex", "claude"])
def test_the_named_remedy_actually_qualifies(monkeypatch, tmp_path, host):
    registry = _only(monkeypatch, host)
    args = _args(
        tmp_path,
        host,
        "--mode",
        "crossexam",
        "--friend",
        f"{host}:assumptions",
        "--friend",
        f"{host}:ops",
        "--fresh-host-worker",
        "--qualification-policy",
        "distinct-sessions",
    )

    resolved, _specs = friends_module.roster_for_run(args, registry, None, [])

    assert resolved.qualification is not None
    assert resolved.qualification.qualified is True


@pytest.mark.parametrize("host", ["codex", "claude"])
def test_exclude_self_keeps_strict_exclusion_on_a_host_only_machine(monkeypatch, tmp_path, host):
    registry = _only(monkeypatch, host)

    with pytest.raises(NoFriendsError, match=f"the only ready provider is {host}"):
        friends_module.roster_for_run(_args(tmp_path, host, "--exclude-self"), registry, None, [])


@pytest.mark.parametrize("host", ["codex", "claude"])
def test_host_only_report_records_the_downgrade_in_run_json_and_report(monkeypatch, tmp_path, host):
    """A whole report run, in process. Readiness and roster resolution are
    real; only the dispatched process is swapped for the repo's fake friend,
    so no model is called."""
    from e2e_helpers import _env

    from afriend import cli

    registry = _only(monkeypatch, host)
    for name, value in _env().items():
        if name != "AF_NO_HTTP_DISCOVERY":
            monkeypatch.setenv(name, value)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    original = friends_module.resolve_friends

    def dispatch_to_fake(*args, **kwargs):
        resolved = original(*args, **kwargs)
        resolved.specs = [replace(spec, cli="fake") for spec in resolved.specs]
        return resolved

    monkeypatch.setattr(friends_module, "resolve_friends", dispatch_to_fake)
    monkeypatch.setattr(friends_module, "validate_resume_capabilities", lambda *_a, **_k: None)
    monkeypatch.setattr(adapters, "load_adapters", lambda *_a, **_k: registry)

    assert cli.cmd_run(_args(tmp_path, host)) == 0

    run_dir = next((tmp_path / "runs").iterdir())
    meta = json.loads((run_dir / "run.json").read_text())
    assert meta["detected_host"] == host
    assert meta["effective_include_self"] is False
    assert any(note.startswith(f"host-only fallback: {host}") for note in meta["downgrades"])
    rows = [row for row in meta["friends"] if row["name"] == f"{host}-assumptions"]
    assert rows and all(row["fresh_host_worker"] is True for row in rows)
    report = Path(run_dir / "report.md").read_text()
    assert f"host-only fallback: {host}" in report


# --- A configured roster is a deliberate selection --------------------------
#
# The user-level roster names providers that are not installed here, and the
# host's own provider is the one CLI on the machine. `run` keeps the roster
# (it is the operator's choice) and refuses -- so doctor must not promise a
# fallback, and the refusal must name the host's provider as the way out.

UNAVAILABLE_ROSTER = """
[[friend]]
name = "codex-assumptions"
cli  = "codex"
lens = "assumptions"

[[friend]]
name = "pi-kimi-ops"
cli  = "pi"
lens = "ops"
"""


def _user_roster(monkeypatch, tmp_path, text):
    config = tmp_path / "xdg"
    (config / "afriend").mkdir(parents=True)
    path = config / "afriend" / "roster.toml"
    path.write_text(text, encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    return path


def _doctor(monkeypatch, capsys, host, also_ready=(), *, json_output=True, **flags):
    import argparse

    from afriend.commands import doctor as doctor_module

    registry = adapters.load_adapters(ADAPTER_DIR)
    monkeypatch.setattr(doctor_module, "load_adapters", lambda _path: registry)
    monkeypatch.setattr(
        doctor_module.providerconfig,
        "load",
        lambda *_a, **_k: ProviderPolicy(
            {name: ProviderSetting(enabled=True) for name in registry}
        ),
    )
    real_which = doctor_module.execresolve.safe_which
    # Only adapter binaries are faked. `git` resolves for real: its lookup is
    # cached for the process, so a None seen here would break every later
    # test in this worker that runs git.
    monkeypatch.setattr(
        doctor_module.execresolve,
        "safe_which",
        lambda name: (
            f"/usr/bin/{name}"
            if name in (host, *also_ready)
            else real_which(name)
            if name == "git"
            else None
        ),
    )
    monkeypatch.setenv("AF_NO_HTTP_DISCOVERY", "1")
    monkeypatch.setenv(MARKERS[host], "session")
    namespace = argparse.Namespace(json=json_output, gc=False, out=None, profile=None, mode=None)
    for name, value in flags.items():
        setattr(namespace, name, value)
    code = doctor_module.cmd_doctor(namespace)
    out = capsys.readouterr().out
    return code, json.loads(out) if json_output else out


@pytest.mark.parametrize("host", ["codex", "claude"])
def test_doctor_does_not_promise_a_fallback_the_roster_will_not_take(
    monkeypatch, capsys, tmp_path, host
):
    path = _user_roster(
        monkeypatch,
        tmp_path,
        UNAVAILABLE_ROSTER.replace('"codex"', '"omp"').replace("codex-", "omp-"),
    )

    code, payload = _doctor(monkeypatch, capsys, host)

    assert payload["host_only_fallback"] is None
    assert f"names no {host} entry" in payload["host_only_fallback_blocked"]
    assert str(path) in payload["host_only_fallback_blocked"]
    assert f"--friend {host}:LENS --fresh-host-worker" in payload["host_only_fallback_blocked"]
    assert code == 3


def test_doctor_reports_the_fallback_when_the_roster_names_the_host(monkeypatch, capsys, tmp_path):
    _user_roster(
        monkeypatch,
        tmp_path,
        UNAVAILABLE_ROSTER + '\n[[friend]]\nname = "claude-red"\ncli  = "claude"\nlens = "red"\n',
    )

    code, payload = _doctor(monkeypatch, capsys, "claude")

    assert payload["host_only_fallback"] == "claude"
    assert payload["host_only_fallback_blocked"] is None
    assert code == 0


def test_doctor_exit_follows_the_roster_not_any_ready_provider(monkeypatch, capsys, tmp_path):
    """A roster naming only unavailable providers, beside some OTHER ready
    non-host provider: `run` keeps the roster and exits 3, so doctor must too
    -- it used to count omp as usable and exit 0.
    """
    roster_text = UNAVAILABLE_ROSTER.replace('"codex"', '"opencode"').replace("codex-", "oc-")
    _user_roster(monkeypatch, tmp_path, roster_text)

    code, payload = _doctor(monkeypatch, capsys, "claude", also_ready=("omp",))

    assert payload["usable"] >= 1
    assert payload["run_check"]["ok"] is False
    assert payload["run_check"]["exit_code"] == 3
    assert "no usable friends from roster" in payload["run_check"]["refusal"]
    assert code == 3


def test_doctor_refuses_a_roster_naming_an_ungranted_uncontrolled_provider(
    monkeypatch, capsys, tmp_path
):
    """`run` refuses a roster entry whose external tools cannot be denied
    before it probes readiness (exit 2); doctor reports that same refusal.
    """
    _user_roster(
        monkeypatch, tmp_path, '[[friend]]\nname = "agy-red"\ncli  = "agy"\nlens = "red"\n'
    )

    code, payload = _doctor(monkeypatch, capsys, "claude", also_ready=("omp", "agy"))

    assert payload["run_check"]["exit_code"] == 2
    assert "afriend providers allow-external-tools agy" in payload["run_check"]["refusal"]
    assert code == 2


def test_doctor_names_the_friends_a_plain_run_would_dispatch(monkeypatch, capsys, tmp_path):
    _user_roster(
        monkeypatch,
        tmp_path,
        UNAVAILABLE_ROSTER + '\n[[friend]]\nname = "omp-red"\ncli  = "omp"\nlens = "red"\n',
    )

    code, payload = _doctor(monkeypatch, capsys, "claude", also_ready=("omp",))

    assert payload["run_check"]["ok"] is True
    assert payload["run_check"]["friends"] == ["omp-red"]
    assert payload["run_check"]["roster_source"].endswith("roster.toml")
    assert code == 0


@pytest.mark.parametrize(
    ("mode", "expected"),
    [
        ("report", "--friend claude:assumptions --fresh-host-worker"),
        ("crossexam", "--fresh-host-worker --qualification-policy distinct-sessions"),
    ],
)
def test_a_roster_with_nothing_ready_names_the_hosts_provider(
    monkeypatch, tmp_path, mode, expected
):
    path = _user_roster(monkeypatch, tmp_path, UNAVAILABLE_ROSTER)
    registry = adapters.load_adapters(ADAPTER_DIR)
    monkeypatch.setattr(
        friends_module.providerconfig,
        "load",
        lambda *_a, **_k: ProviderPolicy(
            {name: ProviderSetting(enabled=True) for name in registry}
        ),
    )
    monkeypatch.setattr(
        friends_module.execresolve,
        "safe_which",
        lambda name: "/usr/bin/claude" if name == "claude" else None,
    )
    monkeypatch.setenv("AF_NO_HTTP_DISCOVERY", "1")
    monkeypatch.setenv("CLAUDECODE", "1")

    with pytest.raises(NoFriendsError) as excinfo:
        friends_module.roster_for_run(_args(tmp_path, "claude", "--mode", mode), registry, None, [])
    message = str(excinfo.value)

    # The roster is kept, not silently replaced by the host...
    assert "no usable friends from roster after readiness filtering" in message
    # ...and the refusal says what would work on this machine.
    assert "The host's own provider, claude, is ready" in message
    assert expected in message
    assert f"edit or remove {path}" in message


def test_an_unready_friend_list_names_the_hosts_provider(monkeypatch, tmp_path):
    registry = _only(monkeypatch, "claude")
    args = _args(tmp_path, "claude", "--friend", "codex:ops")

    with pytest.raises(NoFriendsError) as excinfo:
        friends_module.roster_for_run(args, registry, None, [])
    message = str(excinfo.value)

    assert "explicit friend preflight failed" in message
    assert "--friend claude:" in message
    assert "--fresh-host-worker" in message
    assert "name a ready provider with --friend" in message


# --- Antigravity's agent marks the commands it runs -------------------------
#
# Measured on agy 1.6.1: a command run by the agent sees
# ANTIGRAVITY_CONVERSATION_ID and ANTIGRAVITY_TRAJECTORY_ID. Kimi Code 2.5.0
# exports no variable of its own, so hostprocess.py finds it among the parent
# processes instead (Linux and macOS; Windows still needs `--host-provider kimi`).


@pytest.mark.parametrize("marker", ["ANTIGRAVITY_CONVERSATION_ID", "ANTIGRAVITY_TRAJECTORY_ID"])
def test_an_antigravity_agent_shell_is_detected_as_the_agy_host(marker):
    assert readiness.detect_host({marker: "c0ffee"}) == "agy"


def test_a_harness_started_from_an_agy_agent_shell_is_the_nearer_host():
    env = {"ANTIGRAVITY_CONVERSATION_ID": "c0ffee", "CLAUDECODE": "1"}

    assert readiness.detect_host(env) == "claude"


def test_kimi_has_no_environment_marker():
    assert "kimi" not in readiness.HOST_ENV_MARKERS.values()
    assert readiness.detect_host({"KIMI_CODE_HOME": "/home/me/.kimi-code"}) is None
    assert readiness.detect_host({}, host_provider="kimi") == "kimi"
