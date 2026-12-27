"""The macOS Seatbelt profile, run for real under `sandbox-exec`.

The profile-text tests (test_config_masks, test_cliserver, test_sandbox) only
check that a rule is WRITTEN. These run a small Python probe under the exact
profile afriend generates and check what the kernel actually lets it do:

* a config mask denies reads and writes, while the file afriend staged under
  it -- and the directories down to it -- stay readable;
* loopback TCP is denied unless a port is re-allowed there (`--allow-port`,
  a loopback proxy in the friend's environment);
* opencode's afriend-started server can bind and accept on the port afriend
  chose, and a friend under the same profile can connect to it (#16);
* `remote ip` rules cover UDP as well as TCP, so a datagram to a loopback port
  nobody allowed is not delivered.

Each test asserts what the code and docs CLAIM, not what anyone hopes; a
failure here means a sentence in the docs is wrong. They run only on macOS,
and CI's macos job requires every one of them to pass, not skip
(ci/assert_darwin_sandbox_tested.sh).
"""

import json
from pathlib import Path
import socket
import subprocess
import sys
import threading

import pytest

from afriend import cliserver, netpolicy, sandbox

pytestmark = [
    pytest.mark.darwin_only(reason="runs a probe under Seatbelt's sandbox-exec"),
    pytest.mark.sandbox,
]

# The real interpreter, not the venv's link to it, run with -I -S: the probe
# needs only the standard library, so the venv is never read.
_PYTHON = Path(sys.executable).resolve()
_STDLIB = Path(sys.base_prefix).resolve()

# A public name to resolve; never connected to. Any name served by ordinary DNS
# does: the test is about reaching the system resolver, not about this host.
_RESOLVABLE_HOST = "example.com"

_PROBE = r"""
import errno, json, os, socket, sys

def run(op, arg):
    try:
        if op == "read":
            with open(arg, encoding="utf-8") as handle:
                return {"ok": handle.read()}
        if op == "write":
            with open(arg, "w", encoding="utf-8") as handle:
                handle.write("planted")
            return {"ok": True}
        if op == "list":
            return {"ok": sorted(os.listdir(arg))}
        if op == "tcp":
            with socket.create_connection(("127.0.0.1", arg), timeout=5) as conn:
                conn.sendall(b"ping")
                return {"ok": conn.recv(64).decode()}
        if op == "udp":
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as conn:
                conn.sendto(b"datagram", ("127.0.0.1", arg))
            return {"ok": True}
        if op == "bind":
            with socket.socket() as server:
                server.bind(("127.0.0.1", arg))
                server.listen()
            return {"ok": True}
        if op == "unix":
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
                conn.settimeout(5)
                conn.connect(arg)
            return {"ok": True}
        if op == "resolve":
            return {"ok": bool(socket.getaddrinfo(arg, 443, type=socket.SOCK_STREAM))}
        if op == "serve":
            with socket.socket() as server:
                server.bind(("127.0.0.1", arg))
                server.listen(1)
                print(json.dumps({"ready": arg}), flush=True)
                server.settimeout(20)
                conn, _ = server.accept()
                with conn:
                    conn.settimeout(5)
                    data = conn.recv(64)
                    conn.sendall(b"served:" + data)
            return {"ok": data.decode()}
    except socket.gaierror:
        return {"error": "unresolved"}
    except OSError as exc:
        name = errno.errorcode.get(exc.errno) if exc.errno else None
        return {"error": name or type(exc).__name__}
    raise SystemExit("unknown probe op " + op)

print(json.dumps([run(op, arg) for op, arg in json.loads(sys.argv[1])]), flush=True)
"""


