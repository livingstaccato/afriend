"""A UDP-only-resolver friend in its own network namespace (#19).

Codex resolves names with musl's UDP-only resolver, so the seccomp filter
had to leave it UDP -- to any host, any port. Instead it now runs with
`bwrap --unshare-net`: nothing it sends can leave the namespace, and its
HTTPS goes through a CONNECT proxy the launcher serves from the host side
of a socket it receives from inside. The proxy admits only the friend's
allowed TCP ports and resolves names on the host, so codex needs no DNS.
"""

import dataclasses
import errno
import json
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import threading
import time

import pytest

from afriend import netconfine, netpolicy, report, runmeta_contract, sandbox
from afriend.errors import UsageError

# --- The CONNECT request -------------------------------------------------------


@pytest.mark.parametrize(
    ("head", "expected"),
    [
        (b"CONNECT api.openai.com:443 HTTP/1.1\r\nHost: x", ("api.openai.com", 443)),
        (b"CONNECT [2606:4700::1]:443 HTTP/1.1", ("2606:4700::1", 443)),
        (b"CONNECT 127.0.0.1:443 HTTP/1.0", ("127.0.0.1", 443)),
    ],
)
def test_an_allowed_connect_names_its_target(head, expected):
    assert netconfine.connect_target(head, {443}) == expected


@pytest.mark.parametrize(
    ("head", "status"),
    [
        (b"CONNECT example.com:22 HTTP/1.1", 403),
        (b"CONNECT 169.254.169.254:80 HTTP/1.1", 403),
        (b"GET http://example.com/ HTTP/1.1", 405),
        (b"CONNECT example.com HTTP/1.1", 400),
        (b"CONNECT example.com:0 HTTP/1.1", 400),
        (b"CONNECT example.com:99999 HTTP/1.1", 400),
        (b"CONNECT :443 HTTP/1.1", 400),
        (b"CONNECT a b:443 HTTP/1.1", 400),
        (b"\xff\xfe", 400),
        (b"", 400),
    ],
)
def test_anything_else_is_refused_with_a_status(head, status):
    assert netconfine.connect_target(head, {443}) == status


# --- Where the proxy connects ---------------------------------------------------


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "127.8.9.10",
        "::1",
        "::ffff:127.0.0.1",
        "169.254.169.254",
        "fe80::1%eth0",
        "fd00:ec2::254",
        "0.0.0.0",
        "0.1.2.3",
        "::",
        "224.0.0.1",
        "not-an-address",
    ],
)
def test_host_local_addresses_are_forbidden(address):
    assert netconfine.forbidden_address(address) is True


@pytest.mark.parametrize("address", ["93.184.215.14", "2606:4700::1", "10.1.2.3", "192.168.1.5"])
def test_network_addresses_are_not(address):
    # Private and LAN ranges are reachable on purpose (and documented).
    assert netconfine.forbidden_address(address) is False


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1", "169.254.169.254", "0.0.0.0"])
def test_a_target_resolving_to_this_host_is_refused(host):
    assert netconfine.resolve_target(host, 443) == 403


def test_one_forbidden_address_refuses_the_whole_name(monkeypatch):
    infos = [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", 443)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443)),
    ]
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: infos)
    assert netconfine.resolve_target("mixed.example", 443) == 403


def test_the_proxy_connects_only_to_the_address_it_checked(monkeypatch):
    """A second lookup could answer 127.0.0.1 (DNS rebinding); there is none."""
    answers = iter(
        [
            [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("203.0.113.5", 443))],
            [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))],
        ]
    )
    monkeypatch.setattr(socket, "getaddrinfo", lambda *_a, **_k: next(answers))
    tried: list[object] = []
    monkeypatch.setattr(netconfine, "_open_upstream", lambda infos: tried.append(infos))
    client, proxy_end = socket.socketpair()
    with client:
        client.sendall(b"CONNECT rebind.example:443 HTTP/1.1\r\n\r\n")
        netconfine._tunnel(proxy_end, {443})
        assert client.recv(100).startswith(b"HTTP/1.1 502")
    assert tried == [[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("203.0.113.5", 443))]]


@pytest.fixture
def proxy(monkeypatch):
    """The launcher's proxy, served in-process on a loopback listener."""
    listener = socket.create_server(("127.0.0.1", 0))
    upstream = socket.create_server(("127.0.0.1", 0))
    port = upstream.getsockname()[1]

    def echo():
        while True:
            try:
                conn, _ = upstream.accept()
            except OSError:
                return
            with conn:
                conn.sendall(conn.recv(100))

    threading.Thread(target=echo, daemon=True).start()
    threading.Thread(target=netconfine._serve, args=(listener, {port}), daemon=True).start()

    def connect():
        return socket.create_connection(listener.getsockname(), timeout=10)

    yield connect, port
    listener.close()
    upstream.close()


