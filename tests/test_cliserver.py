"""A CLI's own server, started by afriend on a port afriend chose (#16).

opencode 2.5.1's `run --standalone` starts `serve --stdio --port 0`, so the
port was random and a confined opencode had to be granted the kernel's whole
ephemeral range. afriend now starts the server itself and grants that one
port. These tests drive the lifecycle against `fake_cliserver.py`, a stand-in
with opencode's readiness line and stdin-close exit.
"""

import contextlib
import dataclasses
import json
import os
from pathlib import Path
import signal
import socket
import sys
import threading
import time

import pytest

from afriend import cliserver, dispatch, netpolicy, sandbox
from afriend.adapters import FriendSpec, load_adapters
from afriend.authority import AuthorityPolicy
from afriend.errors import UsageError
from afriend.paths import ADAPTER_DIR

FAKE = str(Path(__file__).with_name("fake_cliserver.py"))


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # A zombie still answers kill(0); it is dead for every purpose here.
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return True
    return stat.rsplit(")", 1)[1].split()[0] != "Z"


def _server_command(port: int) -> list[str]:
    decl = load_adapters(ADAPTER_DIR)["opencode"].server
    assert decl is not None
    return [sys.executable, FAKE, *cliserver.server_args(decl, port)]


def _start(tmp_path, monkeypatch, mode="", **kwargs):
    monkeypatch.setenv("FAKE_SERVER_MODE", mode)
    port = cliserver.free_port()
    env = {**os.environ, "OPENCODE_PASSWORD": "pw"}
    return port, cliserver.start(_server_command(port), tmp_path, env, port, **kwargs)


# --- The declaration ----------------------------------------------------------


def test_opencode_declares_a_server_on_a_chosen_loopback_port():
    adapter = load_adapters(ADAPTER_DIR)["opencode"]
    assert adapter.server is not None
    assert "--standalone" not in adapter.base_argv
    args = cliserver.server_args(adapter.server, 41234)
    assert args[:2] == ["serve", "--stdio"]
    assert args[args.index("--hostname") + 1] == "127.0.0.1"
    assert args[args.index("--port") + 1] == "41234"
    assert cliserver.attach_args(adapter.server, 41234) == ["--server", "http://127.0.0.1:41234"]
    assert adapter.server.password_env == "OPENCODE_PASSWORD"


def test_only_opencode_declares_a_server():
    registry = load_adapters(ADAPTER_DIR)
    assert {name for name, a in registry.items() if a.server is not None} == {"opencode"}


@pytest.mark.parametrize(
    ("table", "message"),
    [
        ('argv = ["serve"]\nattach_argv = ["--server", "{url}"]', "server.argv must name {port}"),
        (
            'argv = ["serve", "{port}"]\nattach_argv = ["--server"]',
            "server.attach_argv must name {url}",
        ),
        (
            'argv = ["serve", "{port}"]\nattach_argv = ["{url}"]\npassword_env = 5',
            "server.password_env must be",
        ),
        ("argv = []\nattach_argv = []", "server.argv"),
    ],
)
def test_a_malformed_server_table_is_refused(tmp_path, table, message):
    source = (ADAPTER_DIR / "opencode.toml").read_text(encoding="utf-8")
    head, _, rest = source.partition("[server]\n")
    _, _, tail = rest.partition("\n\n")
    (tmp_path / "opencode.toml").write_text(f"{head}[server]\n{table}\n\n{tail}", encoding="utf-8")
    with pytest.raises(UsageError, match=message):
        load_adapters(tmp_path)


def test_a_server_needs_the_prompt_on_stdin(tmp_path):
    source = (ADAPTER_DIR / "opencode.toml").read_text(encoding="utf-8")
    (tmp_path / "opencode.toml").write_text(
        source.replace('prompt_mode = "stdin"', 'prompt_mode = "trailing-arg"'), encoding="utf-8"
    )
    with pytest.raises(UsageError, match="server needs prompt_mode = 'stdin'"):
        load_adapters(tmp_path)


