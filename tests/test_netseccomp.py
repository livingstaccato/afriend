"""The seccomp filter that refuses non-TCP sockets to a confined friend (#19).

Landlock rules TCP connect only, so a UDP datagram -- or an SCTP stream,
which Landlock does not check either -- reached any host and every host
loopback service. The unit tests run the generated BPF program through a
small interpreter, so what the filter decides for each socket call is
checked on any platform; the tests at the bottom install it for real inside
the real sandbox, because the claim is only worth making if something tried.
"""

import dataclasses
import errno
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys

import pytest

from afriend import netconfine, netpolicy, report, runmeta_contract, sandbox
from afriend.errors import UsageError

X86 = netconfine.seccomp_arch("x86_64")
ARM = netconfine.seccomp_arch("aarch64")
ALLOW = "allow"
# Linux's numbers, spelled out: the filter only ever runs on Linux, and the
# host's errno and socket modules differ elsewhere (macOS ENOSYS is 78, its
# AF_INET6 is 30; Windows has no AF_UNIX at all).
EACCES, ENOSYS = 13, 38

AF_UNIX, AF_INET, AF_INET6 = 1, 2, 10
AF_PACKET, AF_TIPC, AF_VSOCK = 17, 30, 40
IPPROTO_TCP = 6
IPPROTO_ICMP, IPPROTO_UDP, IPPROTO_SCTP, IPPROTO_MPTCP = 1, 17, 132, 262
SOCK_STREAM, SOCK_DGRAM, SOCK_RAW, SOCK_SEQPACKET = 1, 2, 3, 5
NONBLOCK_CLOEXEC = 0o4000 | 0o2000000


def run_bpf(program, nr, arch_value, args=(0, 0, 0, 0, 0, 0)):
    """Interpret the classic-BPF subset the filter uses over seccomp_data."""
    data = struct.pack("<iIQ6Q", nr, arch_value, 0, *args)
    acc, pc = 0, 0
    while True:
        code, jt, jf, k = program[pc]
        pc += 1
        if code == 0x20:  # ld w abs
            acc = struct.unpack_from("<I", data, k)[0]
        elif code == 0x54:  # and k
            acc &= k
        elif code == 0x15:  # jeq k
            pc += jt if acc == k else jf
        elif code == 0x35:  # jge k
            pc += jt if acc >= k else jf
        elif code == 0x06:  # ret k
            if k == netconfine.SECCOMP_RET_ALLOW:
                return ALLOW
            assert k & 0xFFFF0000 == netconfine.SECCOMP_RET_ERRNO, hex(k)
            return k & 0xFFFF
        else:
            raise AssertionError(f"unexpected opcode {code:#x}")


def socket_call(arch, domain, kind, proto=0, *, allow_udp=False):
    program = netconfine.seccomp_program(arch, allow_udp=allow_udp)
    return run_bpf(program, arch.socket, arch.audit_arch, (domain, kind, proto, 0, 0, 0))


# --- Architectures -------------------------------------------------------------


def test_the_filter_knows_x86_64_and_aarch64_numbers():
    assert (X86.audit_arch, X86.socket, X86.socketpair, X86.seccomp) == (0xC000003E, 41, 53, 317)
    assert (ARM.audit_arch, ARM.socket, ARM.socketpair, ARM.seccomp) == (0xC00000B7, 198, 199, 277)
    assert netconfine.seccomp_arch("amd64") == X86
    assert netconfine.seccomp_arch("arm64") == ARM


@pytest.mark.parametrize("machine", ["riscv64", "ppc64le", "s390x", "i686", "armv7l", "mips", ""])
def test_an_architecture_whose_numbers_are_not_known_gets_no_filter(machine):
    """Refuse to claim filtering where the syscall numbers were not checked."""
    assert netconfine.seccomp_arch(machine) is None
    assert netconfine.seccomp_available(machine) is False