def test_an_admitted_target_is_tunnelled(proxy, monkeypatch):
    # The echo server is on loopback, so the check is lifted for this test.
    monkeypatch.setattr(netconfine, "forbidden_address", lambda _a: False)
    connect, port = proxy
    with connect() as client:
        client.sendall(b"CONNECT 127.0.0.1:%d HTTP/1.1\r\n\r\nping" % port)
        reply = b""
        while not reply.endswith(b"ping"):
            reply += client.recv(100)
    assert reply.startswith(b"HTTP/1.1 200")


def test_the_proxy_refuses_host_loopback(proxy):
    connect, port = proxy
    with connect() as client:
        client.sendall(b"CONNECT 127.0.0.1:%d HTTP/1.1\r\n\r\n" % port)
        assert client.recv(100).startswith(b"HTTP/1.1 403")


def test_connections_past_the_cap_are_turned_away(monkeypatch):
    monkeypatch.setattr(netconfine, "MAX_CLIENTS", 2)
    monkeypatch.setattr(netconfine, "HEAD_TIMEOUT_S", 30.0)
    listener = socket.create_server(("127.0.0.1", 0))
    threading.Thread(target=netconfine._serve, args=(listener, {443}), daemon=True).start()
    idle = [socket.create_connection(listener.getsockname(), timeout=10) for _ in range(2)]
    try:
        with socket.create_connection(listener.getsockname(), timeout=10) as extra:
            assert extra.recv(100).startswith(b"HTTP/1.1 503")
    finally:
        for sock in idle:
            sock.close()
        listener.close()


def test_a_client_that_sends_no_request_is_dropped_and_its_slot_freed(monkeypatch):
    monkeypatch.setattr(netconfine, "MAX_CLIENTS", 1)
    monkeypatch.setattr(netconfine, "HEAD_TIMEOUT_S", 0.5)
    listener = socket.create_server(("127.0.0.1", 0))
    threading.Thread(target=netconfine._serve, args=(listener, {443}), daemon=True).start()
    try:
        started = time.monotonic()
        with socket.create_connection(listener.getsockname(), timeout=10) as silent:
            assert silent.recv(100) == b""
        assert time.monotonic() - started < 5
        for _ in range(50):
            with socket.create_connection(listener.getsockname(), timeout=10) as client:
                client.sendall(b"CONNECT example.com:22 HTTP/1.1\r\n\r\n")
                reply = client.recv(100)
            if not reply.startswith(b"HTTP/1.1 503"):
                break
            time.sleep(0.05)
        assert reply.startswith(b"HTTP/1.1 403")
    finally:
        listener.close()


def test_the_launcher_accepts_the_proxy_mode():
    argv = ["--allow-port", "443", "--non-tcp", "proxy", "--", "bwrap"]
    assert netconfine.parse_args(argv) == ([443], ["bwrap"])
    assert netconfine.non_tcp_mode(argv) == "proxy"


def test_the_proxy_port_is_admitted_only_in_proxy_mode(monkeypatch):
    """The friend reaches the in-namespace listener through Landlock's TCP
    filter, so that port joins the ruleset -- but only for this mode."""
    seen: list[list[int]] = []

    def fake_restrict(ports, machine=None):
        seen.append(sorted(ports))
        raise OSError("stop here")

    monkeypatch.setattr(netconfine, "restrict", fake_restrict)
    netconfine.main(["--allow-port", "443", "--non-tcp", "proxy", "--", "/bin/true"])
    netconfine.main(["--allow-port", "443", "--non-tcp", "block", "--", "/bin/true"])
    assert seen == [sorted([443, netconfine.PROXY_PORT]), [443]]


def test_the_helper_source_compiles_and_imports_nothing_from_afriend():
    compile(netconfine.NETNS_HELPER, "<helper>", "exec")
    assert "afriend" not in netconfine.NETNS_HELPER.replace(netconfine.PROXY_FD_ENV, "")


# --- Choosing the mode ----------------------------------------------------------


@pytest.fixture
def support(monkeypatch):
    real = netpolicy.linux_support

    def pin(seccomp=True, python="/usr/bin/python3"):
        monkeypatch.setattr(
            netpolicy,
            "linux_support",
            lambda: netpolicy.LinuxSupport(8, netpolicy.LANDLOCK, None, seccomp),
        )
        monkeypatch.setattr(netpolicy, "sandbox_python", lambda: python)

    yield pin
    real.cache_clear()


