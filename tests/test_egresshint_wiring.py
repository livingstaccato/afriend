"""A detected blocked port travels from the friend's result to run.json,
report.md and `afriend status` -- and widens nothing on the way."""

import json
from pathlib import Path
import shutil
import sys

import pytest
from test_status import _args, _run

from afriend import egresshint, netpolicy, report, runmeta_contract
from afriend.adapters import Capability, FriendSpec
from afriend.commands import status
from afriend.errors import UsageError
from afriend.normalize import NormalizeResult
from afriend.rounds import persist_result
from afriend.runstore import RunStore
from afriend.spawn import SpawnResult

HINT = (
    "network: a connection to port 8080 was blocked by the egress policy; "
    "allow it with --allow-port 8080 (this run) or "
    "afriend providers set-ports pi 8080 (kept)"
)
# REAL capture (Node under the Landlock launcher); see test_egresshint.py.
NODE_DENIAL = "Error: connect EACCES 127.0.0.1:8080 - Local (0.0.0.0:0)\n"


def _spec() -> FriendSpec:
    return FriendSpec(
        name="pi-ops-0", cli="pi", lens="ops", model=None, effort=None, scope="doc", timeout=30
    )


def _outcome(*, failed: bool, blocked: tuple[int, ...] = (8080,)) -> SpawnResult:
    result = SpawnResult(
        argv=["pi"],
        exit_code=1 if failed else 0,
        stdout="" if failed else '{"no_findings": true}',
        stderr=NODE_DENIAL,
        duration_s=0.1,
        timed_out=False,
        result=NormalizeResult(
            None if failed else {"findings": None, "no_findings": True}, [], not failed
        ),
        failure_reason="exit 1" if failed else None,
        orphans_suspected=False,
    )
    result.os_confined = True
    result.network_egress = netpolicy.LANDLOCK
    result.allowed_ports = (53, 443)
    result.blocked_ports = blocked
    return result


def _persist(tmp_path, outcome):
    store = RunStore(tmp_path, "run-egress")
    capability = Capability(schema=False, readonly=True, effort="none", external_tools="none")
    return persist_result(store, 1, _spec(), capability, outcome, "exec", None)


def test_a_failed_friend_row_records_its_blocked_ports(tmp_path):
    row = _persist(tmp_path, _outcome(failed=True))
    assert row["blocked_ports"] == [8080]
    # The status line keeps its validated shape; the hint is rendered from
    # the structured field, so a resume still accepts the row.
    assert row["status"].startswith("failed: exit 1 (stderr: ")
    assert runmeta_contract.normalize_friend_rows([row], {"pi-ops-0"})[0]["blocked_ports"] == [8080]


def test_a_successful_or_undetected_friend_row_has_no_field(tmp_path):
    assert "blocked_ports" not in _persist(tmp_path / "a", _outcome(failed=False))
    assert "blocked_ports" not in _persist(tmp_path / "b", _outcome(failed=True, blocked=()))


def _row(**extra):
    return {
        "name": "pi-ops-0",
        "cli": "pi",
        "round": 1,
        "status": "failed: exit 1",
        "model": None,
        "effort": None,
        "network_egress": "landlock",
        "allowed_ports": [53, 443],
        **extra,
    }


def test_run_json_loads_rows_with_and_without_blocked_ports():
    old = runmeta_contract.normalize_friend_rows([_row()], {"pi-ops-0"})
    assert "blocked_ports" not in old[0]
    new = runmeta_contract.normalize_friend_rows([_row(blocked_ports=[80, 8080])], {"pi-ops-0"})
    assert new[0]["blocked_ports"] == [80, 8080]


@pytest.mark.parametrize(
    "bad",
    [
        [0],
        [65536],
        ["8080"],
        [True],
        "8080",
        [],
        [8080, 8080],
        [9000, 8080],
        [443],  # already allowed: the filter cannot have refused it
        [1, 2, 3, 4, 5],
    ],
)
def test_run_json_rejects_malformed_blocked_ports(bad):
    with pytest.raises(UsageError, match="blocked_ports"):
        runmeta_contract.normalize_friend_rows([_row(blocked_ports=bad)], {"pi-ops-0"})


def test_run_json_rejects_blocked_ports_on_a_friend_that_did_not_fail():
    with pytest.raises(UsageError, match="blocked_ports"):
        runmeta_contract.normalize_friend_rows(
            [_row(status="ok", blocked_ports=[8080])], {"pi-ops-0"}
        )


def test_run_json_rejects_blocked_ports_without_a_filtered_network():
    with pytest.raises(UsageError, match="blocked_ports"):
        runmeta_contract.normalize_friend_rows(
            [_row(network_egress="unfiltered", blocked_ports=[8080])], {"pi-ops-0"}
        )


