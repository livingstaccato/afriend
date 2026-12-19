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

HOSTS = ["codex", "claude", "opencode", "omp", "kimi"]
MARKERS = {
    "codex": "CODEX_SESSION_ID",
    "claude": "CLAUDECODE",
    "opencode": "OPENCODE_SERVER_PASSWORD",
    "omp": "OMPCODE",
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
    # opencode and kimi cannot deny external tools, so under the default
    # deny-all authority they are policy-blocked as any friend, host or not;
    # the grant is the same one they need everywhere else.
    grants = [] if registry[host].external_tools in {"none", "deny-argv"} else [host]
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
