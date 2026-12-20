"""Network confinement of OS-confined friends.

The unit tests check the pieces: the Landlock ruleset, the launcher's argv,
which ports a friend's environment admits, the downgrade a kernel without
Landlock records, and the macOS profile text. The tests at the bottom run a
real probe through the real wrapped argv, because the claim being made is
that a confined friend cannot reach the X server or a loopback service, and
that claim is only worth making if something tried.
"""

import ctypes
import errno
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys

import pytest

from afriend import netconfine, netpolicy, sandbox
from afriend.authority import AuthorityPolicy


@pytest.fixture
def support(monkeypatch):
    """Pin what `linux_support()` reports, and leave the real cache clean."""
    real = netpolicy.linux_support

    def pin(abi, egress, reason=None):
        monkeypatch.setattr(
            netpolicy, "linux_support", lambda: netpolicy.LinuxSupport(abi, egress, reason)
        )

    yield pin
    real.cache_clear()


@pytest.fixture
def policy(tmp_path):
    workdir = tmp_path / "iso"
    workdir.mkdir()
    return sandbox.SandboxPolicy(workdir=workdir)


# --- The ruleset ------------------------------------------------------------


@pytest.mark.parametrize("machine", ["x86_64", "aarch64", "arm64", "riscv64", "ppc64le", "s390x"])
def test_generic_architectures_use_the_generic_syscall_numbers(machine):
    assert netconfine.syscall_numbers(machine) == (444, 445, 446)


@pytest.mark.parametrize("machine", ["mips", "mips64", "alpha", "ia64", "sparc64", ""])
def test_an_unknown_architecture_has_no_syscall_numbers(machine):
    assert netconfine.syscall_numbers(machine) is None


def test_an_unknown_architecture_reports_no_landlock():
    assert netconfine.abi_version("mips") == 0


def test_abi_6_handles_tcp_connect_and_scopes_abstract_sockets_and_signals():
    attr, size = netconfine.ruleset_attr(6)
    assert attr.handled_access_fs == 0
    assert attr.handled_access_net == netconfine.LANDLOCK_ACCESS_NET_CONNECT_TCP == 2
    assert attr.scoped == (
        netconfine.LANDLOCK_SCOPE_ABSTRACT_UNIX_SOCKET | netconfine.LANDLOCK_SCOPE_SIGNAL
    )
    assert attr.scoped == 3
    assert size == ctypes.sizeof(attr) == 24


def test_abi_4_filters_tcp_and_passes_the_struct_size_an_older_kernel_knows():
    attr, size = netconfine.ruleset_attr(4)
    assert attr.handled_access_net == 2
    assert attr.scoped == 0
    assert size == 16


def test_abi_3_cannot_filter_tcp():
    with pytest.raises(OSError, match="ABI 3"):
        netconfine.ruleset_attr(3)


def test_the_launcher_parses_ports_and_the_command_after_the_separator():
    ports, command = netconfine.parse_args(
        ["--allow-port", "443", "--allow-port", "3128", "--", "/usr/bin/bwrap", "--x"]
    )
    assert ports == [443, 3128]
    assert command == ["/usr/bin/bwrap", "--x"]


@pytest.mark.parametrize(
    "argv",
    [
        ["--allow-port", "0", "--", "true"],
        ["--allow-port", "65536", "--", "true"],
        ["--allow-port", "-1", "--", "true"],
        ["--allow-port", "http", "--", "true"],
        ["--allow-port"],
        ["--allow-port", "443"],
        ["--allow-port", "443", "--"],
        ["--other", "--", "true"],
    ],
)
def test_the_launcher_refuses_a_malformed_invocation(argv):
    with pytest.raises(ValueError):
        netconfine.parse_args(argv)