@pytest.mark.parametrize(
    ("seccomp", "python", "allow_udp", "netns", "expected"),
    [
        (True, "/usr/bin/python3", True, True, netpolicy.NON_TCP_NETNS_PROXY),
        # No interpreter the sandbox can see: the full filter, never UDP.
        (True, None, False, True, netpolicy.NON_TCP_BLOCKED),
        (True, None, True, True, netpolicy.NON_TCP_ALLOW_UDP),
        (True, "/usr/bin/python3", True, False, netpolicy.NON_TCP_ALLOW_UDP),
        (True, "/usr/bin/python3", False, False, netpolicy.NON_TCP_BLOCKED),
        (False, "/usr/bin/python3", True, True, netpolicy.NON_TCP_UNFILTERED),
    ],
)
def test_the_recorded_mode_is_the_applied_one(support, seccomp, python, allow_udp, netns, expected):
    support(seccomp, python)
    assert netpolicy.non_tcp_for("bwrap", allow_udp=allow_udp, netns_proxy=netns) == expected


def test_wrap_unshares_the_network_and_starts_the_helper(support, tmp_path):
    support()
    policy = sandbox.SandboxPolicy(
        workdir=tmp_path, net_ports=(53, 443), allow_udp=True, netns_proxy=True
    )
    wrapped = sandbox.wrap(["codex", "exec"], sandbox.BWRAP, policy)
    launcher = wrapped[: wrapped.index("--")]
    assert launcher[-2:] == ["--non-tcp", "proxy"]
    bwrap_end = wrapped.index("--", len(launcher) + 1)
    assert "--unshare-net" in wrapped[len(launcher) : bwrap_end]
    helper = wrapped[bwrap_end + 1 :]
    assert helper[:4] == ["/usr/bin/python3", "-I", "-S", "-c"]
    assert helper[4] == netconfine.NETNS_HELPER
    assert helper[5:] == [str(netconfine.PROXY_PORT), "codex", "exec"]


def test_without_the_proxy_mode_the_network_is_shared(support, tmp_path):
    support(python=None)
    policy = sandbox.SandboxPolicy(workdir=tmp_path, netns_proxy=True)
    wrapped = sandbox.wrap(["codex"], sandbox.BWRAP, policy)
    assert "--unshare-net" not in wrapped
    assert netconfine.NETNS_HELPER not in wrapped
    assert netconfine.non_tcp_mode(wrapped) == "block"


def test_a_proxy_in_the_friends_environment_keeps_the_shared_network():
    """The launcher's proxy does not chain to another one, so a friend whose
    environment names a proxy is left on its own route (UDP still refused)."""
    assert netpolicy.wants_netns_proxy(True, {}) is True
    assert netpolicy.wants_netns_proxy(True, {"HTTPS_PROXY": "http://proxy.corp:3128"}) is False
    assert netpolicy.wants_netns_proxy(False, {}) is False


@pytest.mark.parametrize(
    ("python", "honors", "env", "refused"),
    [
        # Behind the netns proxy.
        ("/usr/bin/python3", True, {}, None),
        # Its own proxy, reached without a lookup: the full filter is enough.
        ("/usr/bin/python3", True, {"HTTPS_PROXY": "http://127.0.0.1:8080"}, None),
        (None, True, {"HTTPS_PROXY": "http://localhost:8080"}, None),
        (None, True, {"HTTPS_PROXY": "http://[::1]:8080"}, None),
        # Anything else would need UDP, so the friend is refused.
        ("/usr/bin/python3", True, {"HTTPS_PROXY": "http://proxy.corp:3128"}, "host name"),
        (None, True, {}, "python3"),
        ("/usr/bin/python3", False, {}, "HTTPS_PROXY"),
    ],
)
def test_a_udp_resolver_runs_only_where_it_needs_no_udp(support, python, honors, env, refused):
    support(python=python)
    problem = netpolicy.udp_resolver_problem("bwrap", True, honors, env)
    if refused is None:
        assert problem is None
    else:
        assert problem is not None
        assert problem.startswith("refused: its resolver can only use UDP")
        assert refused in problem


def test_the_udp_question_is_only_asked_of_a_filtered_bwrap_udp_resolver(support):
    support(seccomp=False, python=None)
    assert netpolicy.udp_resolver_problem("bwrap", True, True, {}) is None
    support(python=None)
    assert netpolicy.udp_resolver_problem("bwrap", False, False, {}) is None
    assert netpolicy.udp_resolver_problem("sandbox-exec", True, True, {}) is None
    assert netpolicy.udp_resolver_problem(None, True, True, {}) is None


