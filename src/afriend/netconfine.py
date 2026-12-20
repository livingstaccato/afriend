"""Landlock network confinement launcher for a bwrap-confined friend.

bwrap shares the host network namespace on purpose (`--unshare-net` also cuts
the friend off from its own model), and that left three things reachable
from inside the sandbox that have nothing to do with reaching a model:

* cloud instance metadata (`169.254.169.254:80`), which hands out temporary
  cloud credentials;
* every host loopback service;
* every host *abstract* UNIX socket -- abstract names live in the network
  namespace, not the filesystem, so no bind controls them. The X server's
  `@/tmp/.X11-unix/X0` is one: a friend that can reach it can inject XTEST
  keystrokes into a terminal and run code outside the sandbox.

Landlock closes all three without a namespace -- for TCP. It has no rule
for UDP or any other non-TCP protocol (only TCP bind/connect, ABI 4+; ABI 8
still has none), so with `--non-tcp` this launcher also installs a
seccomp-BPF filter that refuses every non-TCP network socket (see the
section below). DNS survives because glibc's resolver -- and node's c-ares,
and a cgo Go binary through it -- honours `RES_OPTIONS=use-vc` and asks
over TCP on the allowed port 53. `--non-tcp allow-udp` keeps UDP for a CLI
whose resolver cannot do that (codex: static musl).

This module runs on the HOST, before bwrap: it builds a ruleset that
handles `CONNECT_TCP` and allows it only for the given ports, scopes
abstract UNIX sockets and signals to the domain (ABI 6+), sets
`no_new_privs`, restricts itself, installs the seccomp filter when asked,
and execs the rest of its argv. The domain and the filter are both
inherited across exec, so bwrap and everything the friend starts run
inside them.

**Run by path, stdlib only, on purpose.** The runner starts this file as
`python -I <path>/netconfine.py`: `-I` keeps a hostile working directory (the
friend's cwd is a checkout of the code under review) and `PYTHON*` variables
off `sys.path`, and running the file rather than `-m afriend.netconfine`
works however afriend was installed -- `-I` drops the user site-packages,
where a `pip --user` install lives. So this module imports nothing from
afriend.

Measured on Ubuntu 26.04 (kernel Landlock ABI 8, bwrap 0.11.1): the abstract
X0 socket gets EPERM, `169.254.169.254:80` and `127.0.0.1:22` get EACCES,
and `example.com:443` connects. With the filter (kernel 7.0, x86_64): UDP to
127.0.0.1 and to an external host, ICMP, AF_PACKET and an SCTP stream --
which Landlock let reach 127.0.0.1 -- all get EACCES at `socket()`, while
`getent hosts example.com`, node's `dns.lookup`, `dns.resolve4` and `fetch`,
bun's `fetch` and a cgo Go binary still resolve and connect. A pure-Go
binary and codex's musl resolver do not (UDP only).
"""

from collections.abc import MutableMapping
import ctypes
from dataclasses import dataclass
import os
from pathlib import Path
import platform
import sys

# Generic syscall numbers. Landlock arrived after the syscall tables were
# unified, so every mainstream architecture uses the same three; the odd ones
# out (mips, alpha, ia64) are simply not listed and fall back to "unknown".
_GENERIC_SYSCALLS = (444, 445, 446)
_GENERIC_MACHINES = frozenset(
    {
        "x86_64",
        "amd64",
        "i386",
        "i486",
        "i586",
        "i686",
        "aarch64",
        "arm64",
        "armv6l",
        "armv7l",
        "armv8l",
        "riscv64",
        "ppc64",
        "ppc64le",
        "s390x",
        "loongarch64",
    }
)

LANDLOCK_CREATE_RULESET_VERSION = 1
LANDLOCK_ACCESS_NET_CONNECT_TCP = 1 << 1
LANDLOCK_RULE_NET_PORT = 2
LANDLOCK_SCOPE_ABSTRACT_UNIX_SOCKET = 1 << 0
LANDLOCK_SCOPE_SIGNAL = 1 << 1
PR_SET_NO_NEW_PRIVS = 38