def test_the_launcher_refuses_to_exec_when_it_cannot_restrict(monkeypatch, capsys):
    """The run already recorded that this friend's network is filtered;
    exec'ing it unfiltered would make that record false."""

    def broken(_ports, machine=None):
        raise OSError("landlock_restrict_self: Operation not permitted")

    monkeypatch.setattr(netconfine, "restrict", broken)
    monkeypatch.setattr(os, "execv", lambda *_: pytest.fail("exec'd an unrestricted friend"))
    assert netconfine.main(["--allow-port", "443", "--", "/bin/true"]) == netconfine.EXIT_REFUSED
    assert "refusing to start the friend" in capsys.readouterr().err


# --- Ports ------------------------------------------------------------------


def test_the_base_set_is_https_and_dns_only():
    assert netpolicy.allowed_ports({}) == (53, 443)


@pytest.mark.parametrize(
    ("env", "port"),
    [
        ({"HTTPS_PROXY": "http://proxy.corp:3128"}, 3128),
        ({"https_proxy": "http://proxy.corp:3129"}, 3129),
        ({"Http_Proxy": "proxy.corp:8080"}, 8080),
        ({"ALL_PROXY": "socks5h://proxy.corp"}, 1080),
        ({"all_proxy": "socks5://user:pw@[::1]:9050"}, 9050),
        ({"HTTP_PROXY": "http://proxy.corp"}, 80),
    ],
)
def test_a_proxy_in_the_friends_environment_adds_its_port(env, port):
    assert port in netpolicy.allowed_ports(env)


@pytest.mark.parametrize(
    "env",
    [
        {"HTTPS_PROXY": "http://proxy.corp:notaport"},
        {"HTTPS_PROXY": "http://proxy.corp:99999"},
        {"HTTPS_PROXY": "   "},
        {"NO_PROXY": "proxy.corp:3128"},
        {"MY_HTTPS_PROXY": "http://proxy.corp:3128"},
    ],
)
def test_an_unusable_or_unrelated_variable_adds_nothing(env):
    assert netpolicy.allowed_ports(env) == netpolicy.BASE_PORTS


def test_configured_ports_join_the_set():
    assert netpolicy.allowed_ports({}, (8080, 443)) == (53, 443, 8080)


def test_only_a_loopback_proxy_is_reallowed_on_localhost():
    env = {
        "HTTPS_PROXY": "http://127.0.0.1:3128",
        "HTTP_PROXY": "http://localhost:8118",
        "ALL_PROXY": "socks5://proxy.corp:1080",
    }
    assert netpolicy.loopback_proxy_ports(env) == (3128, 8118)


@pytest.mark.parametrize("raw", ["0", "65536", "-1", "443x", "", "4 43", True, 0, 70000])
def test_a_port_outside_1_to_65535_is_a_usage_error(raw):
    from afriend.errors import UsageError

    with pytest.raises(UsageError, match="1 to 65535"):
        netpolicy.parse_port(raw, source="test")


def test_a_port_list_is_sorted_and_deduplicated():
    assert netpolicy.parse_port_list("8080, 443,8080", source="test") == (443, 8080)


def test_the_run_flag_global_and_provider_ports_all_reach_the_right_friend():
    policy = AuthorityPolicy(
        run_net_ports=(9000,),
        user_net_ports=(("*", (8443,)), ("pi", (8080,)), ("codex", (7000,))),
    )
    assert policy.net_ports_for("pi") == (8080, 8443, 9000)
    assert policy.net_ports_for("codex") == (7000, 8443, 9000)
    assert policy.net_ports_for("opencode") == (8443, 9000)


def test_port_80_is_flagged_because_it_admits_cloud_metadata():
    assert "169.254.169.254" in netpolicy.egress_summary(netpolicy.LANDLOCK, (80, 443))
    assert "169.254.169.254" not in netpolicy.egress_summary(netpolicy.LANDLOCK, (443,))


# --- Wiring -----------------------------------------------------------------