def test_the_ephemeral_range_declaration_is_gone():
    """Nothing grants a port range any more, so its knob and note are gone."""
    source = (ADAPTER_DIR / "opencode.toml").read_text(encoding="utf-8")
    assert "loopback_ephemeral_ports" not in source
    assert not hasattr(netpolicy, "ephemeral_downgrade")
    assert not hasattr(netpolicy, "ephemeral_range")


def test_free_port_is_a_bindable_loopback_port():
    port = cliserver.free_port()
    assert 1024 <= port <= 65535
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", port))


# --- Lifecycle ------------------------------------------------------------------


def test_the_server_starts_answers_and_stops(tmp_path, monkeypatch):
    port, running = _start(tmp_path, monkeypatch, ready_timeout_s=30)
    assert isinstance(running, cliserver.RunningServer), running
    assert running.port == port
    with socket.create_connection(("127.0.0.1", port), timeout=5) as conn:
        conn.sendall(b"pw")
        assert json.loads(conn.recv(1024)) == {"auth": True}
    assert cliserver.stop(running) is False
    assert running.process.poll() is not None


def test_a_server_that_exits_before_it_is_ready_is_a_named_failure(tmp_path, monkeypatch):
    _port, failure = _start(tmp_path, monkeypatch, "die", ready_timeout_s=30)
    assert isinstance(failure, cliserver.StartFailure)
    assert failure.leaked is False
    assert "exited with code 3 before it was ready" in failure.reason
    assert "Failed to start server" in failure.reason


def test_a_server_reporting_another_port_is_refused_and_stopped(tmp_path, monkeypatch):
    pidfile = tmp_path / "pid"
    monkeypatch.setenv("FAKE_SERVER_PIDFILE", str(pidfile))
    port, failure = _start(tmp_path, monkeypatch, "wrongurl", ready_timeout_s=30)
    assert isinstance(failure, cliserver.StartFailure)
    assert failure.leaked is False
    assert f"http://127.0.0.1:{port + 1}" in failure.reason
    assert f"expected http://127.0.0.1:{port}" in failure.reason
    if sys.platform != "win32":
        assert not _alive(int(pidfile.read_text()))


def test_a_server_printing_something_else_first_is_refused(tmp_path, monkeypatch):
    _port, failure = _start(tmp_path, monkeypatch, "garbage", ready_timeout_s=30)
    assert (
        failure.reason
        == "opencode server failed to start: unexpected first line 'Listening, probably'"
    )


def test_a_server_that_never_gets_ready_is_stopped_at_the_deadline(tmp_path, monkeypatch):
    pidfile = tmp_path / "pid"
    monkeypatch.setenv("FAKE_SERVER_PIDFILE", str(pidfile))
    started = time.monotonic()
    _port, failure = _start(tmp_path, monkeypatch, "silent", ready_timeout_s=1.5)
    assert isinstance(failure, cliserver.StartFailure)
    assert failure.leaked is False
    assert "not ready after 1.5s" in failure.reason
    assert time.monotonic() - started < 15
    if sys.platform != "win32":
        assert not _alive(int(pidfile.read_text()))


def test_an_abort_stops_a_server_that_is_still_starting(tmp_path, monkeypatch):
    abort = threading.Event()
    threading.Timer(0.5, abort.set).start()
    _port, failure = _start(tmp_path, monkeypatch, "silent", ready_timeout_s=60, abort_event=abort)
    assert failure.reason == "the run was aborted while the opencode server was starting"


