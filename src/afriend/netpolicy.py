"""Which TCP ports a confined friend may connect to, and how that is enforced.

The friend must reach its model, so egress cannot simply be cut. What
CAN be cut is everything a review never needs: cloud metadata on port 80,
host loopback services, and (on Linux) host abstract UNIX sockets such as
the X server's. Both mechanisms here filter by PORT, not by host: Landlock
has no notion of an address, and SBPL rejects numeric addresses outright
(see sandbox's module docstring). So a confined friend may connect to any
host on an allowed port, and to nothing else.

The allowed set is the union of:

* `BASE_PORTS` -- 443 for the model API, 53 for DNS (a resolver is often on
  loopback, e.g. systemd-resolved's 127.0.0.53; it falls back to TCP for a
  large answer, and on Linux the seccomp filter on non-TCP sockets sends
  every query over TCP -- see netconfine);
* the port of every `HTTPS_PROXY` / `HTTP_PROXY` / `ALL_PROXY` (any case) in
  the friend's own environment, so a corporate proxy keeps working;
* the operator's user-level configuration (`afriend providers set-ports`),
  global and per provider;
* `afriend run --allow-port PORT` for one run.

A repository can widen none of them: user configuration lives under
`$XDG_CONFIG_HOME/afriend`, a roster entry accepts no port key, and a flag is
an explicit act on the command line.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import functools
from ipaddress import ip_address
from pathlib import Path
import stat
import subprocess
import sys
from urllib.parse import urlsplit

from . import execresolve, netconfine
from .errors import UsageError

BASE_PORTS: tuple[int, ...] = (53, 443)
PROXY_VARIABLES = frozenset({"HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"})
_DEFAULT_PROXY_PORTS = {"http": 80, "https": 443, "socks": 1080, "socks4": 1080, "socks5": 1080}
_LOOPBACK_NAMES = frozenset({"localhost", "localhost.localdomain"})
METADATA_PORT = 80

# Values of the `network_egress` field recorded per friend.
LANDLOCK = "landlock"
LANDLOCK_TCP_ONLY = "landlock-tcp-only"
SBPL = "sbpl"
UNFILTERED = "unfiltered"

# Values of the `non_tcp_egress` field recorded per bwrap friend: what the
# launcher's seccomp filter did to sockets Landlock cannot see (#19).
NON_TCP_BLOCKED = "seccomp"
NON_TCP_ALLOW_UDP = "seccomp-allows-udp"
NON_TCP_UNFILTERED = "unfiltered"
# The friend ran in its own network namespace behind the launcher's CONNECT
# proxy, with the full filter on as well: nothing but proxied TCP left it.
NON_TCP_NETNS_PROXY = "netns-proxy"
NON_TCP_VALUES = frozenset(
    {NON_TCP_BLOCKED, NON_TCP_ALLOW_UDP, NON_TCP_UNFILTERED, NON_TCP_NETNS_PROXY}
)
# Where a system interpreter for the in-sandbox helper may live: directories
# the sandbox binds read-only (sandbox._LINUX_SYSTEM_READ).
_SYSTEM_PYTHON_ROOTS = ("/usr", "/bin", "/opt")


def parse_port(raw: object, *, source: str) -> int:
    """One port, validated as an integer from 1 to 65535."""
    text = str(raw).strip() if not isinstance(raw, bool) else ""
    if isinstance(raw, int) and not isinstance(raw, bool):
        value = raw
    elif text.isdigit():
        value = int(text)
    else:
        raise UsageError(f"{source}: port must be an integer from 1 to 65535; got {raw!r}")
    if not 1 <= value <= 65535:
        raise UsageError(f"{source}: port must be an integer from 1 to 65535; got {raw!r}")
    return value


def parse_port_list(raw: str, *, source: str) -> tuple[int, ...]:
    """`"443,8080"` -> (443, 8080), sorted and deduplicated."""
    items = [item for item in raw.split(",") if item.strip()]
    if not items:
        raise UsageError(f"{source}: expected a comma-separated list of ports; got {raw!r}")
    return tuple(sorted({parse_port(item, source=source) for item in items}))


def normalize_ports(values: Iterable[object], *, source: str) -> tuple[int, ...]:
    return tuple(sorted({parse_port(value, source=source) for value in values}))


def _is_loopback(host: str) -> bool:
    if host.lower() in _LOOPBACK_NAMES:
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def proxy_endpoints(env: Mapping[str, str]) -> list[tuple[int, bool]]:
    """(port, is_loopback) for every proxy variable in `env` that parses.

    One that does not parse contributes nothing: the CLI cannot use it
    either, so admitting a guessed port would only widen the set.
    """
    return [(port, _is_loopback(host)) for port, host in _proxies(env)]


def _proxies(env: Mapping[str, str]) -> list[tuple[int, str]]:
    """(port, host) for every proxy variable in `env` that parses."""
    endpoints: list[tuple[int, str]] = []
    for name, value in sorted(env.items()):
        if name.upper() not in PROXY_VARIABLES or not value.strip():
            continue
        text = value.strip()
        parsed = urlsplit(text if "://" in text else f"http://{text}")
        try:
            port = parsed.port
        except ValueError:
            continue
        scheme = parsed.scheme.lower().removesuffix("h")  # socks5h -> socks5
        if port is None:
            port = _DEFAULT_PROXY_PORTS.get(scheme)
        if port is None or not parsed.hostname:
            continue
        endpoints.append((port, parsed.hostname))
    return endpoints


def _needs_no_dns(host: str) -> bool:
    """An address literal, or `localhost`, which every resolver answers
    from /etc/hosts without asking a name server."""
    if host.lower() == "localhost":
        return True
    try:
        ip_address(host)
    except ValueError:
        return False
    return True


def allowed_ports(env: Mapping[str, str], configured: Iterable[int] = ()) -> tuple[int, ...]:
    """The TCP ports one friend may connect to, sorted."""
    ports = set(BASE_PORTS) | set(configured) | {port for port, _ in proxy_endpoints(env)}
    return tuple(sorted(ports))


def loopback_proxy_ports(env: Mapping[str, str]) -> tuple[int, ...]:
    """Ports of proxies on loopback, which macOS must re-allow after its
    blanket localhost deny. (Linux cannot tell loopback from any other host.)"""
    return tuple(sorted({port for port, loopback in proxy_endpoints(env) if loopback}))


def loopback_ports(env: Mapping[str, str], configured: Iterable[int] = ()) -> tuple[int, ...]:
    """The ports macOS re-allows on localhost after its blanket deny: a
    loopback proxy the friend's own environment names, and every port the
    operator allowed explicitly (`--allow-port`, `providers set-ports`) --
    the usual reason for one is a model server on this machine, such as
    ollama on 11434. The base ports (53, 443) stay denied on loopback."""
    return tuple(sorted(set(loopback_proxy_ports(env)) | set(configured)))


@dataclass(frozen=True)
class LinuxSupport:
    """What Landlock can do for a bwrap friend on this host."""

    abi: int
    egress: str
    reason: str | None = None
    # Whether the launcher can also install its seccomp filter on non-TCP
    # sockets. Meaningful only where the launcher runs at all.
    seccomp: bool = False

    @property
    def filters_tcp(self) -> bool:
        return self.egress in {LANDLOCK, LANDLOCK_TCP_ONLY}


def _setuid(binary: str | None) -> bool:
    if not binary:
        return False
    try:
        return bool(Path(binary).stat().st_mode & stat.S_ISUID)
    except OSError:
        return False


@functools.lru_cache(maxsize=1)
def linux_support() -> LinuxSupport:
    """Probe once per process; dispatch and the run record must agree."""
    if not sys.executable:
        return LinuxSupport(0, UNFILTERED, "no Python interpreter path to start the launcher")
    if netconfine.syscall_numbers() is None:
        return LinuxSupport(0, UNFILTERED, "Landlock syscall numbers are unknown for this CPU")
    abi = netconfine.abi_version()
    if abi < netconfine.NET_ABI:
        detail = "no Landlock" if abi == 0 else f"Landlock ABI {abi}"
        return LinuxSupport(abi, UNFILTERED, f"this kernel has {detail}; TCP filtering needs ABI 4")
    # no_new_privs, which Landlock requires, stops a setuid binary gaining
    # privilege -- so a setuid-root bwrap could no longer create its
    # namespaces at all. Better an unfiltered network than no friend.
    if _setuid(execresolve.safe_which("bwrap")):
        return LinuxSupport(abi, UNFILTERED, "bwrap is setuid-root, which no_new_privs breaks")
    seccomp = netconfine.seccomp_available()
    if abi < netconfine.SCOPE_ABI:
        return LinuxSupport(
            abi,
            LANDLOCK_TCP_ONLY,
            f"Landlock ABI {abi} cannot scope abstract UNIX sockets or signals (needs ABI 6)",
            seccomp,
        )
    return LinuxSupport(abi, LANDLOCK, None, seccomp)


_LAUNCHER_MODES = {
    NON_TCP_BLOCKED: "block",
    NON_TCP_ALLOW_UDP: "allow-udp",
    NON_TCP_NETNS_PROXY: "proxy",
}


def launcher_prefix(
    ports: Iterable[int],
    ranges: Iterable[tuple[int, int]] = (),
    *,
    allow_udp: bool = False,
    netns_proxy: bool = False,
) -> list[str]:
    """argv that applies the ruleset, then execs what follows; [] if unsupported.

    Where the kernel takes a seccomp filter the launcher also refuses
    non-TCP sockets -- all of them, all but UDP for a CLI whose resolver
    cannot use TCP (`allow_udp`), or all of them with the friend in its own
    network namespace behind the launcher's proxy (`netns_proxy`).
    """
    if not linux_support().filters_tcp:
        return []
    argv = [sys.executable, "-I", str(Path(netconfine.__file__).resolve())]
    for port in sorted(set(ports)):
        argv += ["--allow-port", str(port)]
    for low, high in sorted(set(ranges)):
        argv += ["--allow-port-range", f"{low}-{high}"]
    mode = _LAUNCHER_MODES.get(
        non_tcp_for("bwrap", allow_udp=allow_udp, netns_proxy=netns_proxy) or ""
    )
    if mode is not None:
        argv += [netconfine.NON_TCP_FLAG, mode]
    return [*argv, "--"]


@functools.lru_cache(maxsize=1)
def sandbox_python() -> str | None:
    """A system interpreter the sandbox can see, for the netns helper, or None.

    afriend's own interpreter often lives in a virtualenv under the home
    directory, which the sandbox does not bind; a system one does. It must
    have `socket.send_fds` (3.9+), so it is asked, once.
    """
    candidates = [str(Path(sys.executable).resolve()), "/usr/bin/python3"]
    for candidate in dict.fromkeys(candidates):
        if not any(candidate.startswith(root + "/") for root in _SYSTEM_PYTHON_ROOTS):
            continue
        try:
            probe = subprocess.run(
                [candidate, "-I", "-S", "-c", "import socket; socket.send_fds"],
                capture_output=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            continue
        if probe.returncode == 0:
            return candidate
    return None


def wants_netns_proxy(honors_https_proxy: bool, env: Mapping[str, str]) -> bool:
    """Whether a UDP-resolver friend should run behind the launcher's proxy.

    Not when its own environment names a proxy: the launcher's does not
    chain to another, so that friend keeps the shared network (and UDP).
    """
    return honors_https_proxy and not proxy_endpoints(env)


def udp_resolver_problem(
    mechanism: str | None, udp_resolver: bool, honors_https_proxy: bool, env: Mapping[str, str]
) -> str | None:
    """Why a CLI whose resolver can only use UDP cannot run under bwrap
    here, or None when it can.

    afriend does not open UDP outside a network namespace: seccomp can
    refuse a UDP socket but cannot limit where its datagrams go. So such a
    CLI runs behind the netns proxy, or through a proxy of its own that it
    reaches without a name lookup (measured with codex 0.179.0 under the
    full filter: every connection, its model's included, went to an
    `HTTPS_PROXY` named `127.0.0.1` or `localhost`) -- or not at all.
    """
    if not udp_resolver or mechanism != "bwrap":
        return None
    netns = wants_netns_proxy(honors_https_proxy, env)
    if non_tcp_for(mechanism, netns_proxy=netns) != NON_TCP_BLOCKED:
        return None
    proxies = _proxies(env)
    if honors_https_proxy and proxies and all(_needs_no_dns(host) for _, host in proxies):
        return None
    if not honors_https_proxy:
        why = "and it does not send everything through HTTPS_PROXY"
    elif proxies:
        why = (
            "and its proxy is named by a host name it would look up over UDP; "
            "name the proxy by IP address or localhost"
        )
    else:
        why = (
            "and the network-namespace proxy that replaces DNS needs a system "
            "python3 (3.9+) under /usr, /bin or /opt, and none was found"
        )
    return (
        "refused: its resolver can only use UDP, which afriend does not open "
        f"outside a network namespace, {why}"
    )


def non_tcp_for(
    mechanism: str | None, *, allow_udp: bool = False, netns_proxy: bool = False
) -> str | None:
    """The `non_tcp_egress` value for a friend confined by `mechanism`.

    None off bwrap: Seatbelt's per-port rules already cover UDP, and an
    unconfined friend has no record at all. `netns_proxy` falls back to
    refusing UDP where no system interpreter can run the helper; dispatch
    refuses a friend that cannot work that way (`udp_resolver_problem`).
    """
    if mechanism != "bwrap":
        return None
    support = linux_support()
    if not support.filters_tcp or not support.seccomp:
        return NON_TCP_UNFILTERED
    if netns_proxy and sandbox_python() is not None:
        return NON_TCP_NETNS_PROXY
    return NON_TCP_ALLOW_UDP if allow_udp else NON_TCP_BLOCKED


def egress_for(mechanism: str | None) -> str:
    """The `network_egress` value for a friend confined by `mechanism`."""
    if mechanism == "sandbox-exec":
        return SBPL
    if mechanism == "bwrap":
        return linux_support().egress
    return UNFILTERED


def linux_downgrade(friends: list[str]) -> str | None:
    """The run's downgrade note when Landlock cannot do its whole job."""
    support = linux_support()
    if not friends or support.egress == LANDLOCK:
        return None
    names = ", ".join(friends)
    if support.egress == LANDLOCK_TCP_ONLY:
        return (
            f"network: {support.reason}. TCP egress of {names} is limited to their "
            "allowed ports, but host abstract UNIX sockets (for example the X server's "
            "@/tmp/.X11-unix/X0) stay reachable, and so does signalling host processes."
        )
    return (
        f"network: {support.reason}, so {names} share the host network with no egress "
        "filter: cloud metadata (169.254.169.254), host loopback services, and host "
        "abstract UNIX sockets (for example the X server's @/tmp/.X11-unix/X0) stay "
        "reachable."
    )