def _policy(
    workdir: Path,
    *,
    env: dict[str, str] | None = None,
    configured: tuple[int, ...] = (),
    server: tuple[int, ...] = (),
    listen_ephemeral: bool = False,
    read: tuple[str, ...] = (),
    mask_paths: tuple[str, ...] = (),
    mask_keep: tuple[str, ...] = (),
) -> sandbox.SandboxPolicy:
    """The policy dispatch builds (dispatch._confined_policy), for the probe."""
    friend_env = env or {}
    ports = (*configured, *server)
    return sandbox.policy_for(
        workdir,
        str(_PYTHON),
        (),
        runtime_read=(str(_STDLIB), *read),
        net_ports=netpolicy.allowed_ports(friend_env, ports),
        net_loopback_ports=netpolicy.loopback_ports(friend_env, ports),
        net_listen_ports=server,
        net_listen_ephemeral=listen_ephemeral,
        mask_paths=mask_paths,
        mask_keep=mask_keep,
    )


def _argv(tmp_path: Path, policy: sandbox.SandboxPolicy, ops: list, name: str) -> list[str]:
    command = [str(_PYTHON), "-I", "-S", "-B", "-c", _PROBE, json.dumps(ops)]
    return sandbox.wrap(command, sandbox.SANDBOX_EXEC, policy, tmp_path / f"{name}.sb")


def _probe(tmp_path: Path, policy: sandbox.SandboxPolicy, ops: list, name="probe") -> list:
    done = subprocess.run(
        _argv(tmp_path, policy, ops, name),
        capture_output=True,
        text=True,
        timeout=30,
        cwd=policy.workdir,
        check=False,
    )
    assert done.returncode == 0, f"probe did not run: {done.returncode} {done.stderr}"
    return json.loads(done.stdout.splitlines()[-1])


@pytest.fixture
def workdir(tmp_path):
    path = tmp_path / "iso"
    path.mkdir()
    return path


class _TcpListener:
    """An unconfined loopback service, answering `pong` and counting callers."""

    def __init__(self) -> None:
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen()
        self.sock.settimeout(0.1)
        self.port: int = self.sock.getsockname()[1]
        self.accepted = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except OSError:
                continue
            with conn:
                self.accepted += 1
                conn.settimeout(5)
                conn.recv(64)
                conn.sendall(b"pong")

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=5)
        self.sock.close()


class _UdpListener:
    """An unconfined loopback UDP socket, reporting what reached it."""

    def __init__(self) -> None:
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port: int = self.sock.getsockname()[1]

    def received(self) -> list[bytes]:
        self.sock.settimeout(1)
        got: list[bytes] = []
        try:
            while True:
                got.append(self.sock.recv(64))
                self.sock.settimeout(0.1)
        except OSError:
            return got

    def close(self) -> None:
        self.sock.close()


@pytest.fixture
def tcp_listener():
    opened: list[_TcpListener] = []

    def make() -> _TcpListener:
        opened.append(_TcpListener())
        return opened[-1]

    yield make
    for listener in opened:
        listener.close()


@pytest.fixture
def udp_listener():
    listener = _UdpListener()
    yield listener
    listener.close()


# --- The probe itself -------------------------------------------------------------


def test_the_probe_runs_confined_and_reads_only_its_workdir(tmp_path, workdir):
    """Every other test here depends on this one: Python starts under the
    profile, reads its workdir, and is denied a file beside it."""
    (workdir / "artifact.md").write_text("VISIBLE\n")
    (tmp_path / "secret.txt").write_text("PRIVATE\n")
    inside, outside = _probe(
        tmp_path,
        _policy(workdir),
        [["read", str(workdir / "artifact.md")], ["read", str(tmp_path / "secret.txt")]],
    )
    assert inside == {"ok": "VISIBLE\n"}
    assert "error" in outside, outside


# --- Config masks -------------------------------------------------------------------


def _masked_tree(root: Path) -> tuple[Path, Path]:
    """`root/.agents` holding one staged file to keep and two to hide."""
    mask = root / ".agents"
    (mask / "agents").mkdir(parents=True)
    kept = mask / "agents" / "afriend-reviewer.md"
    kept.write_text("STAGED\n")
    (mask / "agents" / "theirs.md").write_text("HIDDEN BESIDE\n")
    (mask / "settings.json").write_text("HIDDEN\n")
    (root / "README.md").write_text("SIBLING\n")
    return mask, kept