# The first ABI that can restrict TCP connect, and the first that can scope
# abstract UNIX sockets and signals.
NET_ABI = 4
SCOPE_ABI = 6

EXIT_REFUSED = 126


class _RulesetAttr(ctypes.Structure):
    _fields_ = [
        ("handled_access_fs", ctypes.c_uint64),
        ("handled_access_net", ctypes.c_uint64),
        ("scoped", ctypes.c_uint64),
    ]


class _NetPortAttr(ctypes.Structure):
    _fields_ = [("allowed_access", ctypes.c_uint64), ("port", ctypes.c_uint64)]


def syscall_numbers(machine: str | None = None) -> tuple[int, int, int] | None:
    """(create_ruleset, add_rule, restrict_self) for `machine`, or None."""
    name = (platform.machine() if machine is None else machine).lower()
    return _GENERIC_SYSCALLS if name in _GENERIC_MACHINES else None


def _libc() -> ctypes.CDLL | None:
    try:
        return ctypes.CDLL(None, use_errno=True)
    except OSError:
        return None


def abi_version(machine: str | None = None) -> int:
    """The kernel's Landlock ABI, or 0 when there is none or it is unknowable.

    0 covers every way to fail: not Linux, an architecture whose syscall
    numbers are not known here, a kernel without Landlock (ENOSYS), one
    booted with it disabled (EOPNOTSUPP), and a seccomp filter refusing it.
    """
    if not sys.platform.startswith("linux"):
        return 0
    numbers = syscall_numbers(machine)
    libc = _libc()
    if numbers is None or libc is None:
        return 0
    version = libc.syscall(numbers[0], None, ctypes.c_size_t(0), LANDLOCK_CREATE_RULESET_VERSION)
    return version if isinstance(version, int) and version > 0 else 0


def ruleset_attr(abi: int) -> tuple[_RulesetAttr, int]:
    """The ruleset attribute for `abi` and the size to pass with it.

    The size matters: a kernel older than ABI 6 knows a 16-byte struct, and
    passing 24 bytes is accepted only because the trailing `scoped` field is
    then zero. Passing exactly what the kernel knows keeps that out of it.
    """
    if abi < NET_ABI:
        raise OSError(f"Landlock ABI {abi} cannot restrict TCP connect (needs {NET_ABI})")
    scoped = LANDLOCK_SCOPE_ABSTRACT_UNIX_SOCKET | LANDLOCK_SCOPE_SIGNAL if abi >= SCOPE_ABI else 0
    attr = _RulesetAttr(0, LANDLOCK_ACCESS_NET_CONNECT_TCP, scoped)
    size = ctypes.sizeof(_RulesetAttr) if scoped else _RulesetAttr.scoped.offset
    return attr, size


def _fail(what: str) -> OSError:
    errno = ctypes.get_errno()
    return OSError(errno, f"{what}: {os.strerror(errno)}")


def restrict(ports: list[int], machine: str | None = None) -> int:
    """Confine THIS process (and everything it later execs); return the ABI."""
    numbers = syscall_numbers(machine)
    libc = _libc()
    if numbers is None or libc is None:
        raise OSError(f"Landlock syscall numbers are unknown for {platform.machine()!r}")
    create, add_rule, restrict_self = numbers
    abi = abi_version(machine)
    attr, size = ruleset_attr(abi)
    fd = libc.syscall(create, ctypes.byref(attr), ctypes.c_size_t(size), 0)
    if fd < 0:
        raise _fail("landlock_create_ruleset")
    try:
        for port in sorted(set(ports)):
            rule = _NetPortAttr(LANDLOCK_ACCESS_NET_CONNECT_TCP, port)
            if libc.syscall(add_rule, fd, LANDLOCK_RULE_NET_PORT, ctypes.byref(rule), 0) != 0:
                raise _fail(f"landlock_add_rule(port {port})")
        if libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
            raise _fail("prctl(PR_SET_NO_NEW_PRIVS)")
        if libc.syscall(restrict_self, fd, 0) != 0:
            raise _fail("landlock_restrict_self")
    finally:
        os.close(fd)
    return abi