# The system resolver's socket (`/var/run` is a link to `/private/var/run`, and
# SBPL matches the resolved path).
DARWIN_RESOLVER_SOCKET = "/private/var/run/mDNSResponder"


def darwin_rules(
    ports: Iterable[int],
    loopback_ports: Iterable[int],
    listen_ports: Iterable[int] = (),
    *,
    listen_ephemeral: bool = False,
) -> list[str]:
    """SBPL network lines: per-port allows, the localhost deny, loopback
    proxies, and the loopback port an adapter's own server listens on."""
    allows = " ".join(f'(remote ip "*:{port}")' for port in sorted(set(ports)))
    lines = [
        "; The friend must reach its model -- but only outward, and",
        "; only on its allowed ports. SBPL cannot match a numeric address, so",
        "; cloud metadata (169.254.169.254:80) is unreachable because port 80",
        "; is not allowed, not because the address is named.",
        f"(allow network-outbound {allows})",
        "; Loopback is not 'its model': a database on 127.0.0.1 or another",
        "; dev server is exfiltration with extra steps. SBPL takes the last",
        "; matching rule, so this denies AFTER the allows above.",
        '(deny network-outbound (remote ip "localhost:*"))',
        "; Names: macOS answers getaddrinfo through mDNSResponder's UNIX",
        "; socket, not by a datagram to port 53, so without this a friend",
        "; cannot find its provider at all. It adds no reach: the port 53",
        "; allow above already lets a friend send any DNS query it likes.",
        f'(allow network-outbound (literal "{DARWIN_RESOLVER_SOCKET}"))',
    ]
    loopback = sorted(set(loopback_ports))
    if loopback:
        lines += [
            "; A proxy the friend's own environment names on loopback, and",
            "; ports the operator allowed explicitly (a local model server).",
            "(allow network-outbound "
            + " ".join(f'(remote ip "localhost:{port}")' for port in loopback)
            + ")",
        ]
    for port in sorted(set(listen_ports)):
        lines += [
            "; The server afriend started for this CLI, on the port it chose.",
            f'(allow network-bind (local ip "localhost:{port}"))',
            f'(allow network-inbound (local ip "localhost:{port}"))',
        ]
    if listen_ephemeral:
        lines += [
            "; Ephemeral loopback listener (bind/listen on 127.0.0.1:0) required at CLI startup;",
            "; outbound connections to localhost:* remain denied above.",
            '(allow network-bind (local ip "localhost:*"))',
            '(allow network-inbound (local ip "localhost:*"))',
        ]
    return lines