def test_a_supported_kernel_puts_the_launcher_in_front_of_bwrap(support, policy):
    support(8, netpolicy.LANDLOCK)
    policy = sandbox.SandboxPolicy(workdir=policy.workdir, net_ports=(443, 3128))
    wrapped = sandbox.wrap(["mycli"], sandbox.BWRAP, policy)
    launcher = str(Path(netconfine.__file__).resolve())
    separator = wrapped.index("--")
    assert wrapped[:separator] == [
        sys.executable,
        "-I",
        launcher,
        "--allow-port",
        "443",
        "--allow-port",
        "3128",
    ]
    assert Path(wrapped[separator + 1]).name == sandbox.BWRAP
    assert wrapped[-1] == "mycli"


def test_tcp_only_landlock_still_wraps(support, policy):
    support(5, netpolicy.LANDLOCK_TCP_ONLY, "no scope")
    assert sandbox.wrap(["mycli"], sandbox.BWRAP, policy)[1] == "-I"


def test_without_landlock_bwrap_runs_unwrapped(support, policy):
    support(0, netpolicy.UNFILTERED, "no Landlock")
    wrapped = sandbox.wrap(["mycli"], sandbox.BWRAP, policy)
    assert Path(wrapped[0]).name == sandbox.BWRAP


def test_the_launcher_runs_isolated_by_path_and_ignores_a_hostile_cwd(tmp_path):
    """`-I <path>` keeps the friend's working directory -- a checkout of the
    code under review -- off sys.path. A planted `ctypes.py` there must not
    run. Works for any install layout because nothing from afriend is
    imported by the launcher."""
    (tmp_path / "ctypes.py").write_text("raise SystemExit('planted module ran')\n")
    (tmp_path / "platform.py").write_text("raise SystemExit('planted module ran')\n")
    launcher = Path(netconfine.__file__).resolve()
    result = subprocess.run(
        [sys.executable, "-I", str(launcher), "--allow-port", "443"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        env={**os.environ, "PYTHONPATH": str(tmp_path)},
        timeout=30,
    )
    assert "planted module ran" not in result.stderr
    assert result.returncode == netconfine.EXIT_REFUSED
    assert "expected `-- COMMAND" in result.stderr


def test_the_launcher_imports_nothing_from_afriend():
    source = Path(netconfine.__file__).read_text(encoding="utf-8")
    assert "from ." not in source
    assert "import afriend" not in source


@pytest.mark.parametrize(
    ("abi", "egress", "must_name"),
    [
        (0, netpolicy.UNFILTERED, ["169.254.169.254", "loopback", "X11"]),
        (5, netpolicy.LANDLOCK_TCP_ONLY, ["abstract UNIX sockets", "X11"]),
    ],
)
def test_a_kernel_without_full_landlock_records_what_stays_reachable(
    support, monkeypatch, abi, egress, must_name
):
    import argparse

    from test_sandbox import _spec_for, _unconfinable_adapter

    from afriend.commands.confinement import confinement_downgrades

    support(abi, egress, f"Landlock ABI {abi}")
    monkeypatch.setattr(sandbox, "detect", lambda *a, **k: sandbox.BWRAP)
    spec = _spec_for()
    downgrades: list[str] = []
    args = argparse.Namespace(pass_env=[], allow_unsandboxed_friend=False)
    confinement_downgrades(args, [spec], {"unconfinable": _unconfinable_adapter()}, downgrades)
    network = [note for note in downgrades if note.startswith("network:")]
    assert len(network) == 1, downgrades
    assert spec.name in network[0]
    for phrase in must_name:
        assert phrase in network[0]


def test_full_landlock_records_no_network_downgrade(support, monkeypatch):
    import argparse

    from test_sandbox import _spec_for, _unconfinable_adapter

    from afriend.commands.confinement import confinement_downgrades

    support(8, netpolicy.LANDLOCK)
    monkeypatch.setattr(sandbox, "detect", lambda *a, **k: sandbox.BWRAP)
    spec = _spec_for()
    downgrades: list[str] = []
    args = argparse.Namespace(pass_env=[], allow_unsandboxed_friend=False)
    confinement_downgrades(args, [spec], {"unconfinable": _unconfinable_adapter()}, downgrades)
    assert not [note for note in downgrades if note.startswith("network:")]


def test_a_random_port_loopback_server_range_is_a_named_downgrade(support, monkeypatch):
    """opencode's ephemeral range is open to every host, not only its own
    server; the run says so rather than leaving it to the docs."""
    import argparse
    import dataclasses

    from test_sandbox import _spec_for, _unconfinable_adapter

    from afriend.commands.confinement import confinement_downgrades

    support(8, netpolicy.LANDLOCK)
    monkeypatch.setattr(sandbox, "detect", lambda *a, **k: sandbox.BWRAP)
    spec = _spec_for()
    adapter = dataclasses.replace(_unconfinable_adapter(), sandbox_loopback_ephemeral=True)
    downgrades: list[str] = []
    args = argparse.Namespace(pass_env=[], allow_unsandboxed_friend=False)
    confinement_downgrades(args, [spec], {"unconfinable": adapter}, downgrades)
    network = [note for note in downgrades if note.startswith("network:")]
    assert len(network) == 1, downgrades
    assert spec.name in network[0]
    assert "any host" in network[0]


def test_a_setuid_bwrap_is_not_given_no_new_privs(monkeypatch, tmp_path):
    fake = tmp_path / "bwrap"
    fake.write_text("")
    fake.chmod(0o4755)
    monkeypatch.setattr(netpolicy.execresolve, "safe_which", lambda _name: str(fake))
    monkeypatch.setattr(netconfine, "syscall_numbers", lambda machine=None: (444, 445, 446))
    monkeypatch.setattr(netconfine, "abi_version", lambda machine=None: 8)
    netpolicy.linux_support.cache_clear()
    try:
        support = netpolicy.linux_support()
    finally:
        netpolicy.linux_support.cache_clear()
    if not fake.stat().st_mode & 0o4000:
        pytest.skip("this filesystem does not keep the setuid bit")
    assert support.egress == netpolicy.UNFILTERED
    assert "setuid" in (support.reason or "")


# --- macOS profile ------------------------------------------------------------


def test_the_darwin_profile_allows_only_the_listed_ports(policy):
    policy = sandbox.SandboxPolicy(workdir=policy.workdir, net_ports=(53, 443, 3128))
    profile = sandbox.darwin_profile(policy)
    assert (
        '(allow network-outbound (remote ip "*:53") (remote ip "*:443") (remote ip "*:3128"))'
    ) in profile
    assert '"*:*"' not in profile
    assert '"*:80"' not in profile
    assert "(allow network*)" not in profile


def test_the_darwin_localhost_deny_follows_the_port_allows(policy):
    profile = sandbox.darwin_profile(policy)
    allow = profile.index('(allow network-outbound (remote ip "*:53")')
    deny = profile.index('(deny network-outbound (remote ip "localhost:*"))')
    assert allow < deny


def test_a_loopback_proxy_is_reallowed_after_the_localhost_deny(policy):
    policy = sandbox.SandboxPolicy(
        workdir=policy.workdir, net_ports=(53, 443, 3128), net_loopback_ports=(3128,)
    )
    profile = sandbox.darwin_profile(policy)
    deny = profile.index('(deny network-outbound (remote ip "localhost:*"))')
    reallow = profile.index('(allow network-outbound (remote ip "localhost:3128"))')
    assert deny < reallow
    assert '"localhost:443"' not in profile


def test_an_operator_allowed_port_is_reallowed_on_localhost_too(tmp_path):
    """`--allow-port 11434` for a local model server used to stay denied on
    macOS: the localhost deny came after it, and only proxy ports were
    re-allowed."""
    from afriend import dispatch
    from afriend.adapters import load_adapters
    from afriend.paths import ADAPTER_DIR
    from afriend.providerruntime import ConfinedSetup

    adapter = load_adapters(ADAPTER_DIR)["pi"]
    built = dispatch._confined_policy(
        tmp_path, adapter, ConfinedSetup(adapter_reads=()),
        {"HTTPS_PROXY": "http://127.0.0.1:3128"}, (), tmp_path, sandbox.SANDBOX_EXEC, (11434,),
    )  # fmt: skip
    assert built.net_loopback_ports == (3128, 11434)
    profile = sandbox.darwin_profile(built)
    deny = profile.index('(deny network-outbound (remote ip "localhost:*"))')
    assert deny < profile.index('(remote ip "localhost:11434")')
    assert '"localhost:443"' not in profile
    assert '"localhost:53"' not in profile


def test_policy_for_carries_the_ports(tmp_path):
    policy = sandbox.policy_for(
        tmp_path, None, (), net_ports=(8080, 443, 443), net_loopback_ports=(8080,)
    )
    assert policy.net_ports == (443, 8080)
    assert policy.net_loopback_ports == (8080,)


# --- Real containment ---------------------------------------------------------

_PROBE = r"""
import json, socket, sys
def attempt(family, address):
    s = socket.socket(family, socket.SOCK_STREAM)
    s.settimeout(5)
    try:
        s.connect(address)
        return "connected"
    except OSError as exc:
        import errno
        return errno.errorcode.get(exc.errno, str(exc.errno))
    finally:
        s.close()
abstract, closed, listening, allowed = sys.argv[1], *map(int, sys.argv[2:5])
print(json.dumps({
    "abstract": attempt(socket.AF_UNIX, "\0" + abstract),
    "closed": attempt(socket.AF_INET, ("127.0.0.1", closed)),
    "listening": attempt(socket.AF_INET, ("127.0.0.1", listening)),
    "allowed": attempt(socket.AF_INET, ("127.0.0.1", allowed)),
    "https": attempt(socket.AF_INET, ("127.0.0.1", 443)),
}))
"""


def _real_landlock_or_skip() -> None:
    if not sys.platform.startswith("linux"):
        pytest.skip("Landlock is Linux-only")
    if sandbox.detect() != sandbox.BWRAP:
        pytest.skip("bwrap is not installed")
    netpolicy.linux_support.cache_clear()
    support = netpolicy.linux_support()
    if support.egress != netpolicy.LANDLOCK:
        pytest.skip(f"full Landlock network confinement unavailable: {support.reason}")
    if not Path("/usr/bin/python3").exists():
        pytest.skip("no /usr/bin/python3 to probe with inside the sandbox")


def _listener(family, address):
    server = socket.socket(family, socket.SOCK_STREAM)
    server.bind(address)
    server.listen(4)
    return server


def _probe(tmp_path, wrap_with_launcher: bool):
    """Run the probe through the real wrapped argv against host listeners."""
    name = f"afriend-test-{secrets.token_hex(8)}"
    servers = [
        _listener(socket.AF_UNIX, "\0" + name),
        _listener(socket.AF_INET, ("127.0.0.1", 0)),
        _listener(socket.AF_INET, ("127.0.0.1", 0)),
    ]
    closed = socket.socket()
    closed.bind(("127.0.0.1", 0))
    closed_port = closed.getsockname()[1]
    closed.close()
    listening_port = servers[1].getsockname()[1]
    allowed_port = servers[2].getsockname()[1]
    try:
        workdir = tmp_path / "iso"
        workdir.mkdir(exist_ok=True)
        policy = sandbox.policy_for(workdir, None, (), net_ports=(53, 443, allowed_port))
        command = [
            "/usr/bin/python3",
            "-I",
            "-c",
            _PROBE,
            name,
            str(closed_port),
            str(listening_port),
            str(allowed_port),
        ]
        if wrap_with_launcher:
            argv = sandbox.wrap(command, sandbox.BWRAP, policy)
        else:
            argv = [*sandbox.linux_argv(policy), *command]
        result = subprocess.run(argv, capture_output=True, text=True, cwd=workdir, timeout=60)
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)
    finally:
        for server in servers:
            server.close()


