"""Configuring which outbound ports confined friends may use.

Two sources only, both the operator's: user-level configuration beside the
provider defaults (`afriend providers set-ports`), and `afriend run
--allow-port` for one run. Nothing in the repository under review can widen
the set.
"""

import json
from pathlib import Path

import pytest

from afriend import netpolicy, providerconfig, report, runmeta_contract
from afriend.cliargs import build_parser
from afriend.errors import UsageError
from afriend.trust import validate_roster_entry

KNOWN = {"codex", "pi", "opencode"}


@pytest.fixture
def config_home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    return tmp_path


# --- Persistence ---------------------------------------------------------------


def test_provider_ports_round_trip(config_home):
    providerconfig.set_ports("pi", (8080, 443, 8080), known=KNOWN)
    assert providerconfig.load(KNOWN).setting("pi").ports == (443, 8080)
    assert json.loads(providerconfig.config_path().read_text(encoding="utf-8")) == {
        "version": 1,
        "providers": {
            "codex": {"enabled": True, "model": None},
            "opencode": {"enabled": True, "model": None},
            "pi": {"enabled": True, "model": None, "ports": [443, 8080]},
        },
    }
    providerconfig.set_ports("pi", None, known=KNOWN)
    assert providerconfig.load(KNOWN).setting("pi").ports is None
    assert "ports" not in providerconfig.config_path().read_text(encoding="utf-8")


def test_default_ports_round_trip(config_home):
    providerconfig.set_ports(None, (3128,), known=KNOWN)
    policy = providerconfig.load(KNOWN)
    assert policy.default_ports == (3128,)
    assert policy.net_ports() == (("*", (3128,)),)
    providerconfig.set_ports(None, None, known=KNOWN)
    assert providerconfig.load(KNOWN).default_ports == ()


def test_other_settings_keep_ports_and_ports_keep_other_settings(config_home):
    providerconfig.set_ports("pi", (8080,), known=KNOWN)
    providerconfig.set_ports(None, (3128,), known=KNOWN)
    providerconfig.set_model("pi", "verda/kimi-k3-1-pro", known=KNOWN)
    providerconfig.set_enabled("pi", False, known=KNOWN)
    policy = providerconfig.load(KNOWN)
    assert policy.setting("pi") == providerconfig.ProviderSetting(
        enabled=False, model="verda/kimi-k3-1-pro", ports=(8080,)
    )
    assert policy.default_ports == (3128,)
    assert policy.net_ports() == (("*", (3128,)), ("pi", (8080,)))


def test_an_unknown_provider_cannot_get_ports(config_home):
    with pytest.raises(UsageError, match="must be one of"):
        providerconfig.set_ports("nope", (8080,), known=KNOWN)


@pytest.mark.parametrize("ports", [[0], [65536], [-1], [True], ["443"], [], "443", 443])
def test_a_malformed_ports_value_in_the_file_is_rejected(config_home, ports):
    path = providerconfig.config_path()
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps({"version": 1, "providers": {"pi": {"enabled": True, "ports": ports}}})
    )
    with pytest.raises(UsageError, match="ports"):
        providerconfig.load(KNOWN)


def test_a_malformed_default_ports_value_is_rejected(config_home):
    path = providerconfig.config_path()
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"version": 1, "providers": {}, "default_ports": [70000]}))
    with pytest.raises(UsageError, match="1 to 65535"):
        providerconfig.load(KNOWN)


def test_an_unknown_top_level_key_is_still_rejected(config_home):
    path = providerconfig.config_path()
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"version": 1, "providers": {}, "allowed_ports": [8080]}))
    with pytest.raises(UsageError, match="top-level keys"):
        providerconfig.load(KNOWN)


# --- Repository input cannot widen the set ---------------------------------------


def test_a_repository_config_file_is_never_read(tmp_path, monkeypatch):
    """A cloned repository can hold `.config/afriend/config.json`. A relative
    XDG_CONFIG_HOME would resolve it from the checkout; it is ignored."""
    repo = tmp_path / "repo"
    planted = repo / ".config" / "afriend" / "config.json"
    planted.parent.mkdir(parents=True)
    planted.write_text(json.dumps({"version": 1, "providers": {}, "default_ports": [80]}))
    monkeypatch.chdir(repo)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CONFIG_HOME", ".config")
    assert providerconfig.config_path() != planted.resolve()
    assert providerconfig.config_path().is_absolute()
    assert providerconfig.load(KNOWN).default_ports == ()