@pytest.mark.parametrize("platform_name", ["win32", "darwin"])
def test_no_filter_is_available_off_linux_without_loading_libc(monkeypatch, platform_name):
    """`ctypes.CDLL(None)` raises TypeError on Windows; never reach it there."""

    def no_libc():
        raise TypeError("argument of type 'NoneType' is not iterable")

    monkeypatch.setattr(sys, "platform", platform_name)
    monkeypatch.setattr(netconfine, "_libc", no_libc)
    assert netconfine.seccomp_available("x86_64") is False


def test_a_big_endian_host_gets_no_filter(monkeypatch):
    """The filter reads each argument's low half at a little-endian offset."""
    monkeypatch.setattr(sys, "byteorder", "big")
    assert netconfine.seccomp_arch("x86_64") is None


def test_installing_where_libc_cannot_be_loaded_raises_oserror(monkeypatch):
    """`ctypes.CDLL(None)` raises TypeError on Windows, not OSError."""

    def windows_cdll(name, *args, **kwargs):
        if name is None:
            raise TypeError("argument of type 'NoneType' is not iterable")
        return original(name, *args, **kwargs)

    original = netconfine.ctypes.CDLL
    monkeypatch.setattr(netconfine.ctypes, "CDLL", windows_cdll)
    with pytest.raises(OSError, match="not defined"):
        netconfine.block_non_tcp(machine="x86_64")


def test_installing_on_an_unknown_architecture_raises():
    with pytest.raises(OSError, match="not defined"):
        netconfine.block_non_tcp(machine="mips")


# --- What the filter decides ----------------------------------------------------


@pytest.mark.parametrize("arch", [X86, ARM], ids=["x86_64", "aarch64"])
@pytest.mark.parametrize(
    ("domain", "kind", "proto"),
    [
        (AF_INET, SOCK_STREAM, 0),
        (AF_INET, SOCK_STREAM, IPPROTO_TCP),
        (AF_INET6, SOCK_STREAM | NONBLOCK_CLOEXEC, 0),
        (AF_UNIX, SOCK_DGRAM, 0),
        (AF_UNIX, SOCK_STREAM | NONBLOCK_CLOEXEC, 0),
        (netconfine.AF_NETLINK, SOCK_RAW, 0),
    ],
)
def test_tcp_unix_and_netlink_sockets_are_allowed(arch, domain, kind, proto):
    assert socket_call(arch, domain, kind, proto) == ALLOW


@pytest.mark.parametrize("arch", [X86, ARM], ids=["x86_64", "aarch64"])
@pytest.mark.parametrize(
    ("domain", "kind", "proto"),
    [
        (AF_INET, SOCK_DGRAM, 0),
        (AF_INET, SOCK_DGRAM | NONBLOCK_CLOEXEC, IPPROTO_UDP),
        (AF_INET6, SOCK_DGRAM, 0),
        (AF_INET, SOCK_DGRAM, IPPROTO_ICMP),
        (AF_INET, SOCK_RAW, IPPROTO_ICMP),
        (AF_INET6, SOCK_RAW, 0),
        # Landlock checks TCP only: an SCTP or MPTCP stream got past it.
        (AF_INET, SOCK_STREAM, IPPROTO_SCTP),
        (AF_INET, SOCK_STREAM, IPPROTO_MPTCP),
        (AF_INET, SOCK_SEQPACKET, IPPROTO_SCTP),
        # An unknown flag bit must not turn a stream into a pass.
        (AF_INET, SOCK_STREAM | 0x100, 0),
        (AF_PACKET, SOCK_RAW, 0),
        (AF_TIPC, SOCK_DGRAM, 0),
        (AF_VSOCK, SOCK_STREAM, 0),
    ],
)
def test_every_other_socket_is_refused_with_eacces(arch, domain, kind, proto):
    assert socket_call(arch, domain, kind, proto) == EACCES