_DENIED = {errno.errorcode[errno.EACCES], errno.errorcode[errno.EPERM]}


@pytest.mark.sandbox
@pytest.mark.posix_only(reason="Landlock and bwrap exist only on Linux")
def test_bwrap_alone_reaches_host_abstract_sockets_and_loopback(tmp_path):
    """The hole, demonstrated: without the launcher every target connects.
    This is what makes the next test mean something."""
    _real_landlock_or_skip()
    result = _probe(tmp_path, wrap_with_launcher=False)
    assert result["abstract"] == "connected"
    assert result["listening"] == "connected"


@pytest.mark.sandbox
@pytest.mark.posix_only(reason="Landlock and bwrap exist only on Linux")
def test_a_confined_friend_cannot_reach_host_abstract_sockets_or_loopback(tmp_path):
    _real_landlock_or_skip()
    result = _probe(tmp_path, wrap_with_launcher=True)
    # The X server's socket is an abstract one; this is the same class.
    assert result["abstract"] == errno.errorcode[errno.EPERM], result
    # A host loopback service on a port outside the set.
    assert result["listening"] in _DENIED, result
    # Nothing listens here: refused-by-policy, not refused-by-peer, which
    # proves the ruleset is in force without needing the internet.
    assert result["closed"] in _DENIED, result
    assert result["closed"] != errno.errorcode[errno.ECONNREFUSED]
    # Ports in the set still work: a configured one connects, and 443 is
    # not refused by policy (nothing may listen there, so ECONNREFUSED).
    assert result["allowed"] == "connected", result
    assert result["https"] not in _DENIED, result


