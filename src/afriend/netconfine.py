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
for UDP or any other non-TCP protocol (only TCP bind/connect, ABI 4+), so a
UDP datagram to a host loopback service or any other host on any port is
never checked; the report's egress line says so. Blocking UDP outright (a
seccomp filter on `socket`) would also block DNS, so it is not done. This
module runs on the HOST,
before bwrap: it builds a ruleset that handles `CONNECT_TCP` and allows it
only for the given ports, scopes abstract UNIX sockets and signals to the
domain (ABI 6+), sets `no_new_privs`, restricts itself, and execs the rest
of its argv. The domain is inherited across exec, so bwrap and everything
the friend starts run inside it.

**Run by path, stdlib only, on purpose.** The runner starts this file as
`python -I <path>/netconfine.py`: `-I` keeps a hostile working directory (the
friend's cwd is a checkout of the code under review) and `PYTHON*` variables
off `sys.path`, and running the file rather than `-m afriend.netconfine`
works however afriend was installed -- `-I` drops the user site-packages,
where a `pip --user` install lives. So this module imports nothing from
afriend.

Measured on Ubuntu 26.04 (kernel Landlock ABI 8, bwrap 0.11.1): the abstract
X0 socket gets EPERM, `169.254.169.254:80` and `127.0.0.1:22` get EACCES,
and `example.com:443` connects.
"""

import ctypes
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


def _port(raw: str) -> int:
    if not raw.isascii() or not raw.isdigit() or not 1 <= int(raw) <= 65535:
        raise ValueError(f"a port must be an integer from 1 to 65535, got {raw!r}")
    return int(raw)


def parse_args(argv: list[str]) -> tuple[list[int], list[str]]:
    """Split `--allow-port N | --allow-port-range LO-HI ... -- CMD ARGS`.

    Landlock has no range rule, so a range becomes one rule per port.
    """
    ports: list[int] = []
    index = 0
    while index < len(argv) and argv[index] != "--":
        flag = argv[index]
        if flag not in {"--allow-port", "--allow-port-range"} or index + 1 >= len(argv):
            raise ValueError(f"unexpected argument {flag!r}")
        raw = argv[index + 1]
        if flag == "--allow-port":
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
    try:
        ports, command = parse_args(sys.argv[1:] if argv is None else argv)
        restrict(ports)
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