def test_dispatch_never_keeps_udp_for_a_confined_friend(support, tmp_path, monkeypatch):
    from afriend import dispatch, providerruntime
    from afriend.adapters import load_adapters
    from afriend.paths import ADAPTER_DIR

    support(python=None)
    codex = load_adapters(ADAPTER_DIR)["codex"]
    setup = providerruntime.ConfinedSetup(adapter_reads=())
    env = {"HTTPS_PROXY": "http://127.0.0.1:8080"}
    policy = dispatch._confined_policy(tmp_path, codex, setup, env, (), tmp_path, ())
    assert policy.allow_udp is False
    assert netpolicy.non_tcp_for("bwrap", netns_proxy=policy.netns_proxy) == (
        netpolicy.NON_TCP_BLOCKED
    )


def test_only_codex_routes_through_the_proxy():
    from afriend.adapters import load_adapters
    from afriend.paths import ADAPTER_DIR

    registry = load_adapters(ADAPTER_DIR)
    assert {n for n, a in registry.items() if a.sandbox_https_proxy} == {"codex"}


def test_the_adapter_proxy_field_must_be_a_boolean(tmp_path):
    from afriend.adapters import load_adapters
    from afriend.paths import ADAPTER_DIR

    source = (ADAPTER_DIR / "codex.toml").read_text(encoding="utf-8")
    (tmp_path / "codex.toml").write_text(
        source.replace("honors_https_proxy = true", 'honors_https_proxy = "yes"')
    )
    with pytest.raises(UsageError, match="honors_https_proxy must be a boolean"):
        load_adapters(tmp_path)


# --- The record -----------------------------------------------------------------


def test_the_summary_says_nothing_but_proxied_tcp_leaves():
    text = netpolicy.egress_summary(
        netpolicy.LANDLOCK, (53, 443), (), netpolicy.NON_TCP_NETNS_PROXY
    )
    assert "own network namespace" in text
    assert "CONNECT proxy" in text
    assert "not filtered" not in text


def test_run_json_accepts_the_netns_value():
    row = {
        "name": "c-0",
        "round": 1,
        "status": "ok",
        "model": None,
        "effort": None,
        "network_egress": "landlock",
        "non_tcp_egress": netpolicy.NON_TCP_NETNS_PROXY,
    }
    runmeta_contract.normalize_friend_rows([row], {"c-0"})
    lines = report._network_lines([row])
    assert any("own network namespace" in line for line in lines)


# --- Real containment ------------------------------------------------------------

_PROBE = r"""
import errno, json, os, socket, sys
def err(exc):
    return errno.errorcode.get(exc.errno, str(exc.errno))
def tcp(host, port):
    s = socket.socket(); s.settimeout(5)
    try:
        s.connect((host, port)); return "connected"
    except OSError as exc:
        return err(exc)
    finally:
        s.close()
def via_proxy(target):
    proxy = os.environ["HTTPS_PROXY"].rsplit(":", 1)
    s = socket.create_connection((proxy[0].split("//")[1], int(proxy[1])), timeout=10)
    s.sendall(b"CONNECT " + target.encode() + b" HTTP/1.1\r\n\r\n")
    line = s.recv(200).split(b"\r\n")[0].decode()
    s.close()
    return line
def udp(host, port):
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    except OSError as exc:
        return "socket:" + err(exc)
    try:
        s.sendto(b"x", (host, port)); return "sent"
    except OSError as exc:
        return err(exc)
def abstract(name):
    s = socket.socket(socket.AF_UNIX)
    try:
        s.connect("\0" + name); return "connected"
    except OSError as exc:
        return err(exc)
listening, allowed, name, lan = int(sys.argv[1]), int(sys.argv[2]), sys.argv[3], sys.argv[4]
print(json.dumps({
    "proxy_env": os.environ.get("HTTPS_PROXY", ""),
    "fd_env": os.environ.get("AFRIEND_NETNS_PROXY_FD"),
    "direct_loopback": tcp("127.0.0.1", allowed),
    "udp": udp("127.0.0.1", 53),
    "abstract": abstract(name),
    "proxy_loopback": via_proxy("127.0.0.1:%d" % allowed),
    "proxy_localhost": via_proxy("localhost:%d" % allowed),
    "proxy_metadata": via_proxy("169.254.169.254:%d" % allowed),
    "proxy_lan": via_proxy("%s:%d" % (lan, allowed)) if lan else "",
    "proxy_listening_unlisted": via_proxy("127.0.0.1:%d" % listening),
}))
"""