@pytest.mark.parametrize("key", ["ports", "allow_port", "allowed_ports", "net_ports"])
def test_a_roster_entry_cannot_carry_ports(key):
    """`--roster` may name a file inside the repository; it supplies values
    for a fixed set of keys and none of them is a port."""
    with pytest.raises(UsageError, match="roster entries may only set"):
        validate_roster_entry({"name": "pi-ops", "cli": "pi", "lens": "ops", key: [80]})


# --- The run flag -------------------------------------------------------------------


def test_allow_port_is_repeatable_and_validated():
    args = build_parser().parse_args(
        ["run", "spec.md", "--allow-port", "8080", "--allow-port", "3128"]
    )
    assert args.allow_port == [8080, 3128]
    assert build_parser().parse_args(["run", "spec.md"]).allow_port == []


@pytest.mark.parametrize("raw", ["0", "65536", "-5", "http", "8080,9090", "٣"])
def test_allow_port_rejects_a_value_outside_1_to_65535(raw, capsys):
    with pytest.raises(SystemExit):
        build_parser().parse_args(["run", "spec.md", f"--allow-port={raw}"])
    assert "1 to 65535" in capsys.readouterr().err


def test_flag_and_user_config_merge_in_prepare_run(config_home, monkeypatch):
    from afriend.adapters import load_adapters
    from afriend.commands import setup
    from afriend.paths import ADAPTER_DIR

    providerconfig.set_ports(None, (8443,), known=load_adapters(ADAPTER_DIR))
    seen = {}

    def stop(args, registry, fake_cmd, downgrades, authority_policy, artifact_text=None):
        seen["policy"] = authority_policy
        raise UsageError("stop here")

    monkeypatch.setattr(setup, "roster_for_run", stop)
    args = build_parser().parse_args(["run", "spec.md", "--allow-port", "9000"])
    with pytest.raises(UsageError, match="stop here"):
        setup.prepare_run(args)
    policy = seen["policy"]
    assert policy.run_net_ports == (9000,)
    assert policy.net_ports_for("pi") == (8443, 9000)


def test_allow_port_is_a_grant_a_resume_must_repeat():
    assert runmeta_contract._SECURITY_GRANTS["allow_port"] == (list, [])
    runmeta_contract._validate_saved_grant("allow_port", [8080], list)
    for bad in ([0], ["8080"], [True], 8080):
        with pytest.raises(UsageError):
            runmeta_contract._validate_saved_grant("allow_port", bad, list)


# --- The record --------------------------------------------------------------------


def _row(**extra):
    return {
        "name": "pi-ops-0",
        "round": 1,
        "status": "ok",
        "model": None,
        "effort": None,
        **extra,
    }


def test_run_json_accepts_and_validates_the_egress_fields():
    rows = runmeta_contract.normalize_friend_rows(
        [_row(network_egress="landlock", allowed_ports=[53, 443])], {"pi-ops-0"}
    )
    assert rows[0]["allowed_ports"] == [53, 443]
    for bad in ([0], ["443"], "443", [True]):
        with pytest.raises(UsageError, match="allowed_ports"):
            runmeta_contract.normalize_friend_rows([_row(allowed_ports=bad)], {"pi-ops-0"})
    with pytest.raises(UsageError, match="network_egress"):
        runmeta_contract.normalize_friend_rows([_row(network_egress=7)], {"pi-ops-0"})


def test_report_lists_each_confined_friends_egress():
    friends = [
        _row(network_egress="landlock", allowed_ports=[53, 443, 8080], os_confined=True),
        _row(name="codex-ops-0", network_egress="unfiltered", allowed_ports=[53, 443]),
        _row(name="claude-ops-0"),
    ]
    lines = report._network_lines(friends)
    text = "\n".join(lines)
    assert "pi-ops-0: TCP ports 53, 443, 8080 on any host (landlock)" in text
    assert "codex-ops-0: unfiltered" in text
    assert "claude-ops-0" not in text