@pytest.mark.sandbox
@pytest.mark.posix_only(reason="sandbox-exec exists only on macOS")
def test_the_darwin_profile_blocks_unlisted_ports_and_localhost(tmp_path):
    if sys.platform != "darwin" or sandbox.detect() != sandbox.SANDBOX_EXEC:
        pytest.skip("sandbox-exec is macOS-only")
    # The base interpreter, not the venv's: a venv python reads pyvenv.cfg
    # from the checkout, which the profile rightly does not grant.
    python = os.path.realpath(getattr(sys, "_base_executable", sys.executable))
    workdir = tmp_path / "iso"
    workdir.mkdir()
    listener = _listener(socket.AF_INET, ("127.0.0.1", 0))
    port = listener.getsockname()[1]
    probe = (
        "import socket, sys\n"
        "s = socket.socket(); s.settimeout(5)\n"
        "try:\n"
        "    s.connect(('127.0.0.1', int(sys.argv[1]))); print('connected')\n"
        "except OSError as exc:\n"
        "    print('blocked', exc.errno)\n"
    )
    try:
        policy = sandbox.policy_for(workdir, python, (), net_ports=(53, 443, port))
        argv = sandbox.wrap(
            [python, "-I", "-c", probe, str(port)],
            sandbox.SANDBOX_EXEC,
            policy,
            tmp_path / "profile.sb",
        )
        result = subprocess.run(argv, capture_output=True, text=True, cwd=workdir, timeout=60)
    finally:
        listener.close()
    # The profile must parse (sandbox-exec aborts otherwise), and localhost
    # stays denied even on an allowed port.
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith("blocked"), result.stdout