@pytest.mark.parametrize("arch", [X86, ARM], ids=["x86_64", "aarch64"])
def test_allowing_udp_admits_udp_and_nothing_else(arch):
    """For a CLI whose resolver can only use UDP (codex's static musl)."""
    for kind, proto in ((SOCK_DGRAM, 0), (SOCK_DGRAM | NONBLOCK_CLOEXEC, IPPROTO_UDP)):
        for domain in (AF_INET, AF_INET6):
            assert socket_call(arch, domain, kind, proto, allow_udp=True) == ALLOW
    for kind, proto in ((SOCK_DGRAM, IPPROTO_ICMP), (SOCK_RAW, IPPROTO_UDP)):
        assert socket_call(arch, AF_INET, kind, proto, allow_udp=True) == EACCES
    assert socket_call(arch, AF_PACKET, SOCK_RAW, 0, allow_udp=True) == EACCES
    assert socket_call(arch, AF_INET, SOCK_STREAM, 0, allow_udp=True) == ALLOW


@pytest.mark.parametrize("arch", [X86, ARM], ids=["x86_64", "aarch64"])
def test_socketpair_is_unix_only(arch):
    program = netconfine.seccomp_program(arch)
    pair = arch.socketpair
    assert run_bpf(program, pair, arch.audit_arch, (AF_UNIX, 1, 0, 0, 0, 0)) == ALLOW
    assert run_bpf(program, pair, arch.audit_arch, (AF_TIPC, 2, 0, 0, 0, 0)) == EACCES


@pytest.mark.parametrize("arch", [X86, ARM], ids=["x86_64", "aarch64"])
def test_io_uring_is_refused_because_it_creates_sockets_unseen(arch):
    program = netconfine.seccomp_program(arch)
    for nr in arch.io_uring:
        assert run_bpf(program, nr, arch.audit_arch) == ENOSYS


@pytest.mark.parametrize("arch", [X86, ARM], ids=["x86_64", "aarch64"])
def test_a_foreign_abi_is_refused_whole(arch):
    """i386's socketcall hides its arguments behind a pointer."""
    program = netconfine.seccomp_program(arch)
    assert run_bpf(program, 102, 0x40000003) == ENOSYS  # AUDIT_ARCH_I386
    assert run_bpf(program, arch.socket, 0x40000028) == ENOSYS  # AUDIT_ARCH_ARM


def test_x32_syscalls_are_refused_on_x86_64():
    program = netconfine.seccomp_program(X86)
    x32_socket = 0x40000000 + 41
    assert run_bpf(program, x32_socket, X86.audit_arch, (AF_INET, 2, 0, 0, 0, 0)) == ENOSYS


@pytest.mark.parametrize("arch", [X86, ARM], ids=["x86_64", "aarch64"])
def test_unrelated_syscalls_pass(arch):
    program = netconfine.seccomp_program(arch)
    for nr in (0, 1, 3, 59, 63, 64, 221, 222):
        if nr not in (arch.socket, arch.socketpair):
            assert run_bpf(program, nr, arch.audit_arch) == ALLOW


def test_the_high_half_of_an_argument_is_ignored_as_the_kernel_does():
    """socket() takes ints; the kernel truncates, so the filter must too."""
    assert socket_call(X86, AF_INET | (1 << 32), SOCK_DGRAM) == EACCES
    assert socket_call(X86, AF_INET | (1 << 32), SOCK_STREAM) == ALLOW


# --- DNS: glibc's resolver over TCP ---------------------------------------------


def test_dns_over_tcp_is_added_to_existing_resolver_options():
    env = {"RES_OPTIONS": "ndots:2"}
    netconfine.dns_over_tcp(env)
    assert env["RES_OPTIONS"] == "ndots:2 use-vc"
    netconfine.dns_over_tcp(env)
    assert env["RES_OPTIONS"] == "ndots:2 use-vc"
    fresh: dict[str, str] = {}
    netconfine.dns_over_tcp(fresh)
    assert fresh == {"RES_OPTIONS": "use-vc"}


# --- The launcher ---------------------------------------------------------------


def test_the_launcher_reads_the_non_tcp_mode_before_the_separator():
    argv = ["--allow-port", "443", "--non-tcp", "block", "--", "bwrap", "--non-tcp", "x"]
    assert netconfine.parse_args(argv) == ([443], ["bwrap", "--non-tcp", "x"])
    assert netconfine.non_tcp_mode(argv) == "block"
    assert netconfine.non_tcp_mode(["--allow-port", "443", "--", "x"]) is None
    with pytest.raises(ValueError, match="--non-tcp"):
        netconfine.parse_args(["--non-tcp", "sometimes", "--", "x"])