@pytest.mark.posix_only(reason="SIGTERM can be ignored only on POSIX")
def test_a_server_that_ignores_stdin_and_sigterm_is_still_killed(tmp_path, monkeypatch):
    monkeypatch.setattr(cliserver, "STOP_GRACE_S", 0.2)
    monkeypatch.setattr(cliserver.procgroup, "GRACE_SECONDS", 0.5)
    _port, running = _start(tmp_path, monkeypatch, "stubborn", ready_timeout_s=30)
    assert isinstance(running, cliserver.RunningServer), running
    assert cliserver.stop(running) is False
    assert running.process.poll() is not None


@pytest.mark.process
@pytest.mark.posix_only(reason="os.setsid() escapes a POSIX process group")
def test_a_setsid_descendant_holding_the_servers_pipes_is_a_suspected_orphan(tmp_path, monkeypatch):
    escapee = tmp_path / "escapee.pid"
    monkeypatch.setenv("FAKE_ESCAPEE_PIDFILE", str(escapee))
    _port, running = _start(tmp_path, monkeypatch, "escapee", ready_timeout_s=30)
    assert isinstance(running, cliserver.RunningServer), running
    try:
        for _ in range(100):
            if escapee.exists() and escapee.read_text():
                break
            time.sleep(0.05)
        started = time.monotonic()
        # The server itself exits cleanly and its group is empty: only the
        # still-open pipes show the descendant that got away.
        assert cliserver.stop(running) is True
        assert time.monotonic() - started < 15
        assert running.process.poll() is not None
        for thread in running._threads:
            thread.join(timeout=15)
            assert not thread.is_alive()
    finally:
        with contextlib.suppress(ProcessLookupError, ValueError, OSError):
            os.kill(int(escapee.read_text()), signal.SIGKILL)


# --- Dispatch ------------------------------------------------------------------


def _fake_opencode(**changes):
    adapter = load_adapters(ADAPTER_DIR)["opencode"]
    assert adapter.server is not None
    return dataclasses.replace(
        adapter,
        binary=sys.executable,
        base_argv=[FAKE, "run", "--format", "json"],
        envelope=None,
        server=dataclasses.replace(adapter.server, argv=(FAKE, *adapter.server.argv)),
        **changes,
    )


def _dispatch(tmp_path, adapter, *, confined, monkeypatch, abort_event=None, timeout=20):
    monkeypatch.setattr(sandbox, "detect", lambda: sandbox.BWRAP if confined else None)
    wrapped: list[tuple[list[str], sandbox.SandboxPolicy]] = []

    def fake_wrap(argv, _mechanism, policy, _profile=None):
        wrapped.append((list(argv), policy))
        return argv

    monkeypatch.setattr(sandbox, "wrap", fake_wrap)
    workdir = tmp_path / "work"
    workdir.mkdir(exist_ok=True)
    prompt = tmp_path / "p.prompt"
    prompt.write_text("Review the artifact.")
    spec = FriendSpec(
        name="opencode-0",
        cli="opencode",
        lens="general",
        model=None,
        effort=None,
        scope="doc",
        timeout=timeout,
    )
    _spec, _cap, outcome, _policy = dispatch._dispatch(
        spec,
        workdir,
        {"opencode": adapter},
        None,
        prompt,
        tmp_path / "schema.json",
        abort_event=abort_event,
        allow_unsandboxed=True,
        pass_env=("FAKE_SERVER_MODE", "FAKE_SERVER_PIDFILE", "FAKE_CLIENT_MODE"),
        authority_policy=AuthorityPolicy(("opencode",)),
    )
    return outcome, wrapped