def test_report_shows_the_hint_beside_the_failure():
    text = "\n".join(report._friends_section_lines({"friends": [_row(blocked_ports=[8080])]}))
    assert f"failed: exit 1; {HINT} |" in text


def test_report_warns_about_metadata_when_the_port_is_80():
    text = "\n".join(report._friends_section_lines({"friends": [_row(blocked_ports=[80])]}))
    assert "allowing 80 re-admits the cloud metadata service (169.254.169.254)" in text


def test_report_without_blocked_ports_is_unchanged():
    text = "\n".join(report._friends_section_lines({"friends": [_row()]}))
    assert "network: a connection" not in text


def _status_run(root: Path, friend: dict) -> None:
    run = _run(root)
    meta = json.loads((run / "run.json").read_text(encoding="utf-8"))
    meta["friends"] = [friend]
    (run / "run.json").write_text(json.dumps(meta), encoding="utf-8")


def test_status_names_the_blocked_port_and_how_to_allow_it(tmp_path, capsys):
    root = tmp_path / "runs"
    _status_run(root, _row(blocked_ports=[8080]))
    assert status.cmd_status(_args("run-status", out=root)) == 0
    assert f"  {HINT}" in capsys.readouterr().out.splitlines()
    assert status.cmd_status(_args("run-status", out=root, json_output=True)) == 0
    rows = json.loads(capsys.readouterr().out)["friends"]["rows"]
    assert rows[0]["blocked_ports"] == [8080]


@pytest.mark.parametrize("bad", [["8080"], [0], "8080", [True], [8080, "x"]])
def test_status_ignores_a_tampered_blocked_ports_value(tmp_path, capsys, bad):
    root = tmp_path / "runs"
    _status_run(root, _row(blocked_ports=bad))
    assert status.cmd_status(_args("run-status", out=root, json_output=True)) == 0
    rows = json.loads(capsys.readouterr().out)["friends"]["rows"]
    assert "blocked_ports" not in rows[0]


def test_status_without_blocked_ports_prints_no_hint(tmp_path, capsys):
    root = tmp_path / "runs"
    _status_run(root, _row())
    assert status.cmd_status(_args("run-status", out=root)) == 0
    assert "network: a connection" not in capsys.readouterr().out


# --- Through the real dispatch, under the real Landlock launcher ----------------


_CLIENTS = {
    # A Node client prints `connect EACCES <addr>:<port>` on its own.
    "node": "exec node -e \"require('net').connect(PORT,'127.0.0.1')"
    ".on('error',e=>{console.error(String(e));process.exit(1)})\"",
    # curl prints the denial only with -v.
    "curl": "exec curl -sv --max-time 5 http://127.0.0.1:PORT/",
}


@pytest.mark.sandbox
@pytest.mark.posix_only(reason="Landlock and bwrap exist only on Linux")
@pytest.mark.parametrize("client", sorted(_CLIENTS))
def test_a_real_blocked_connect_is_detected_through_dispatch(tmp_path, client):
    """End to end: a friend whose CLI connects to a port outside its
    allowlist fails, and dispatch records that port -- and only suggests
    it: the allowlist the friend ran under is unchanged."""
    from test_netconfine import _real_landlock_or_skip
    from test_sandbox import _spec_for, _unconfinable_adapter

    from afriend import dispatch

    _real_landlock_or_skip()
    binary = shutil.which(client)
    if binary is None or not binary.startswith("/usr/"):
        pytest.skip(f"no system {client} visible inside the sandbox")
    script = tmp_path / "friend-cli"
    script.write_text("#!/bin/sh\n" + _CLIENTS[client].replace("PORT", "8080") + "\n")
    script.chmod(0o755)
    registry = {"unconfinable": _unconfinable_adapter(binary=str(script))}
    prompt = tmp_path / "p.prompt"
    prompt.write_text("hi")
    _spec, _cap, outcome, _policy = dispatch._dispatch(
        _spec_for(), tmp_path, registry, None, prompt, tmp_path / "s.json"
    )
    assert outcome.failure_reason is not None, outcome.stderr
    assert outcome.network_egress == netpolicy.LANDLOCK
    assert 8080 not in outcome.allowed_ports
    assert outcome.blocked_ports == (8080,), outcome.stderr