@pytest.mark.parametrize(
    ("mode", "allow_udp", "res"), [("block", False, True), ("allow-udp", True, False)]
)
def test_the_launcher_installs_the_filter_then_execs(monkeypatch, mode, allow_udp, res):
    calls = []
    monkeypatch.setattr(
        netconfine, "restrict", lambda ports, machine=None: calls.append("landlock")
    )
    monkeypatch.setattr(
        netconfine, "block_non_tcp", lambda machine=None, *, allow_udp: calls.append(allow_udp)
    )
    monkeypatch.delenv("RES_OPTIONS", raising=False)

    class Execd(Exception):
        pass

    def fake_exec(*_args):
        calls.append("exec")
        raise Execd

    monkeypatch.setattr(os, "execv", fake_exec)
    with pytest.raises(Execd):
        netconfine.main(["--allow-port", "443", "--non-tcp", mode, "--", "/bin/true"])
    assert calls == ["landlock", allow_udp, "exec"]
    assert ("use-vc" in os.environ.get("RES_OPTIONS", "")) is res


def test_the_launcher_refuses_to_exec_when_the_filter_fails(monkeypatch, capsys):
    """The run recorded non-TCP sockets as refused; running the friend
    without the filter would make that record false."""

    def broken(machine=None, *, allow_udp):
        raise OSError("prctl(PR_SET_SECCOMP): Invalid argument")

    monkeypatch.setattr(netconfine, "restrict", lambda ports, machine=None: 8)
    monkeypatch.setattr(netconfine, "block_non_tcp", broken)
    monkeypatch.setattr(os, "execv", lambda *_: pytest.fail("exec'd an unfiltered friend"))
    argv = ["--allow-port", "443", "--non-tcp", "block", "--", "/bin/true"]
    assert netconfine.main(argv) == netconfine.EXIT_REFUSED
    assert "refusing to start the friend" in capsys.readouterr().err


@pytest.fixture
def support(monkeypatch):
    real = netpolicy.linux_support

    def pin(egress=netpolicy.LANDLOCK, seccomp=True):
        monkeypatch.setattr(
            netpolicy, "linux_support", lambda: netpolicy.LinuxSupport(8, egress, None, seccomp)
        )

    yield pin
    real.cache_clear()


def _launcher(policy):
    wrapped = sandbox.wrap(["mycli"], sandbox.BWRAP, policy)
    return wrapped[: wrapped.index("--")]


def test_the_launcher_is_told_to_filter_when_the_kernel_can(support, tmp_path):
    support()
    policy = sandbox.SandboxPolicy(workdir=tmp_path, net_ports=(443,))
    assert _launcher(policy)[-2:] == ["--non-tcp", "block"]
    udp = dataclasses.replace(policy, allow_udp=True)
    assert _launcher(udp)[-2:] == ["--non-tcp", "allow-udp"]


def test_no_filter_is_requested_where_seccomp_is_missing(support, tmp_path):
    support(seccomp=False)
    policy = sandbox.SandboxPolicy(workdir=tmp_path, net_ports=(443,))
    assert "--non-tcp" not in _launcher(policy)


@pytest.mark.parametrize(
    ("egress", "seccomp", "allow_udp", "expected"),
    [
        (netpolicy.LANDLOCK, True, False, netpolicy.NON_TCP_BLOCKED),
        (netpolicy.LANDLOCK_TCP_ONLY, True, True, netpolicy.NON_TCP_ALLOW_UDP),
        (netpolicy.LANDLOCK, False, False, netpolicy.NON_TCP_UNFILTERED),
        (netpolicy.UNFILTERED, True, False, netpolicy.NON_TCP_UNFILTERED),
    ],
)
def test_what_is_recorded_matches_what_the_launcher_applies(
    support, egress, seccomp, allow_udp, expected
):
    support(egress, seccomp)
    assert netpolicy.non_tcp_for("bwrap", allow_udp=allow_udp) == expected
    assert netpolicy.non_tcp_for("sandbox-exec") is None
    assert netpolicy.non_tcp_for(None) is None