@pytest.mark.process
@pytest.mark.parametrize("confined", [False, True])
def test_dispatch_runs_opencode_against_a_server_it_started(tmp_path, monkeypatch, confined):
    pidfile = tmp_path / "server.pid"
    monkeypatch.setenv("FAKE_SERVER_PIDFILE", str(pidfile))
    outcome, wrapped = _dispatch(
        tmp_path, _fake_opencode(), confined=confined, monkeypatch=monkeypatch
    )
    assert outcome.exit_code == 0, (outcome.failure_reason, outcome.stderr)
    reply = json.loads(outcome.stdout)
    # What keeps the chat hooks of the user's own settings out of a reviewer.
    assert reply["friend"] == "1"
    # The client reached the server afriend started, with the password
    # afriend gave both of them.
    assert reply["auth"] is True
    port = int(reply["server"].rsplit(":", 1)[1])
    assert outcome.argv[-2:] == ["--server", f"http://127.0.0.1:{port}"]
    assert "--standalone" not in outcome.argv
    if sys.platform != "win32":
        assert not _alive(int(pidfile.read_text()))
    if confined:
        # Server and client run under one policy: the one chosen port, no range.
        assert len(wrapped) == 2
        assert [argv[2] for argv, _ in wrapped] == ["serve", "run"]
        for _argv, policy in wrapped:
            assert port in policy.net_ports
            assert port in policy.net_loopback_ports
            assert policy.net_listen_ports == (port,)
            assert policy.net_port_ranges == ()
        assert port in outcome.allowed_ports
        assert outcome.allowed_port_ranges == ()
    else:
        assert wrapped == []


def _occupied() -> socket.socket:
    """A listener on a free loopback port, standing in for the process
    that takes the port between afriend choosing it and the server binding it."""
    held = socket.socket()
    held.bind(("127.0.0.1", 0))
    held.listen()
    return held


@pytest.mark.process
def test_a_taken_port_is_retried_and_only_the_bound_port_is_allowed(tmp_path, monkeypatch):
    held = _occupied()
    taken = held.getsockname()[1]
    real = cliserver.free_port
    chosen = iter([taken])
    monkeypatch.setattr(cliserver, "free_port", lambda: next(chosen, None) or real())
    try:
        outcome, wrapped = _dispatch(
            tmp_path, _fake_opencode(), confined=True, monkeypatch=monkeypatch
        )
    finally:
        held.close()
    assert outcome.exit_code == 0, (outcome.failure_reason, outcome.stderr)
    assert json.loads(outcome.stdout)["auth"] is True
    port = int(outcome.argv[-1].rsplit(":", 1)[1])
    assert port != taken
    # Two server attempts, each under a policy built for its own port, then
    # the friend under the policy for the port the server actually bound.
    assert [policy.net_listen_ports for _argv, policy in wrapped] == [
        (taken,),
        (port,),
        (port,),
    ]
    friend_policy = wrapped[-1][1]
    assert port in friend_policy.net_ports
    assert taken not in friend_policy.net_ports
    assert port in outcome.allowed_ports
    assert taken not in outcome.allowed_ports


@pytest.mark.process
def test_three_taken_ports_are_a_named_failure(tmp_path, monkeypatch):
    held = [_occupied() for _ in range(cliserver.ATTEMPTS)]
    ports = [sock.getsockname()[1] for sock in held]
    chosen = iter(ports)
    monkeypatch.setattr(cliserver, "free_port", lambda: next(chosen))
    try:
        outcome, _wrapped = _dispatch(
            tmp_path, _fake_opencode(), confined=True, monkeypatch=monkeypatch
        )
    finally:
        for sock in held:
            sock.close()
    assert outcome.exit_code is None
    assert outcome.failure_reason == (
        "opencode server failed to start: another process took each of the 3 ports "
        f"it was given ({', '.join(map(str, ports))})"
    )
    assert outcome.stdout == ""
    assert not any(str(port) in part for port in ports for part in outcome.argv)


