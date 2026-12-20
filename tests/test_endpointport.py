"""The configured endpoint's port stands in for an error that names none.

Captures are from real CLIs under the real Landlock launcher, with the model
endpoint on 127.0.0.1:18931 and only 443 allowed (2026-12-20): opencode 2.5.1
and kimi 2.5.0 both print a connection failure that names no port.
"""

import json

import pytest
from test_egresshint_wiring import _persist, _row

from afriend import egresshint, endpointport, netpolicy, report, runmeta_contract
from afriend.errors import UsageError
from afriend.normalize import NormalizeResult
from afriend.spawn import SpawnResult

OPENCODE_STDOUT = (
    '{"type":"error","timestamp":1797721671671,"sessionID":"ses_x","error":'
    '{"type":"provider.transport","message":"EACCES: Was there a typo in the url or port?"}}\n'
)
KIMI_STDOUT = (
    '{"role":"meta","type":"turn.step.retrying","failed_attempt":1,"next_attempt":2,'
    '"max_attempts":10,"delay_ms":563.7,"error_name":"APIConnectionError",'
    '"error_message":"Connection error."}\n'
)
CODEX_STDERR = "ERROR: Connection failed: error sending request\n"


def _outcome(stdout="", stderr="", *, failed=True, egress=netpolicy.LANDLOCK, allowed=(53, 443)):
    result = SpawnResult(
        argv=["opencode"],
        exit_code=1 if failed else 0,
        stdout=stdout,
        stderr=stderr,
        duration_s=0.1,
        timed_out=False,
        result=NormalizeResult(None, [], not failed),
        failure_reason="exit 1" if failed else None,
        orphans_suspected=False,
    )
    result.network_egress = egress
    result.allowed_ports = allowed
    return result


@pytest.mark.parametrize(
    ("stdout", "stderr"),
    [(OPENCODE_STDOUT, ""), (KIMI_STDOUT, ""), ("", CODEX_STDERR)],
)
def test_a_portless_connection_failure_takes_the_configured_port(stdout, stderr):
    outcome = _outcome(stdout, stderr)
    egresshint.annotate(outcome, (), endpoint_port=18931)
    assert outcome.blocked_ports == (18931,)
    assert outcome.blocked_ports_source == egresshint.FROM_CONFIG


def test_a_port_the_error_names_wins_over_the_configured_one():
    outcome = _outcome("", "Error: connect EACCES 127.0.0.1:8080 - Local (0.0.0.0:0)\n")
    egresshint.annotate(outcome, (), endpoint_port=18931)
    assert outcome.blocked_ports == (8080,)
    assert outcome.blocked_ports_source == ""


@pytest.mark.parametrize(
    "outcome",
    [
        _outcome(OPENCODE_STDOUT, failed=False),  # answered
        _outcome("some other failure"),  # no connection error
        _outcome(OPENCODE_STDOUT, egress="unfiltered"),  # nothing filtered it
        _outcome(OPENCODE_STDOUT, allowed=(53, 443, 18931)),  # already allowed
    ],
)
def test_no_configured_port_is_suggested_without_cause(outcome):
    egresshint.annotate(outcome, (), endpoint_port=18931)
    assert outcome.blocked_ports == ()


def test_no_configured_port_means_no_hint():
    outcome = _outcome(OPENCODE_STDOUT)
    egresshint.annotate(outcome, (), endpoint_port=None)
    assert outcome.blocked_ports == ()


def test_a_configured_port_inside_an_allowed_range_is_not_suggested():
    outcome = _outcome(OPENCODE_STDOUT)
    outcome.allowed_port_ranges = ((18000, 19000),)
    egresshint.annotate(outcome, (), endpoint_port=18931)
    assert outcome.blocked_ports == ()


def test_the_row_records_where_the_port_came_from_and_the_hint_says_so(tmp_path):
    outcome = _outcome(OPENCODE_STDOUT)
    egresshint.annotate(outcome, (), endpoint_port=18931)
    row = _persist(tmp_path, outcome)
    assert row["blocked_ports"] == [18931]
    assert row["blocked_ports_source"] == "config"
    loaded = runmeta_contract.normalize_friend_rows([row], {"pi-ops-0"})[0]
    hint = egresshint.row_hint(loaded)
    assert hint is not None
    assert "the endpoint its configuration names uses port 18931" in hint
    assert "--allow-port 18931" in hint
    text = "\n".join(report._friends_section_lines({"friends": [loaded]}))
    assert "configuration names uses port 18931" in text