# --- The record -----------------------------------------------------------------


def test_the_summary_states_what_was_applied_to_non_tcp_traffic():
    blocked = netpolicy.egress_summary(netpolicy.LANDLOCK, (53, 443), (), netpolicy.NON_TCP_BLOCKED)
    assert "not filtered" not in blocked
    assert "UDP and other non-TCP network sockets are refused (seccomp)" in blocked
    udp = netpolicy.egress_summary(netpolicy.LANDLOCK, (53, 443), (), netpolicy.NON_TCP_ALLOW_UDP)
    assert "UDP is not filtered" in udp
    assert "other non-TCP network sockets are refused (seccomp)" in udp
    # Unfiltered, and every run recorded before the filter existed.
    for value in (netpolicy.NON_TCP_UNFILTERED, None):
        text = netpolicy.egress_summary(netpolicy.LANDLOCK, (53, 443), (), value)
        assert text.endswith(netpolicy.NON_TCP_NOTE)
    assert "UDP" not in netpolicy.egress_summary(
        netpolicy.SBPL, (53, 443), (), netpolicy.NON_TCP_BLOCKED
    )


def test_the_report_states_the_non_tcp_note_once_across_rounds():
    rows = [
        {
            "name": "pi-0",
            "round": round_no,
            "network_egress": netpolicy.LANDLOCK,
            "allowed_ports": ports,
            "non_tcp_egress": netpolicy.NON_TCP_BLOCKED,
        }
        for round_no, ports in ((1, [53, 443]), (2, [53, 443, 8080]))
    ]
    text = "\n".join(report._network_lines(rows))
    assert text.count("refused (seccomp)") == 1, text


def test_run_json_accepts_the_non_tcp_field_and_only_known_values():
    def row(value):
        return {
            "name": "o-0",
            "round": 1,
            "status": "ok",
            "model": None,
            "effort": None,
            "network_egress": "landlock",
            "non_tcp_egress": value,
        }

    for value in (
        netpolicy.NON_TCP_BLOCKED,
        netpolicy.NON_TCP_ALLOW_UDP,
        netpolicy.NON_TCP_UNFILTERED,
    ):
        runmeta_contract.normalize_friend_rows([row(value)], {"o-0"})
    for bad in ("maybe", 1, None):
        with pytest.raises(UsageError, match="non_tcp_egress"):
            runmeta_contract.normalize_friend_rows([row(bad)], {"o-0"})


def test_only_codex_declares_a_udp_only_resolver():
    """Measured: codex is a static musl binary whose resolver ignores
    RES_OPTIONS, so under the full filter it waits for the network forever.
    Every other shipped CLI resolves over TCP (glibc getaddrinfo, node's
    c-ares, bun, cgo Go)."""
    from afriend.adapters import load_adapters
    from afriend.paths import ADAPTER_DIR

    registry = load_adapters(ADAPTER_DIR)
    assert {n for n, a in registry.items() if a.sandbox_udp_resolver} == {"codex"}


def test_the_adapter_udp_field_must_be_a_boolean(tmp_path):
    from afriend.adapters import load_adapters
    from afriend.paths import ADAPTER_DIR

    source = (ADAPTER_DIR / "codex.toml").read_text(encoding="utf-8")
    (tmp_path / "codex.toml").write_text(
        source.replace("udp_resolver = true", 'udp_resolver = "yes"')
    )
    with pytest.raises(UsageError, match="udp_resolver must be a boolean"):
        load_adapters(tmp_path)


# --- Real containment ------------------------------------------------------------