# Appended to every Landlock summary; report.md states it once per friend.
# The first is what a run without the seccomp filter -- and every run
# recorded before it existed -- gets.
NON_TCP_NOTE = "; UDP and other non-TCP traffic is not filtered"
_NON_TCP_NOTES = {
    NON_TCP_BLOCKED: (
        "; UDP and other non-TCP network sockets are refused (seccomp), so DNS goes over TCP"
    ),
    NON_TCP_ALLOW_UDP: (
        "; UDP is not filtered, because this CLI's resolver cannot use TCP; "
        "other non-TCP network sockets are refused (seccomp)"
    ),
    NON_TCP_NETNS_PROXY: (
        "; it ran in its own network namespace, so nothing it sent left the sandbox "
        "except TCP through afriend's CONNECT proxy to those ports (names resolved on "
        "the host), which refuses this host's loopback, link-local (cloud metadata) and "
        "unspecified addresses but not LAN ones; UDP and other non-TCP network sockets "
        "are refused (seccomp)"
    ),
}


def non_tcp_note(egress: str, non_tcp: str | None = None) -> str:
    """The summary's clause on non-TCP traffic; empty where Seatbelt rules it."""
    if egress in {SBPL, UNFILTERED}:
        return ""
    return _NON_TCP_NOTES.get(non_tcp or "", NON_TCP_NOTE)


def egress_summary(
    egress: str,
    ports: Iterable[int],
    ranges: Iterable[Iterable[int]] = (),
    non_tcp: str | None = None,
) -> str:
    """One report line's worth: what the friend could connect to."""
    listed = ", ".join(str(port) for port in sorted(set(ports)))
    spans = [list(span) for span in ranges]
    listed += "".join(f", {span[0]}-{span[-1]}" for span in spans if span)
    if egress == UNFILTERED:
        return "unfiltered (any host, any port)"
    text = f"TCP ports {listed} on any host ({egress})"
    if spans and egress != SBPL:
        text += (
            "; the range is there for this CLI's own random-port loopback server, but "
            "Landlock cannot tell loopback from any other host, so host loopback and LAN "
            "services on those ports are reachable too"
        )
    # Landlock rules TCP connect only (ABI 4+), so what happened to the rest
    # is the seccomp filter's doing; Seatbelt's `remote ip` covers UDP too.
    text += non_tcp_note(egress, non_tcp)
    if METADATA_PORT in set(ports):
        text += "; port 80 admits cloud metadata (169.254.169.254:80)"
    return text