# --- Non-TCP sockets: a seccomp filter ----------------------------------------
#
# Landlock rules TCP only, so the same launcher installs a seccomp-BPF filter
# on `socket` and `socketpair`: AF_INET/AF_INET6 sockets may be TCP streams
# only, AF_UNIX and AF_NETLINK (local IPC and the kernel's own routing
# queries, which getaddrinfo makes) are left alone, and every other family
# -- AF_PACKET, AF_VSOCK, AF_TIPC... -- is refused. io_uring is refused too,
# because IORING_OP_SOCKET creates a socket without the `socket` syscall a
# filter can see. Syscalls of a foreign ABI (i386 on x86_64, x32) are
# refused whole: their socket calls have other numbers, and i386's
# `socketcall` hides its arguments behind a pointer a filter cannot read.


@dataclass(frozen=True)
class SeccompArch:
    """What the filter needs to know about one architecture."""

    audit_arch: int
    socket: int
    socketpair: int
    seccomp: int
    io_uring: tuple[int, int, int]
    # x86_64 also runs x32 syscalls: same AUDIT_ARCH, bit 30 set.
    x32_bit: int = 0


_X86_64 = SeccompArch(0xC000003E, 41, 53, 317, (425, 426, 427), x32_bit=0x40000000)
_AARCH64 = SeccompArch(0xC00000B7, 198, 199, 277, (425, 426, 427))
_SECCOMP_ARCHES = {"x86_64": _X86_64, "amd64": _X86_64, "aarch64": _AARCH64, "arm64": _AARCH64}

AF_UNIX, AF_INET, AF_INET6, AF_NETLINK = 1, 2, 10, 16
SOCK_STREAM = 1
SOCK_FLAGS = 0o4000 | 0o2000000  # SOCK_NONBLOCK | SOCK_CLOEXEC, same on both
IPPROTO_TCP, IPPROTO_UDP = 6, 17
SOCK_DGRAM = 2
EACCES, ENOSYS = 13, 38
SECCOMP_RET_ALLOW = 0x7FFF0000
SECCOMP_RET_ERRNO = 0x00050000
SECCOMP_MODE_FILTER = 2
SECCOMP_GET_ACTION_AVAIL = 2
PR_SET_SECCOMP = 22
# The glibc resolver option that sends every DNS query over TCP.
DNS_OVER_TCP = "use-vc"

_LD_W_ABS, _JEQ, _JGE, _AND, _RET = 0x20, 0x15, 0x35, 0x54, 0x06


def seccomp_arch(machine: str | None = None) -> SeccompArch | None:
    """The filter's numbers for `machine`, or None where they are not known.

    Little-endian only: the filter reads each argument's low 32 bits at a
    fixed offset, which is where a little-endian kernel puts them.
    """
    if sys.byteorder != "little":
        return None
    return _SECCOMP_ARCHES.get((platform.machine() if machine is None else machine).lower())


# A program line: a label (a str) or `(opcode, k[, jump-if-true[, jump-if-false]])`
# where a jump names a label and an absent one falls through.
_Line = (
    str | tuple[int, int] | tuple[int, int, str | None] | tuple[int, int, str | None, str | None]
)


def _assemble(lines: list[_Line]) -> list[tuple[int, int, int, int]]:
    """Resolve label names into BPF jump offsets."""
    labels: dict[str, int] = {}
    body: list[tuple[int, int, str | None, str | None]] = []
    for line in lines:
        if isinstance(line, str):
            labels[line] = len(body)
        else:
            code, k, *jumps = line
            jumps += [None] * (2 - len(jumps))
            body.append((code, k, jumps[0], jumps[1]))

    def offset(index: int, target: str | None) -> int:
        return 0 if target is None else labels[target] - index - 1

    return [
        (code, offset(index, true), offset(index, false), k)
        for index, (code, k, true, false) in enumerate(body)
    ]