@pytest.mark.sandbox
@pytest.mark.posix_only(reason="Landlock and bwrap exist only on Linux")
def test_dispatch_wraps_a_confined_friend_with_its_effective_ports(tmp_path, monkeypatch):
    """Through the real dispatch: run flag, user config and the friend's own
    proxy all reach the launcher, and the friend row records them."""
    _real_landlock_or_skip()
    from test_sandbox import _spec_for, _unconfinable_adapter

    from afriend import dispatch

    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.corp:3128")
    registry = {"unconfinable": _unconfinable_adapter(binary="true")}
    prompt = tmp_path / "p.prompt"
    prompt.write_text("hi")
    authority = AuthorityPolicy(
        run_net_ports=(9000,), user_net_ports=(("*", (8443,)), ("unconfinable", (8080,)))
    )
    _spec, _cap, outcome, _policy = dispatch._dispatch(
        _spec_for(),
        tmp_path,
        registry,
        None,
        prompt,
        tmp_path / "s.json",
        pass_env=("HTTPS_PROXY",),
        authority_policy=authority,
    )
    assert outcome.exit_code == 0, outcome.stderr
    assert outcome.network_egress == netpolicy.LANDLOCK
    assert outcome.allowed_ports == (53, 443, 3128, 8080, 8443, 9000)
    launcher = outcome.argv[: outcome.argv.index("--")]
    assert launcher[:2] == [sys.executable, "-I"]
    assert [launcher[i + 1] for i, a in enumerate(launcher) if a == "--allow-port"] == [
        "53",
        "443",
        "3128",
        "8080",
        "8443",
        "9000",
    ]