@pytest.mark.parametrize("grant", ["writable-workdir", "read-only-grant"])
def test_a_mask_hides_its_directory_but_keeps_the_staged_file(tmp_path, workdir, grant):
    """agy's `.agents/` sits in the writable workdir; opencode's system config
    sits under a read-only system grant. Either way the mask's deny must win
    over the broader allow, and the kept file must win over the mask."""
    root = workdir if grant == "writable-workdir" else tmp_path / "config"
    root.mkdir(exist_ok=True)
    mask, kept = _masked_tree(root)
    policy = _policy(
        workdir,
        read=() if root == workdir else (str(root),),
        mask_paths=(str(mask),),
        mask_keep=(str(kept),),
    )
    results = _probe(
        tmp_path,
        policy,
        [
            ["read", str(kept)],
            ["list", str(mask)],
            ["list", str(mask / "agents")],
            ["read", str(mask / "settings.json")],
            ["read", str(mask / "agents" / "theirs.md")],
            ["write", str(mask / "planted.json")],
            ["read", str(root / "README.md")],
        ],
    )
    staged, listed_mask, listed_agents, hidden, beside, planted, sibling = results
    assert staged == {"ok": "STAGED\n"}
    # The directories down to the kept file can be listed (sandbox._darwin_kept).
    assert "ok" in listed_mask, listed_mask
    assert "ok" in listed_agents, listed_agents
    assert "error" in hidden, hidden
    assert "error" in beside, beside
    assert "error" in planted, planted
    assert not (mask / "planted.json").exists()
    assert sibling == {"ok": "SIBLING\n"}


def test_a_mask_with_nothing_kept_cannot_even_be_listed(tmp_path, workdir):
    """opencode's system config directory: masked whole, nothing kept."""
    config = tmp_path / "opencode"
    config.mkdir()
    (config / "opencode.json").write_text("{}\n")
    policy = _policy(workdir, read=(str(tmp_path),), mask_paths=(str(config),))
    listed, read = _probe(
        tmp_path, policy, [["list", str(config)], ["read", str(config / "opencode.json")]]
    )
    assert "error" in listed, listed
    assert "error" in read, read


# --- Loopback TCP -------------------------------------------------------------------


def test_loopback_is_denied_on_a_port_nobody_allowed(tmp_path, workdir, tcp_listener):
    service = tcp_listener()
    (result,) = _probe(tmp_path, _policy(workdir), [["tcp", service.port]])
    assert "error" in result, result
    assert service.accepted == 0


def test_an_allowed_port_stays_denied_on_loopback_unless_re_allowed(
    tmp_path, workdir, tcp_listener
):
    """SBPL takes the last matching rule: the `localhost:*` deny follows the
    `*:PORT` allow, so a port allowed on any host is still closed on loopback.
    Built by hand, because every allowed path through netpolicy re-allows."""
    service = tcp_listener()
    policy = sandbox.policy_for(
        workdir,
        str(_PYTHON),
        (),
        runtime_read=(str(_STDLIB),),
        net_ports=(*netpolicy.BASE_PORTS, service.port),
    )
    (result,) = _probe(tmp_path, policy, [["tcp", service.port]])
    assert "error" in result, result
    assert service.accepted == 0


def test_allow_port_reaches_a_localhost_server_and_only_that_one(tmp_path, workdir, tcp_listener):
    """`--allow-port` / `providers set-ports` to a local model server (0.14.0)."""
    model, other = tcp_listener(), tcp_listener()
    policy = _policy(workdir, configured=(model.port,))
    allowed, denied = _probe(tmp_path, policy, [["tcp", model.port], ["tcp", other.port]])
    assert allowed == {"ok": "pong"}
    assert "error" in denied, denied
    assert other.accepted == 0


def test_a_loopback_proxy_in_the_friends_environment_is_reachable(tmp_path, workdir, tcp_listener):
    proxy = tcp_listener()
    policy = _policy(workdir, env={"HTTPS_PROXY": f"http://127.0.0.1:{proxy.port}"})
    (result,) = _probe(tmp_path, policy, [["tcp", proxy.port]])
    assert result == {"ok": "pong"}


# --- opencode's afriend-started server (#16) ---------------------------------------