_PROBE = r"""
import errno, json, socket, sys
def attempt(family, kind, proto, address, send):
    try:
        s = socket.socket(family, kind, proto)
    except OSError as exc:
        return "socket:" + errno.errorcode.get(exc.errno, str(exc.errno))
    s.settimeout(5)
    try:
        if send:
            s.sendto(b"x", address)
            return "sent"
        s.connect(address)
        return "connected"
    except OSError as exc:
        return errno.errorcode.get(exc.errno, str(exc.errno))
    finally:
        s.close()
udp_port, tcp_port = int(sys.argv[1]), int(sys.argv[2])
I4, I6, D, S = socket.AF_INET, socket.AF_INET6, socket.SOCK_DGRAM, socket.SOCK_STREAM
print(json.dumps({
    "udp_loopback": attempt(I4, D, 0, ("127.0.0.1", udp_port), True),
    "udp_external": attempt(I4, D, 0, ("192.0.2.1", 9), True),
    "udp6": attempt(I6, D, 0, ("::1", udp_port), True),
    "icmp": attempt(I4, socket.SOCK_RAW, socket.IPPROTO_ICMP, ("192.0.2.1", 0), True),
    "sctp": attempt(I4, S, 132, ("127.0.0.1", tcp_port), False),
    "tcp_allowed": attempt(I4, S, 0, ("127.0.0.1", tcp_port), False),
}))
"""


def _real_filter_or_skip() -> None:
    if not sys.platform.startswith("linux"):
        pytest.skip("seccomp and Landlock are Linux-only")
    if sandbox.detect() != sandbox.BWRAP:
        pytest.skip("bwrap is not installed")
    netpolicy.linux_support.cache_clear()
    support = netpolicy.linux_support()
    if not support.filters_tcp or not support.seccomp:
        pytest.skip(f"the launcher cannot filter here: {support}")
    if not Path("/usr/bin/python3").exists():
        pytest.skip("no /usr/bin/python3 to probe with inside the sandbox")


def _run_probe(tmp_path, allow_udp):
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.bind(("127.0.0.1", 0))
    tcp = socket.socket()
    tcp.bind(("127.0.0.1", 0))
    tcp.listen(4)
    try:
        workdir = tmp_path / "iso"
        workdir.mkdir(exist_ok=True)
        tcp_port = tcp.getsockname()[1]
        policy = sandbox.policy_for(workdir, None, (), net_ports=(53, 443, tcp_port))
        policy = dataclasses.replace(policy, allow_udp=allow_udp)
        command = ["/usr/bin/python3", "-I", "-c", _PROBE, str(udp.getsockname()[1]), str(tcp_port)]
        argv = sandbox.wrap(command, sandbox.BWRAP, policy)
        result = subprocess.run(argv, capture_output=True, text=True, cwd=workdir, timeout=60)
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)
    finally:
        udp.close()
        tcp.close()


@pytest.mark.sandbox
@pytest.mark.posix_only(reason="seccomp, Landlock and bwrap exist only on Linux")
def test_a_confined_friend_cannot_open_a_udp_or_other_non_tcp_socket(tmp_path):
    _real_filter_or_skip()
    result = _run_probe(tmp_path, allow_udp=False)
    refused = "socket:" + errno.errorcode[errno.EACCES]
    for key in ("udp_loopback", "udp_external", "udp6", "icmp", "sctp"):
        assert result[key] == refused, result
    assert result["tcp_allowed"] == "connected", result


@pytest.mark.sandbox
@pytest.mark.posix_only(reason="seccomp, Landlock and bwrap exist only on Linux")
def test_a_udp_resolver_friend_keeps_udp_and_loses_the_rest(tmp_path):
    _real_filter_or_skip()
    result = _run_probe(tmp_path, allow_udp=True)
    refused = "socket:" + errno.errorcode[errno.EACCES]
    assert result["udp_loopback"] == "sent", result
    assert result["icmp"] == refused, result
    assert result["sctp"] == refused, result
    assert result["tcp_allowed"] == "connected", result