# --- A CLI's own random-port loopback server ------------------------------------


def test_the_launcher_expands_a_port_range():
    ports, command = netconfine.parse_args(
        ["--allow-port", "443", "--allow-port-range", "40000-40003", "--", "true"]
    )
    assert ports == [443, 40000, 40001, 40002, 40003]
    assert command == ["true"]


@pytest.mark.parametrize("raw", ["40003-40000", "40000", "0-10", "1-65536", "a-b", "-5"])
def test_the_launcher_refuses_a_malformed_range(raw):
    with pytest.raises(ValueError):
        netconfine.parse_args(["--allow-port-range", raw, "--", "true"])


def test_the_ephemeral_range_is_read_from_the_kernel(tmp_path):
    proc = tmp_path / "ip_local_port_range"
    proc.write_text("20000\t29999\n")
    assert netpolicy.ephemeral_range(proc) == (20000, 29999)
    proc.write_text("garbage\n")
    assert netpolicy.ephemeral_range(proc) == (32768, 60999)
    proc.write_text("50000 40000\n")
    assert netpolicy.ephemeral_range(proc) == (32768, 60999)
    assert netpolicy.ephemeral_range(tmp_path / "missing") == (32768, 60999)


def test_a_range_reaches_the_launcher_but_not_the_darwin_profile(support, policy):
    support(8, netpolicy.LANDLOCK)
    policy = sandbox.SandboxPolicy(workdir=policy.workdir, net_port_ranges=((32768, 60999),))
    wrapped = sandbox.wrap(["mycli"], sandbox.BWRAP, policy)
    assert wrapped[wrapped.index("--allow-port-range") + 1] == "32768-60999"
    assert "32768" not in sandbox.darwin_profile(policy)


def test_the_range_is_named_in_the_report_summary():
    text = netpolicy.egress_summary(netpolicy.LANDLOCK, (53, 443), [[32768, 60999]])
    assert text.startswith("TCP ports 53, 443, 32768-60999 on any host (landlock)")
    assert "random-port loopback server" in text
    # Landlock cannot tell loopback from any other host: say so.
    assert "host loopback and LAN services on those ports are reachable" in text


def test_the_linux_summary_says_only_tcp_is_filtered():
    """Landlock rules TCP connect only; UDP is never checked."""
    assert "UDP" in netpolicy.egress_summary(netpolicy.LANDLOCK, (53, 443))
    assert "UDP" in netpolicy.egress_summary(netpolicy.LANDLOCK_TCP_ONLY, (53, 443))
    assert "UDP" not in netpolicy.egress_summary(netpolicy.SBPL, (53, 443))


def test_only_opencode_declares_a_random_port_loopback_server():
    from afriend.adapters import load_adapters
    from afriend.paths import ADAPTER_DIR

    registry = load_adapters(ADAPTER_DIR)
    assert {n for n, a in registry.items() if a.sandbox_loopback_ephemeral} == {"opencode"}


def test_the_adapter_field_must_be_a_boolean(tmp_path):
    from afriend.adapters import load_adapters
    from afriend.errors import UsageError
    from afriend.paths import ADAPTER_DIR

    source = (ADAPTER_DIR / "opencode.toml").read_text(encoding="utf-8")
    (tmp_path / "opencode.toml").write_text(
        source.replace("loopback_ephemeral_ports = true", 'loopback_ephemeral_ports = "yes"')
    )
    with pytest.raises(UsageError, match="loopback_ephemeral_ports must be a boolean"):
        load_adapters(tmp_path)