def test_the_server_accepts_on_its_chosen_port_and_the_friend_connects(tmp_path, workdir):
    """dispatch runs the server and the friend under one policy: the chosen
    port is admitted for connect, re-allowed on loopback, and listenable."""
    port = cliserver.free_port()
    policy = _policy(workdir, server=(port,))
    server = subprocess.Popen(
        _argv(tmp_path, policy, [["serve", port]], "server"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        cwd=workdir,
    )
    try:
        assert server.stdout is not None
        ready = json.loads(server.stdout.readline() or "null")
        if ready != {"ready": port}:
            server.kill()
            pytest.fail(f"server did not listen: {ready} {server.communicate()}")
        (client,) = _probe(tmp_path, policy, [["tcp", port]], "friend")
        out, err = server.communicate(timeout=30)
    finally:
        server.kill()
        server.wait()
    assert client == {"ok": "served:ping"}
    assert json.loads(out.splitlines()[-1]) == [{"ok": "ping"}], err


def test_the_server_cannot_listen_on_any_other_port(tmp_path, workdir):
    chosen, other = cliserver.free_port(), cliserver.free_port()
    policy = _policy(workdir, server=(chosen,))
    (result,) = _probe(tmp_path, policy, [["bind", other]])
    assert "error" in result, result


def test_without_a_server_nothing_can_listen(tmp_path, workdir):
    (result,) = _probe(tmp_path, _policy(workdir), [["bind", cliserver.free_port()]])
    assert "error" in result, result


def test_ephemeral_loopback_listen_allows_port_zero_while_denying_outbound(
    tmp_path, workdir, tcp_listener
):
    """agy 1.6.4 calls listen(127.0.0.1:0) at startup. Granting ephemeral
    bind/listen lets that succeed while keeping outbound loopback TCP denied."""
    (denied,) = _probe(tmp_path, _policy(workdir), [["bind", 0]])
    assert "error" in denied, denied

    service = tcp_listener()
    policy = _policy(workdir, listen_ephemeral=True)
    bind_res, tcp_res = _probe(tmp_path, policy, [["bind", 0], ["tcp", service.port]])
    assert bind_res == {"ok": True}
    assert "error" in tcp_res, tcp_res


# --- UDP ------------------------------------------------------------------------------


def test_udp_to_a_loopback_port_nobody_allowed_is_not_delivered(tmp_path, workdir, udp_listener):
    """The claim behind report.md giving SBPL no non-TCP caveat: Seatbelt's
    `remote ip` rules cover UDP, so the `localhost:*` deny stops a datagram."""
    (result,) = _probe(tmp_path, _policy(workdir), [["udp", udp_listener.port]])
    assert udp_listener.received() == [], f"datagram delivered; sendto said {result}"


def test_udp_to_an_allowed_loopback_port_is_delivered(tmp_path, workdir, udp_listener):
    policy = _policy(workdir, configured=(udp_listener.port,))
    (result,) = _probe(tmp_path, policy, [["udp", udp_listener.port]])
    assert result == {"ok": True}
    assert udp_listener.received() == [b"datagram"]


# --- Name resolution ----------------------------------------------------------------


def test_a_confined_friend_can_resolve_its_models_hostname(tmp_path, workdir):
    """A friend reaches its model by name. macOS answers getaddrinfo through
    mDNSResponder's UNIX socket, not by a datagram to port 53, so the port
    allows alone leave every confined friend unable to find its provider
    (`getaddrinfo ENOTFOUND`), while a numeric connection would still pass."""
    policy = _policy(workdir)
    # Reaching the resolver needs no network, so this half always runs.
    (reached,) = _probe(tmp_path, policy, [["unix", netpolicy.DARWIN_RESOLVER_SOCKET]])
    assert reached == {"ok": True}, reached
    try:
        socket.getaddrinfo(_RESOLVABLE_HOST, 443, type=socket.SOCK_STREAM)
    except OSError:
        return  # No public DNS on this machine: a lookup would fail unconfined too.
    (result,) = _probe(tmp_path, policy, [["resolve", _RESOLVABLE_HOST]], name="lookup")
    assert result == {"ok": True}, result