@pytest.mark.process
def test_a_failed_start_that_leaked_is_not_retried_or_blamed_on_the_port(tmp_path, monkeypatch):
    held = _occupied()
    taken = held.getsockname()[1]
    monkeypatch.setenv("FAKE_SERVER_MODE", "die")
    monkeypatch.setattr(cliserver, "free_port", lambda: taken)
    real_stop = cliserver.stop
    stops: list[bool] = []

    def leaky_stop(running):
        real_stop(running)
        stops.append(True)
        return True

    monkeypatch.setattr(cliserver, "stop", leaky_stop)
    try:
        outcome, wrapped = _dispatch(
            tmp_path, _fake_opencode(), confined=True, monkeypatch=monkeypatch
        )
    finally:
        held.close()
    # One attempt: a survivor of that server may be what holds the port.
    assert len(stops) == 1
    assert [policy.net_listen_ports for _argv, policy in wrapped] == [(taken,), (taken,)]
    assert outcome.orphans_suspected is True
    assert outcome.failure_reason is not None
    assert "another process took" not in outcome.failure_reason
    assert "exited with code 3 before it was ready" in outcome.failure_reason
    assert "may have left processes running" in outcome.failure_reason


def test_a_leak_on_an_earlier_attempt_ends_the_launch(tmp_path, monkeypatch):
    plan = cliserver.plan("opencode", [], load_adapters(ADAPTER_DIR)["opencode"].server)
    results = iter([cliserver.StartFailure("first", leaked=True)])
    monkeypatch.setattr(cliserver, "start", lambda *_a, **_k: next(results))
    monkeypatch.setattr(cliserver, "port_taken", lambda _port: True)
    result, _port = cliserver.launch(
        plan, lambda _p: [], tmp_path, {}, timeout_s=10, abort_event=None
    )
    assert result == cliserver.StartFailure("first", leaked=True)