def seccomp_program(
    arch: SeccompArch, *, allow_udp: bool = False
) -> list[tuple[int, int, int, int]]:
    """`(code, jt, jf, k)` BPF instructions refusing every non-TCP socket.

    `allow_udp` keeps plain UDP for a CLI whose resolver cannot use TCP;
    raw, ICMP, SCTP and every other family stay refused. Reads
    `struct seccomp_data`: nr at 0, arch at 4, args[i] at 16 + 8*i -- the
    low 32 bits, which is all the kernel reads of an `int` argument.
    """
    arg = [16 + 8 * i for i in range(3)]
    lines: list[_Line] = [
        (_LD_W_ABS, 4),
        (_JEQ, arch.audit_arch, None, "nosys"),
        (_LD_W_ABS, 0),
    ]
    if arch.x32_bit:
        lines.append((_JGE, arch.x32_bit, "nosys", None))
    lines += [(_JEQ, nr, "nosys", None) for nr in arch.io_uring]
    lines += [
        (_JEQ, arch.socket, "socket", None),
        (_JEQ, arch.socketpair, "socketpair", "allow"),
        "socket",
        (_LD_W_ABS, arg[0]),
        (_JEQ, AF_UNIX, "allow", None),
        (_JEQ, AF_NETLINK, "allow", None),
        (_JEQ, AF_INET, "inet", None),
        (_JEQ, AF_INET6, "inet", "acces"),
        "inet",
        (_LD_W_ABS, arg[1]),
        (_AND, ~SOCK_FLAGS & 0xFFFFFFFF),
        (_JEQ, SOCK_STREAM, None, "dgram" if allow_udp else "acces"),
        (_LD_W_ABS, arg[2]),
        (_JEQ, 0, "allow", None),
        (_JEQ, IPPROTO_TCP, "allow", "acces"),
    ]
    if allow_udp:
        lines += [
            "dgram",
            (_JEQ, SOCK_DGRAM, None, "acces"),
            (_LD_W_ABS, arg[2]),
            (_JEQ, 0, "allow", None),
            (_JEQ, IPPROTO_UDP, "allow", "acces"),
        ]
    lines += [
        "socketpair",
        (_LD_W_ABS, arg[0]),
        (_JEQ, AF_UNIX, "allow", "acces"),
        "allow",
        (_RET, SECCOMP_RET_ALLOW),
        "acces",
        (_RET, SECCOMP_RET_ERRNO | EACCES),
        "nosys",
        (_RET, SECCOMP_RET_ERRNO | ENOSYS),
    ]
    return _assemble(lines)


class _SockFilter(ctypes.Structure):
    _fields_ = [
        ("code", ctypes.c_uint16),
        ("jt", ctypes.c_uint8),
        ("jf", ctypes.c_uint8),
        ("k", ctypes.c_uint32),
    ]


class _SockFprog(ctypes.Structure):
    _fields_ = [("len", ctypes.c_ushort), ("filter", ctypes.POINTER(_SockFilter))]


def seccomp_available(machine: str | None = None) -> bool:
    """Whether this kernel can install the filter, without installing it.

    SECCOMP_GET_ACTION_AVAIL (Linux 4.14) answers for SECCOMP_RET_ERRNO;
    a kernel built without seccomp filters, or a filter already refusing the
    `seccomp` syscall, answers no.
    """
    arch = seccomp_arch(machine)
    libc = _libc()
    if not sys.platform.startswith("linux") or arch is None or libc is None:
        return False
    action = ctypes.c_uint32(SECCOMP_RET_ERRNO)
    return bool(libc.syscall(arch.seccomp, SECCOMP_GET_ACTION_AVAIL, 0, ctypes.byref(action)) == 0)


def block_non_tcp(machine: str | None = None, *, allow_udp: bool = False) -> None:
    """Install the filter on THIS process; it is inherited across exec.

    Needs `no_new_privs`, which `restrict` sets first.
    """
    arch = seccomp_arch(machine)
    libc = _libc()
    if arch is None or libc is None:
        raise OSError(f"the seccomp filter is not defined for {platform.machine()!r}")
    program = seccomp_program(arch, allow_udp=allow_udp)
    filters = (_SockFilter * len(program))(*(_SockFilter(*line) for line in program))
    fprog = _SockFprog(len(program), filters)
    if libc.prctl(PR_SET_SECCOMP, SECCOMP_MODE_FILTER, ctypes.byref(fprog), 0, 0) != 0:
        raise _fail("prctl(PR_SET_SECCOMP)")