def _real_or_skip() -> None:
    if not sys.platform.startswith("linux"):
        pytest.skip("Linux-only")
    if sandbox.detect() != sandbox.BWRAP:
        pytest.skip("bwrap is not installed")
    netpolicy.linux_support.cache_clear()
    netpolicy.sandbox_python.cache_clear()
    if netpolicy.non_tcp_for("bwrap", allow_udp=True, netns_proxy=True) != (
        netpolicy.NON_TCP_NETNS_PROXY
    ):
        pytest.skip("the network-namespace proxy is unavailable here")


def _host_address() -> str:
    """This host's own non-loopback IPv4 address, or "" when it has none
    (no packet is sent: a UDP connect only picks the source address)."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))
        except OSError:
            return ""
        address = probe.getsockname()[0]
    return "" if netconfine.forbidden_address(address) else address


def _serve(server):
    while True:
        try:
            conn, _ = server.accept()
        except OSError:
            return
        conn.close()


@pytest.mark.sandbox
@pytest.mark.posix_only(reason="bwrap network namespaces exist only on Linux")
def test_a_proxied_friend_reaches_only_allowed_ports_and_nothing_else(tmp_path):
    _real_or_skip()
    name = f"afriend-test-{secrets.token_hex(8)}"
    abstract = socket.socket(socket.AF_UNIX)
    abstract.bind("\0" + name)
    abstract.listen(4)
    # The allowed one listens on every interface, so the proxy can reach it
    # through this host's own LAN address -- which it does not refuse.
    servers = [socket.create_server(("127.0.0.1", 0)), socket.create_server(("0.0.0.0", 0))]
    lan = _host_address()
    for server in servers:
        threading.Thread(target=_serve, args=(server,), daemon=True).start()
    listening, allowed = (server.getsockname()[1] for server in servers)
    try:
        workdir = tmp_path / "iso"
        workdir.mkdir()
        policy = sandbox.policy_for(workdir, None, (), net_ports=(53, 443, allowed))
        policy = dataclasses.replace(policy, allow_udp=True, netns_proxy=True)
        command = ["/usr/bin/python3", "-I", "-c", _PROBE, str(listening), str(allowed), name, lan]
        argv = sandbox.wrap(command, sandbox.BWRAP, policy)
        result = subprocess.run(argv, capture_output=True, text=True, cwd=workdir, timeout=60)
    finally:
        abstract.close()
        for server in servers:
            server.close()
    assert result.returncode == 0, result.stderr
    found = json.loads(result.stdout)
    assert found["proxy_env"] == f"http://127.0.0.1:{netconfine.PROXY_PORT}", found
    assert found["fd_env"] is None, found
    # The namespace's own loopback holds nothing of the host's.
    assert found["direct_loopback"] in {
        errno.errorcode[errno.ECONNREFUSED],
        errno.errorcode[errno.EACCES],
    }, found
    assert found["udp"] == "socket:" + errno.errorcode[errno.EACCES], found
    assert found["abstract"] == errno.errorcode[errno.ECONNREFUSED], found
    # Host loopback and link-local (cloud metadata) are refused by the proxy
    # even on an allowed port; the host's LAN address is not.
    assert found["proxy_loopback"].startswith("HTTP/1.1 403"), found
    assert found["proxy_localhost"].startswith("HTTP/1.1 403"), found
    assert found["proxy_metadata"].startswith("HTTP/1.1 403"), found
    if lan:
        assert found["proxy_lan"].startswith("HTTP/1.1 200"), found
    assert found["proxy_listening_unlisted"].startswith("HTTP/1.1 403"), found


@pytest.mark.sandbox
@pytest.mark.posix_only(reason="bwrap network namespaces exist only on Linux")
def test_the_launcher_returns_the_friends_exit_status(tmp_path):
    _real_or_skip()
    workdir = tmp_path / "iso"
    workdir.mkdir()
    policy = dataclasses.replace(
        sandbox.policy_for(workdir, None, ()), allow_udp=True, netns_proxy=True
    )
    argv = sandbox.wrap(["/bin/sh", "-c", "exit 7"], sandbox.BWRAP, policy)
    result = subprocess.run(argv, capture_output=True, text=True, cwd=workdir, timeout=60)
    assert result.returncode == 7, result.stderr


def test_sandbox_python_is_a_system_interpreter():
    found = netpolicy.sandbox_python()
    if found is not None:
        assert Path(found).is_absolute()
        assert any(found.startswith(root + "/") for root in ("/usr", "/bin", "/opt"))