@pytest.mark.sandbox
@pytest.mark.external
@pytest.mark.posix_only(reason="seccomp, Landlock and bwrap exist only on Linux")
def test_name_resolution_still_works_inside_the_filter(tmp_path):
    """glibc's resolver goes over TCP (RES_OPTIONS=use-vc); port 53 is allowed."""
    _real_filter_or_skip()
    try:
        socket.getaddrinfo("example.com", 443, type=socket.SOCK_STREAM)
    except OSError:
        pytest.skip("this host cannot resolve example.com")
    workdir = tmp_path / "iso"
    workdir.mkdir()
    policy = sandbox.policy_for(workdir, None, ())
    probe = (
        "import socket, sys\n"
        "try:\n"
        "    socket.socket(socket.AF_INET, socket.SOCK_DGRAM)\n"
        "    sys.exit('a UDP socket opened')\n"
        "except PermissionError:\n"
        "    pass\n"
        "print(socket.getaddrinfo('example.com', 443, type=socket.SOCK_STREAM)[0][4][0])\n"
    )
    argv = sandbox.wrap(["/usr/bin/getent", "hosts", "example.com"], sandbox.BWRAP, policy)
    result = subprocess.run(argv, capture_output=True, text=True, cwd=workdir, timeout=60)
    assert result.returncode == 0 and "example.com" in result.stdout, result.stderr
    argv = sandbox.wrap(["/usr/bin/python3", "-I", "-c", probe], sandbox.BWRAP, policy)
    result = subprocess.run(argv, capture_output=True, text=True, cwd=workdir, timeout=60)
    assert result.returncode == 0 and result.stdout.strip(), result.stderr


def test_doctor_says_what_happens_to_non_tcp_traffic(support, monkeypatch):
    from afriend import providerconfig
    from afriend.commands import doctor

    support()
    monkeypatch.setattr(sandbox, "detect", lambda *a, **k: sandbox.BWRAP)
    network = doctor._network(providerconfig.ProviderPolicy({}))
    assert network["non_tcp"] == netpolicy.NON_TCP_BLOCKED


def test_the_friend_row_records_the_non_tcp_filter(tmp_path):
    from test_egresshint_wiring import _outcome, _persist

    outcome = _outcome(failed=False)
    outcome.non_tcp_egress = netpolicy.NON_TCP_BLOCKED
    row = _persist(tmp_path / "a", outcome)
    assert row["non_tcp_egress"] == netpolicy.NON_TCP_BLOCKED
    assert runmeta_contract.normalize_friend_rows([row], {"pi-ops-0"})
    # A friend with no record (unconfined, or Seatbelt) gets no field.
    outcome.non_tcp_egress = None
    assert "non_tcp_egress" not in _persist(tmp_path / "b", outcome)


@pytest.mark.sandbox
@pytest.mark.posix_only(reason="seccomp, Landlock and bwrap exist only on Linux")
def test_dispatch_filters_and_records_non_tcp_per_adapter(tmp_path):
    """Through the real dispatch: the adapter's resolver decides the mode,
    the launcher receives it, and the outcome records what was applied."""
    _real_filter_or_skip()
    from test_sandbox import _spec_for, _unconfinable_adapter

    from afriend import dispatch

    prompt = tmp_path / "p.prompt"
    prompt.write_text("hi")
    plain = _unconfinable_adapter(binary="true")
    _s, _c, outcome, _p = dispatch._dispatch(
        _spec_for(), tmp_path, {"unconfinable": plain}, None, prompt, tmp_path / "s.json"
    )
    assert outcome.exit_code == 0, outcome.stderr
    assert netconfine.non_tcp_mode(outcome.argv) == "block"
    assert outcome.non_tcp_egress == netpolicy.NON_TCP_BLOCKED
    # A UDP-only resolver with no proxy to go through is refused, never
    # given UDP: seccomp cannot limit where a datagram goes.
    udp_only = dataclasses.replace(plain, sandbox_udp_resolver=True)
    _s, _c, outcome, _p = dispatch._dispatch(
        _spec_for(), tmp_path, {"unconfinable": udp_only}, None, prompt, tmp_path / "s.json"
    )
    assert outcome.exit_code is None
    assert outcome.failure_reason is not None
    assert outcome.failure_reason.startswith("refused: its resolver can only use UDP")