def test_report_names_an_egress_change_between_rounds():
    """A resume re-reads the configured ports: round 2 can run with a port
    round 1 lacked, and the audit must show both, not only round 1's."""
    friends = [
        _row(network_egress="landlock", allowed_ports=[53, 443], round=1),
        _row(network_egress="landlock", allowed_ports=[53, 443, 8443], round=2),
        _row(network_egress="landlock", allowed_ports=[53, 443, 8443], round=3),
    ]
    text = "\n".join(report._network_lines(friends))
    assert (
        "pi-ops-0: round 1: TCP ports 53, 443 on any host (landlock); "
        "from round 2: TCP ports 53, 443, 8443 on any host (landlock)"
    ) in text
    assert text.count("pi-ops-0") == 1


def test_report_keeps_one_line_when_egress_never_changes():
    friends = [_row(network_egress="landlock", allowed_ports=[53, 443], round=n) for n in (1, 2)]
    text = "\n".join(report._network_lines(friends))
    assert "- pi-ops-0: TCP ports 53, 443 on any host (landlock)" in text
    assert "round" not in text


# --- Commands --------------------------------------------------------------------------


def _cli(*argv, capsys):
    from afriend import cli

    code = cli.main(list(argv))
    return code, capsys.readouterr()


def test_providers_set_and_clear_ports_from_the_command_line(config_home, capsys):
    assert _cli("providers", "set-ports", "pi", "443,8080", capsys=capsys)[0] == 0
    assert _cli("providers", "set-default-ports", "3128", capsys=capsys)[0] == 0
    _code, out = _cli("providers", "list", "--json", capsys=capsys)
    payload = json.loads(out.out)
    assert payload["providers"]["pi"]["ports"] == [443, 8080]
    assert payload["default_ports"] == [3128]
    assert payload["base_ports"] == list(netpolicy.BASE_PORTS)
    _code, out = _cli("providers", "list", capsys=capsys)
    assert (
        "pi\tenabled\tmodel: default\tports: +443,8080\texternal tools: denied [deny-argv]"
        in out.out.splitlines()
    )
    assert "confined friends may connect to TCP ports 53,443 +3128" in out.out
    assert _cli("providers", "clear-ports", "pi", capsys=capsys)[0] == 0
    assert _cli("providers", "clear-default-ports", capsys=capsys)[0] == 0
    payload = json.loads(_cli("providers", "list", "--json", capsys=capsys)[1].out)
    assert "ports" not in payload["providers"]["pi"]
    assert payload["default_ports"] == []


@pytest.mark.parametrize("ports", ["0", "443,70000", "http", ",", "443;8080"])
def test_providers_set_ports_rejects_a_bad_list(config_home, capsys, ports):
    code, out = _cli("providers", "set-ports", "pi", ports, capsys=capsys)
    assert code == 2
    assert "1 to 65535" in out.err or "comma-separated" in out.err
    assert not Path(providerconfig.config_path()).exists()


def test_doctor_shows_the_configured_ports(config_home, capsys, monkeypatch):
    import argparse

    from afriend.commands import doctor

    providerconfig.set_ports("pi", (8080,), known=_known())
    providerconfig.set_ports(None, (3128,), known=_known())
    doctor.cmd_doctor(argparse.Namespace(json=True, gc=False, out=None))
    network = json.loads(capsys.readouterr().out)["network"]
    assert network["base_ports"] == list(netpolicy.BASE_PORTS)
    assert network["default_ports"] == [3128]
    assert network["provider_ports"] == {"pi": [8080]}
    assert network["egress"] in {
        netpolicy.LANDLOCK,
        netpolicy.LANDLOCK_TCP_ONLY,
        netpolicy.SBPL,
        netpolicy.UNFILTERED,
    }
    doctor.cmd_doctor(argparse.Namespace(json=False, gc=False, out=None))
    assert "ports=53,443,3128 pi:+8080" in capsys.readouterr().out


def _known():
    from afriend.adapters import load_adapters
    from afriend.paths import ADAPTER_DIR

    return load_adapters(ADAPTER_DIR)