def dns_over_tcp(env: MutableMapping[str, str]) -> None:
    """Make glibc's resolver use TCP, since its UDP socket is now refused."""
    current = env.get("RES_OPTIONS", "").split()
    if DNS_OVER_TCP not in current:
        env["RES_OPTIONS"] = " ".join([*current, DNS_OVER_TCP])


def _port(raw: str) -> int:
    if not raw.isascii() or not raw.isdigit() or not 1 <= int(raw) <= 65535:
        raise ValueError(f"a port must be an integer from 1 to 65535, got {raw!r}")
    return int(raw)


NON_TCP_FLAG = "--non-tcp"
# `--non-tcp block` refuses every non-TCP socket; `allow-udp` keeps UDP.
NON_TCP_MODES = ("block", "allow-udp")


def non_tcp_mode(argv: list[str]) -> str | None:
    """The `--non-tcp` mode before the `--`, or None when there is none."""
    head = argv[: argv.index("--")] if "--" in argv else argv
    for index, flag in enumerate(head[:-1]):
        if flag == NON_TCP_FLAG:
            return head[index + 1]
    return None


def parse_args(argv: list[str]) -> tuple[list[int], list[str]]:
    """Split `--allow-port N | --allow-port-range LO-HI | --non-tcp MODE
    ... -- CMD ARGS`.

    Landlock has no range rule, so a range becomes one rule per port.
    The `--non-tcp` mode is validated here and read by `non_tcp_mode`.
    """
    ports: list[int] = []
    index = 0
    while index < len(argv) and argv[index] != "--":
        flag = argv[index]
        if flag not in {"--allow-port", "--allow-port-range", NON_TCP_FLAG} or index + 1 >= len(
            argv
        ):
            raise ValueError(f"unexpected argument {flag!r}")
        raw = argv[index + 1]
        if flag == NON_TCP_FLAG:
            if raw not in NON_TCP_MODES:
                raise ValueError(f"--non-tcp must be one of {NON_TCP_MODES}, got {raw!r}")
        elif flag == "--allow-port":
            ports.append(_port(raw))
        else:
            low, sep, high = raw.partition("-")
            if not sep or _port(low) > _port(high):
                raise ValueError(f"--allow-port-range must be LOW-HIGH, got {raw!r}")
            ports.extend(range(_port(low), _port(high) + 1))
        index += 2
    command = argv[index + 1 :]
    if index >= len(argv) or not command:
        raise ValueError("expected `-- COMMAND [ARGS...]`")
    return ports, command


def main(argv: list[str] | None = None) -> int:
    """Apply the ruleset, then exec the command. Refuse rather than run open.

    The runner probed this same kernel before choosing to start this
    launcher and recorded the result in the run. Exec'ing the friend after a
    failed restriction would make that record false, so a failure here
    stops the friend instead.
    """
    args = sys.argv[1:] if argv is None else argv
    try:
        ports, command = parse_args(args)
        restrict(ports)
        mode = non_tcp_mode(args)
        if mode is not None:
            block_non_tcp(allow_udp=mode == "allow-udp")
            if mode == "block":
                # os.environ is what the exec below hands on.
                dns_over_tcp(os.environ)
    except (ValueError, OSError) as exc:
        print(f"afriend netconfine: refusing to start the friend: {exc}", file=sys.stderr)
        return EXIT_REFUSED
    try:
        if Path(command[0]).is_absolute():
            os.execv(command[0], command)
        os.execvp(command[0], command)
    except OSError as exc:
        print(f"afriend netconfine: cannot execute {command[0]!r}: {exc}", file=sys.stderr)
        return EXIT_REFUSED
    return EXIT_REFUSED  # pragma: no cover - exec does not return


if __name__ == "__main__":
    sys.exit(main())