@pytest.mark.process
def test_the_password_is_never_in_argv(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENCODE_PASSWORD", "operator-secret")
    outcome, _wrapped = _dispatch(
        tmp_path, _fake_opencode(), confined=True, monkeypatch=monkeypatch
    )
    assert outcome.exit_code == 0, (outcome.failure_reason, outcome.stderr)
    assert json.loads(outcome.stdout)["auth"] is True
    assert not any("operator-secret" in part for part in outcome.argv)


@pytest.mark.process
def test_a_server_that_fails_to_start_fails_the_friend_without_running_it(tmp_path, monkeypatch):
    monkeypatch.setenv("FAKE_SERVER_MODE", "die")
    outcome, _wrapped = _dispatch(
        tmp_path, _fake_opencode(), confined=True, monkeypatch=monkeypatch
    )
    assert outcome.exit_code is None
    assert outcome.failure_reason is not None
    assert outcome.failure_reason.startswith("opencode server failed to start")
    assert outcome.stdout == ""


@pytest.mark.process
@pytest.mark.posix_only(reason="checks the server pid with kill(0)")
def test_an_aborted_friend_still_has_its_server_torn_down(tmp_path, monkeypatch):
    pidfile = tmp_path / "server.pid"
    monkeypatch.setenv("FAKE_SERVER_PIDFILE", str(pidfile))
    monkeypatch.setenv("FAKE_CLIENT_MODE", "hang")
    abort = threading.Event()
    threading.Timer(2.0, abort.set).start()
    started = time.monotonic()
    outcome, _wrapped = _dispatch(
        tmp_path, _fake_opencode(), confined=True, monkeypatch=monkeypatch, abort_event=abort
    )
    assert time.monotonic() - started < 40
    assert outcome.exit_code != 0
    assert not _alive(int(pidfile.read_text()))


@pytest.mark.sandbox
@pytest.mark.posix_only(reason="Landlock and bwrap exist only on Linux")
def test_confined_for_real_the_client_reaches_its_server_and_no_other_loopback_port(tmp_path):
    """The property #16 is about, under real bwrap and Landlock: the friend
    reaches the server afriend started on the one port it chose, and a host
    loopback service in the old ephemeral range is refused."""
    from test_netconfine import _DENIED, _listener, _real_landlock_or_skip

    _real_landlock_or_skip()
    other = _listener(socket.AF_INET, ("127.0.0.1", 0))
    workdir = tmp_path / "work"
    workdir.mkdir()
    script = workdir / "fake_cliserver.py"
    script.write_text(Path(FAKE).read_text(encoding="utf-8"), encoding="utf-8")
    probe = workdir / "probe.py"
    probe.write_text(
        "import errno, json, runpy, socket, sys\n"
        f"s = socket.socket(); s.settimeout(5)\n"
        "try:\n"
        f"    s.connect(('127.0.0.1', {other.getsockname()[1]})); other = 'connected'\n"
        "except OSError as e:\n"
        "    other = errno.errorcode.get(e.errno, str(e.errno))\n"
        "sys.stderr.write(json.dumps({'other': other}) + '\\n')\n"
        f"sys.argv = [{str(script)!r}, *sys.argv[1:]]\n"
        f"runpy.run_path({str(script)!r}, run_name='__main__')\n",
        encoding="utf-8",
    )
    adapter = load_adapters(ADAPTER_DIR)["opencode"]
    assert adapter.server is not None
    adapter = dataclasses.replace(
        adapter,
        binary="/usr/bin/python3",
        base_argv=[str(probe), "run", "--format", "json"],
        envelope=None,
        server=dataclasses.replace(adapter.server, argv=(str(script), *adapter.server.argv)),
    )
    prompt = tmp_path / "p.prompt"
    prompt.write_text("Review the artifact.")
    spec = FriendSpec(
        name="opencode-0",
        cli="opencode",
        lens="general",
        model=None,
        effort=None,
        scope="doc",
        timeout=30,
    )
    try:
        _spec, _cap, outcome, _policy = dispatch._dispatch(
            spec,
            workdir,
            {"opencode": adapter},
            None,
            prompt,
            tmp_path / "schema.json",
            authority_policy=AuthorityPolicy(("opencode",)),
        )
    finally:
        other.close()
    assert outcome.os_confined
    assert outcome.exit_code == 0, (outcome.failure_reason, outcome.stderr)
    assert json.loads(outcome.stdout)["auth"] is True
    assert json.loads(outcome.stderr.splitlines()[-1])["other"] in _DENIED
    assert outcome.allowed_port_ranges == ()


# --- The generated profiles -----------------------------------------------------


def test_the_darwin_profile_lets_the_server_listen_on_its_port_only(tmp_path):
    policy = sandbox.SandboxPolicy(
        workdir=tmp_path,
        net_ports=(53, 443, 41234),
        net_loopback_ports=(41234,),
        net_listen_ports=(41234,),
    )
    profile = sandbox.darwin_profile(policy)
    assert '(allow network-bind (local ip "localhost:41234"))' in profile
    assert '(allow network-inbound (local ip "localhost:41234"))' in profile
    # The client reaches it: localhost is denied, then this port re-allowed.
    deny = profile.index('(deny network-outbound (remote ip "localhost:*"))')
    assert profile.index('(remote ip "localhost:41234")') > deny
    assert "network-bind" not in sandbox.darwin_profile(sandbox.SandboxPolicy(workdir=tmp_path))


def test_the_linux_launcher_admits_the_server_port_and_no_range(support, tmp_path):
    support(8, netpolicy.LANDLOCK)
    policy = sandbox.SandboxPolicy(workdir=tmp_path, net_ports=(53, 443, 41234))
    wrapped = sandbox.wrap(["opencode"], sandbox.BWRAP, policy)
    allowed = [wrapped[i + 1] for i, part in enumerate(wrapped) if part == "--allow-port"]
    assert allowed == ["53", "443", "41234"]
    assert "--allow-port-range" not in wrapped


@pytest.fixture
def support(monkeypatch):
    real = netpolicy.linux_support

    def pin(abi, egress, reason=None):
        monkeypatch.setattr(
            netpolicy, "linux_support", lambda: netpolicy.LinuxSupport(abi, egress, reason)
        )

    yield pin
    real.cache_clear()