def test_dispatch_leaves_blocked_ports_empty_for_a_friend_that_succeeded(tmp_path, monkeypatch):
    """A friend that answered gets no hint even if its stderr mentions a
    refused connect on the way (a retried fallback, a probe)."""
    from test_sandbox import _spec_for, _unconfinable_adapter

    from afriend import dispatch

    def _fake_run(argv, *_a, **_k):
        result = _outcome(failed=False, blocked=())
        result.argv = argv
        return result

    monkeypatch.setattr(dispatch, "run_process", _fake_run)
    registry = {"unconfinable": _unconfinable_adapter(binary=sys.executable)}
    prompt = tmp_path / "p.prompt"
    prompt.write_text("hi")
    _spec, _cap, outcome, _policy = dispatch._dispatch(
        _spec_for(), tmp_path, registry, None, prompt, tmp_path / "s.json"
    )
    assert outcome.blocked_ports == ()


def test_a_failed_friend_row_records_its_providers_configured_ports(tmp_path):
    outcome = _outcome(failed=True)
    outcome.allowed_ports = (53, 443, 11434)
    outcome.provider_ports = (11434,)
    row = _persist(tmp_path, outcome)
    assert row["provider_ports"] == [11434]
    assert runmeta_contract.normalize_friend_rows([row], {"pi-ops-0"})[0]["provider_ports"] == [
        11434
    ]


def test_no_provider_ports_field_without_blocked_ports(tmp_path):
    outcome = _outcome(failed=True, blocked=())
    outcome.provider_ports = (11434,)
    assert "provider_ports" not in _persist(tmp_path, outcome)


@pytest.mark.parametrize("bad", [[0], ["11434"], "11434", [11434, 11434], [9999]])
def test_run_json_rejects_malformed_provider_ports(bad):
    """Configured ports were allowed, so each must be in allowed_ports."""
    with pytest.raises(UsageError, match="provider_ports"):
        runmeta_contract.normalize_friend_rows(
            [_row(allowed_ports=[53, 443, 11434], blocked_ports=[8080], provider_ports=bad)],
            {"pi-ops-0"},
        )


def test_run_json_rejects_provider_ports_without_blocked_ports():
    with pytest.raises(UsageError, match="provider_ports"):
        runmeta_contract.normalize_friend_rows(
            [_row(allowed_ports=[53, 443, 11434], provider_ports=[11434])], {"pi-ops-0"}
        )


def test_report_and_status_keep_the_providers_configured_ports(tmp_path, capsys):
    row = _row(allowed_ports=[53, 443, 11434], blocked_ports=[8080], provider_ports=[11434])
    text = "\n".join(report._friends_section_lines({"friends": [row]}))
    assert "afriend providers set-ports pi 8080,11434 (kept)" in text
    root = tmp_path / "runs"
    _status_run(root, row)
    assert status.cmd_status(_args("run-status", out=root)) == 0
    assert "afriend providers set-ports pi 8080,11434 (kept)" in capsys.readouterr().out


@pytest.mark.posix_only(
    reason="Windows has no OS sandbox, so the unconfinable friend is refused before dispatch"
)
def test_dispatch_records_only_the_providers_own_configured_ports(tmp_path, monkeypatch):
    """Not the run's --allow-port nor the all-provider defaults: those are not
    in the provider's set-ports list, so they must not be written into it."""
    from test_sandbox import _spec_for, _unconfinable_adapter

    from afriend import dispatch, egresshint
    from afriend.authority import AuthorityPolicy

    def _fake_run(argv, *_a, **_k):
        result = _outcome(failed=True)
        result.argv = argv
        return result

    monkeypatch.setattr(dispatch, "run_process", _fake_run)
    monkeypatch.setattr(egresshint, "for_outcome", lambda _o: (8080,))
    authority = AuthorityPolicy(
        run_net_ports=(9000,), user_net_ports=(("*", (8443,)), ("unconfinable", (11434,)))
    )
    registry = {"unconfinable": _unconfinable_adapter(binary=sys.executable)}
    prompt = tmp_path / "p.prompt"
    prompt.write_text("hi")
    _spec, _cap, outcome, _policy = dispatch._dispatch(
        _spec_for(),
        tmp_path,
        registry,
        None,
        prompt,
        tmp_path / "s.json",
        authority_policy=authority,
    )
    assert outcome.blocked_ports == (8080,)
    assert outcome.provider_ports == (11434,)


@pytest.mark.parametrize("spans", [[["8000", "9000"]], [[None, 9000]], [[8000.5, 9000]]])
def test_a_non_integer_range_endpoint_is_ignored_not_a_type_error(spans):
    """`recorded` re-derives the hint from a row nothing may have validated;
    a hand-edited range used to raise TypeError comparing str and int."""
    row = _row(blocked_ports=[8080], allowed_port_ranges=spans)
    assert egresshint.check_recorded(row) is not None
    assert egresshint.recorded(row) == ()