@pytest.mark.parametrize(
    "extra",
    [
        {"blocked_ports_source": "config"},  # without blocked_ports
        {"blocked_ports": [8080], "blocked_ports_source": "stderr"},
        {"blocked_ports": [8080, 9090], "blocked_ports_source": "config"},
    ],
)
def test_run_json_rejects_a_malformed_source(extra):
    with pytest.raises(UsageError, match="blocked_ports_source"):
        runmeta_contract.normalize_friend_rows([_row(**extra)], {"pi-ops-0"})


def test_kimi_port_follows_the_model_to_its_provider(tmp_path):
    home = tmp_path / "kimi"
    home.mkdir()
    (home / "config.toml").write_text(
        'default_model = "k"\n'
        '[providers.self]\nbase_url = "http://10.0.0.5:8000/v1"\n'
        '[providers.cloud]\nbase_url = "https://api.example.test/v1"\n'
        '[models.k]\nprovider = "self"\n[models.c]\nprovider = "cloud"\n'
    )
    env = {"KIMI_CODE_HOME": str(home)}
    assert endpointport.configured_port("kimi", None, env) == 8000
    assert endpointport.configured_port("kimi", "c", env) == 443
    assert endpointport.configured_port("kimi", "missing", env) is None


def test_opencode_port_follows_the_provider_prefix(tmp_path):
    directory = tmp_path / "xdg" / "opencode"
    directory.mkdir(parents=True)
    (directory / "opencode.json").write_text(
        json.dumps(
            {
                "model": "self/m",
                "provider": {"self": {"options": {"baseURL": "http://127.0.0.1:18931/v1"}}},
            }
        )
    )
    env = {"XDG_CONFIG_HOME": str(tmp_path / "xdg")}
    assert endpointport.configured_port("opencode", None, env) == 18931
    assert endpointport.configured_port("opencode", "other/m", env) is None


def test_codex_port_follows_model_provider(tmp_path):
    home = tmp_path / "codex"
    home.mkdir()
    (home / "config.toml").write_text(
        'model_provider = "stub"\n[model_providers.stub]\nbase_url = "http://127.0.0.1:11434/v1"\n'
    )
    assert endpointport.configured_port("codex", None, {"CODEX_HOME": str(home)}) == 11434


@pytest.mark.parametrize("cli", ["kimi", "opencode", "codex", "pi"])
def test_an_unreadable_or_absent_configuration_is_no_port(tmp_path, cli):
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "config.toml").write_text("not = [toml")
    (bad / "opencode.json").write_text("{not json")
    env = {"KIMI_CODE_HOME": str(bad), "CODEX_HOME": str(bad), "OPENCODE_CONFIG_DIR": str(bad)}
    assert endpointport.configured_port(cli, None, env) is None


@pytest.mark.parametrize("url", ["", "not a url", "http://h:99999/", 42, "ftp://h/"])
def test_a_url_without_a_usable_port_is_none(url):
    assert endpointport.url_port(url) is None


@pytest.mark.sandbox
@pytest.mark.posix_only(reason="Landlock and bwrap exist only on Linux")
def test_a_real_portless_refusal_is_answered_with_the_configured_port(tmp_path, monkeypatch):
    """End to end under the real launcher: a friend that dials its endpoint on
    a port outside the allowlist and, like opencode, prints no port."""
    from test_netconfine import _real_landlock_or_skip
    from test_sandbox import _spec_for, _unconfinable_adapter

    from afriend import dispatch

    _real_landlock_or_skip()
    python = "/usr/bin/python3"
    script = tmp_path / "friend-cli"
    script.write_text(
        "#!" + python + "\n"
        "import socket, sys\n"
        "try:\n    socket.create_connection(('127.0.0.1', 18931), timeout=5)\n"
        "except OSError:\n"
        '    print(\'{"type":"error","error":{"type":"provider.transport",'
        '"message":"EACCES: Was there a typo in the url or port?"}}\')\n'
        "    sys.exit(1)\n"
    )
    script.chmod(0o755)
    monkeypatch.setitem(endpointport._READERS, "unconfinable", lambda _model, _env: 18931)
    registry = {"unconfinable": _unconfinable_adapter(binary=str(script))}
    prompt = tmp_path / "p.prompt"
    prompt.write_text("hi")
    _spec, _cap, outcome, _policy = dispatch._dispatch(
        _spec_for(), tmp_path, registry, None, prompt, tmp_path / "s.json"
    )
    assert outcome.failure_reason is not None, outcome.stderr
    assert outcome.network_egress == netpolicy.LANDLOCK
    assert 18931 not in outcome.allowed_ports
    assert outcome.blocked_ports == (18931,), (outcome.stdout, outcome.stderr)
    assert outcome.blocked_ports_source == egresshint.FROM_CONFIG