def test_run_json_validates_port_ranges():
    from afriend import runmeta_contract
    from afriend.errors import UsageError

    def row(spans):
        return {
            "name": "o-0",
            "round": 1,
            "status": "ok",
            "model": None,
            "effort": None,
            "allowed_port_ranges": spans,
        }

    runmeta_contract.normalize_friend_rows([row([[32768, 60999]])], {"o-0"})
    for bad in ([[2, 1]], [[1]], [[0, 5]], [["1", "2"]], "1-2", [[1, 2, 3]]):
        with pytest.raises(UsageError, match="allowed_port_ranges"):
            runmeta_contract.normalize_friend_rows([row(bad)], {"o-0"})


@pytest.mark.sandbox
@pytest.mark.posix_only(reason="Landlock and bwrap exist only on Linux")
def test_dispatch_admits_the_ephemeral_range_only_for_an_adapter_that_declares_it(tmp_path):
    _real_landlock_or_skip()
    import dataclasses

    from test_sandbox import _spec_for, _unconfinable_adapter

    from afriend import dispatch

    prompt = tmp_path / "p.prompt"
    prompt.write_text("hi")
    plain = _unconfinable_adapter(binary="true")
    for adapter, expected in (
        (plain, ()),
        (
            dataclasses.replace(plain, sandbox_loopback_ephemeral=True),
            (netpolicy.ephemeral_range(),),
        ),
    ):
        _s, _c, outcome, _p = dispatch._dispatch(
            _spec_for(), tmp_path, {"unconfinable": adapter}, None, prompt, tmp_path / "s.json"
        )
        assert outcome.exit_code == 0, outcome.stderr
        assert outcome.allowed_port_ranges == expected


@pytest.mark.sandbox
@pytest.mark.posix_only(reason="Landlock and bwrap exist only on Linux")
def test_the_ephemeral_range_reaches_a_random_port_server_and_nothing_else(tmp_path):
    """opencode's case, for real: a server on a random loopback port is
    reachable once the range is allowed; abstract sockets stay scoped and a
    port below the range stays closed."""
    _real_landlock_or_skip()
    low, high = netpolicy.ephemeral_range()
    server = _listener(socket.AF_INET, ("127.0.0.1", 0))
    port = server.getsockname()[1]
    if not low <= port <= high:
        server.close()
        pytest.skip("the kernel did not assign an ephemeral port")
    name = f"afriend-test-{secrets.token_hex(8)}"
    abstract = _listener(socket.AF_UNIX, "\0" + name)
    probe = (
        "import errno, socket, sys\n"
        "def go(f, a):\n"
        "    s = socket.socket(f, socket.SOCK_STREAM); s.settimeout(5)\n"
        "    try:\n"
        "        s.connect(a); return 'connected'\n"
        "    except OSError as e:\n"
        "        return errno.errorcode.get(e.errno, str(e.errno))\n"
        "print(go(socket.AF_INET, ('127.0.0.1', int(sys.argv[1]))),"
        " go(socket.AF_UNIX, '\\0' + sys.argv[2]),"
        " go(socket.AF_INET, ('127.0.0.1', 22)))\n"
    )
    try:
        workdir = tmp_path / "iso"
        workdir.mkdir()
        policy = sandbox.policy_for(workdir, None, (), net_port_ranges=((low, high),))
        argv = sandbox.wrap(
            ["/usr/bin/python3", "-I", "-c", probe, str(port), name], sandbox.BWRAP, policy
        )
        result = subprocess.run(argv, capture_output=True, text=True, cwd=workdir, timeout=60)
    finally:
        server.close()
        abstract.close()
    assert result.returncode == 0, result.stderr
    ephemeral, abstract_result, ssh = result.stdout.split()
    assert ephemeral == "connected"
    assert abstract_result == "EPERM"
    assert ssh in _DENIED
