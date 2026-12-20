"""Which TCP port a failed, egress-filtered friend was refused, and what to say.

A friend under the port allowlist (see netpolicy) that tries any other port
gets EACCES from Landlock or EPERM from Seatbelt, and the CLI prints its own
error -- which names neither the policy nor the fix. This reads that error
back and, when it names a port, records the port so the report and `afriend
status` can say how to allow it.

**Advice only.** Nothing here changes what a friend may connect to: the
allowlist still comes only from user configuration and explicit run flags.
A detected port is a suggestion for the user to accept or not.

**Conservative on purpose.** The text scanned is the friend's own stderr,
which the artifact under review can steer. So a port is reported only when
it is
* parsed as 1-65535 from an address that sits on the same line as a
  permission-denied connect error in a format a real client prints (or, for
  curl's verbose output, on the next few lines);
* not already allowed -- the filter cannot have refused it, so allowing it
  again would fix nothing;
* from a friend whose network was actually filtered.

Only the digits leave this module. No hostname, URL or other captured text is
ever echoed into a hint.

Formats, and where they came from (fixtures in tests/test_egresshint.py):
Node `net`/`fetch` (`connect EACCES 127.0.0.1:8080`), Rust reqwest/hyper
(`error sending request for url (...): ... tcp connect error: Permission
denied (os error 13)`, and its Debug form), Python requests/urllib3 and
aiohttp, and curl -v were captured under the real Landlock launcher. The
EPERM spellings are their macOS form. A client that prints no port -- Python's
bare `socket` (`PermissionError: [Errno 13] Permission denied`), httpx, quiet
curl, codex (`Connection failed: error sending request`), opencode (`EACCES:
Was there a typo in the url or port?`) -- produces no hint from its error.

**The configured endpoint, as a fallback.** When a failed filtered friend's
output says a connection failed but names no port, the port of the endpoint
its own configuration points at (endpointport) stands in -- if the allowlist
does not already hold it. Such a row carries `blocked_ports_source =
"config"`, and its hint says the port was inferred rather than seen refused.
"""

from collections.abc import Iterable, Mapping
import re
from typing import TYPE_CHECKING, TypeGuard
from urllib.parse import urlsplit

from . import endpointport, netpolicy

if TYPE_CHECKING:
    from .spawn import SpawnResult

FILTERED_EGRESS = frozenset({netpolicy.LANDLOCK, netpolicy.LANDLOCK_TCP_ONLY, netpolicy.SBPL})
# Bounds on what is scanned and reported: the last diagnostics are where a
# CLI's fatal error is, and a hint naming dozens of ports is not advice.
SCAN_CHARS = 64 * 1024
MAX_PORTS = 4
# `blocked_ports_source` when the port came from the friend's configuration.
FROM_CONFIG = "config"
# How many lines after curl's "Immediate connect fail" its port may appear.
_CURL_WINDOW = 3

_DENIED_TEXT = r"(?:Permission denied|Operation not permitted)"
_PORT = r"(?P<port>\d{1,6})(?!\d)"
_LINE_PATTERNS = (
    # Node net / undici fetch: `connect EACCES 127.0.0.1:8080 - Local ...`.
    re.compile(r"\bconnect (?:EACCES|EPERM) [0-9A-Fa-f.:\[\]%]*:" + _PORT),
    # hyper's ConnectError Debug form, as reqwest's `{:?}` prints it.
    re.compile(r'ConnectError\("tcp connect error", [^\s,]*:' + _PORT + r", Os \{ code: (?:13|1),"),
    # urllib3 2.x: `HTTPConnection(host='h', port=8080): Failed to establish
    # a new connection: [Errno 13] Permission denied`.
    re.compile(
        r"Connection\(host=[^\n]{0,300}?, port="
        + _PORT
        + r"\): Failed to establish a new connection: \[Errno (?:13|1)\] "
        + _DENIED_TEXT
    ),
    # urllib3 1.x names the port only on the pool.
    re.compile(
        r"ConnectionPool\(host=[^\n]{0,300}?, port="
        + _PORT
        + r"\): Max retries exceeded[^\n]{0,600}?Failed to establish a new connection: "
        r"\[Errno (?:13|1)\] " + _DENIED_TEXT
    ),
    # aiohttp: `Cannot connect to host h:8080 ssl:default [Permission denied]`.
    re.compile(r"Cannot connect to host \S*:" + _PORT + r" ssl:\S+ \[" + _DENIED_TEXT + r"\]"),
    # Newer curl -v: `connect to h port 6379 from ... failed: Permission denied`.
    re.compile(r"\bconnect to \S+ port " + _PORT + r" from \S+ port \d+ failed: " + _DENIED_TEXT),
)
# reqwest's Display: the port is in the URL, possibly implied by its scheme.
_REQWEST_RE = re.compile(
    r"error sending request for url \((?P<url>[A-Za-z][A-Za-z0-9+.-]*://[^\s()]+)\)"
    r"[^\n]{0,300}?tcp connect error: (?:Permission denied \(os error 13\)|"
    r"Operation not permitted \(os error 1\))"
)
_SCHEME_PORTS = {"http": 80, "ws": 80, "https": 443, "wss": 443}
_CURL_DENIED_RE = re.compile(r"Immediate connect fail for \S+: " + _DENIED_TEXT)
_CURL_FAILED_RE = re.compile(r"\bFailed to connect to \S+ port " + _PORT)
_PROVIDER_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,63}")


def _int_port(value: object) -> TypeGuard[int]:
    return type(value) is int and 1 <= value <= 65535


def _valid(port: int | None) -> int | None:
    return port if port is not None and 1 <= port <= 65535 else None


def _url_port(url: str) -> int | None:
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return None
    return _valid(port if port is not None else _SCHEME_PORTS.get(parts.scheme.lower()))


def _line_ports(line: str) -> list[int]:
    found: list[int] = []
    for pattern in _LINE_PATTERNS:
        found.extend(int(match["port"]) for match in pattern.finditer(line))
    for match in _REQWEST_RE.finditer(line):
        port = _url_port(match["url"])
        if port is not None:
            found.append(port)
    return found


def _scan(text: str) -> list[int]:
    found: list[int] = []
    curl_window = 0
    for line in text[-SCAN_CHARS:].splitlines():
        found.extend(_line_ports(line))
        if _CURL_DENIED_RE.search(line):
            curl_window = _CURL_WINDOW
            continue
        if curl_window:
            curl_window -= 1
            match = _CURL_FAILED_RE.search(line)
            if match:
                found.append(int(match["port"]))
                curl_window = 0
    return found


def blocked_ports(
    stderr: str,
    provider_error: str | None,
    *,
    egress: str | None,
    allowed_ports: Iterable[int],
    allowed_port_ranges: Iterable[Iterable[int]] = (),
) -> tuple[int, ...]:
    """Ports a filtered friend was refused that the allowlist does not hold."""
    if egress not in FILTERED_EGRESS:
        return ()
    allowed = set(allowed_ports)
    spans = [tuple(span) for span in allowed_port_ranges]
    ports: set[int] = set()
    for text in (stderr, provider_error or ""):
        for port in _scan(text):
            if _valid(port) is None or port in allowed:
                continue
            if any(len(span) == 2 and span[0] <= port <= span[1] for span in spans):
                continue
            ports.add(port)
    return tuple(sorted(ports)[:MAX_PORTS])


def for_outcome(outcome: "SpawnResult") -> tuple[int, ...]:
    """`blocked_ports` for one dispatched friend; () unless it failed."""
    if outcome.failure_reason is None:
        return ()
    return blocked_ports(
        outcome.stderr,
        outcome.provider_error,
        egress=outcome.network_egress,
        allowed_ports=outcome.allowed_ports,
        allowed_port_ranges=outcome.allowed_port_ranges,
    )


def from_config(outcome: "SpawnResult", endpoint_port: int | None) -> tuple[int, ...]:
    """The configured endpoint's port, for a filtered friend that failed to
    connect without naming a port, when the allowlist does not hold it."""
    if outcome.failure_reason is None or outcome.network_egress not in FILTERED_EGRESS:
        return ()
    if endpoint_port is None or not _int_port(endpoint_port):
        return ()
    if not endpointport.connection_failed(outcome.stdout, outcome.stderr, outcome.provider_error):
        return ()
    if endpoint_port in outcome.allowed_ports or any(
        low <= endpoint_port <= high for low, high in outcome.allowed_port_ranges
    ):
        return ()
    return (endpoint_port,)


def annotate(
    outcome: "SpawnResult", provider_ports: Iterable[int], endpoint_port: int | None = None
) -> None:
    """Record blocked ports, and the provider's own configured ports the
    kept command must preserve, on a dispatched friend's result."""
    outcome.blocked_ports = for_outcome(outcome)
    if not outcome.blocked_ports:
        outcome.blocked_ports = from_config(outcome, endpoint_port)
        if outcome.blocked_ports:
            outcome.blocked_ports_source = FROM_CONFIG
    outcome.provider_ports = tuple(provider_ports)


def hint(
    ports: Iterable[int],
    provider: object,
    configured: Iterable[int] = (),
    *,
    source: object = None,
) -> str:
    """The report line for blocked `ports`; built from digits and a checked name.

    `configured` is the provider's own `set-ports` list. That command
    replaces the list, so the kept command names it merged with the blocked
    ports -- following the hint must not drop a port already configured.
    """
    listed = sorted({port for port in ports if _int_port(port)})
    kept = sorted(set(listed) | {port for port in configured if _int_port(port)})
    name = provider if isinstance(provider, str) and _PROVIDER_RE.fullmatch(provider) else None
    keep = f"afriend providers set-ports {name or '<provider>'} {','.join(map(str, kept))}"
    flags = " ".join(f"--allow-port {port}" for port in listed)
    if source == FROM_CONFIG and listed:
        text = (
            f"network: the friend failed to connect, and the endpoint its configuration "
            f"names uses port {listed[0]}, which the egress policy does not allow; "
            f"allow it with {flags} (this run) or {keep} (kept)"
        )
    elif len(listed) == 1:
        text = (
            f"network: a connection to port {listed[0]} was blocked by the egress policy; "
            f"allow it with {flags} (this run) or {keep} (kept)"
        )
    else:
        text = (
            f"network: connections to ports {', '.join(map(str, listed))} were blocked by "
            f"the egress policy; allow them with {flags} (this run) or {keep} (kept)"
        )
    if netpolicy.METADATA_PORT in listed:
        text += "; allowing 80 re-admits the cloud metadata service (169.254.169.254)"
    return text


def check_recorded(row: Mapping[str, object]) -> str | None:
    """Why a saved friend row's `blocked_ports` cannot be true, or None.

    Re-derives the detector's own guarantees, so a hand-edited run.json can
    neither plant a hint on a friend that answered nor suggest re-opening a
    port the friend already had.
    """
    if "blocked_ports" not in row:
        if "blocked_ports_source" in row:
            return "blocked_ports_source needs blocked_ports"
        return "provider_ports needs blocked_ports" if "provider_ports" in row else None
    raw = row["blocked_ports"]
    ports = [port for port in raw if _int_port(port)] if type(raw) is list else []
    if type(raw) is not list or not raw or len(ports) != len(raw):
        return "blocked_ports must be a nonempty list of ports"
    if len(ports) > MAX_PORTS or ports != sorted(set(ports)):
        return "blocked_ports must be sorted, unique and at most 4 ports"
    if "blocked_ports_source" in row and (
        row["blocked_ports_source"] != FROM_CONFIG or len(ports) != 1
    ):
        return 'blocked_ports_source must be "config", with one port'
    status = row.get("status")
    if not isinstance(status, str) or not status.startswith("failed: "):
        return "blocked_ports is recorded only for a failed friend"
    if row.get("network_egress") not in FILTERED_EGRESS:
        return "blocked_ports needs a filtered network_egress"
    allowed = row.get("allowed_ports", [])
    spans = row.get("allowed_port_ranges", [])
    if type(spans) is not list or any(
        type(span) is not list or len(span) != 2 or not all(_int_port(end) for end in span)
        for span in spans
    ):
        return "allowed_port_ranges must be a list of [low, high]"
    for port in ports:
        if isinstance(allowed, list) and port in allowed:
            return "blocked_ports names a port that was already allowed"
        if any(span[0] <= port <= span[1] for span in spans):
            return "blocked_ports names a port inside an allowed range"
    if "provider_ports" in row:
        configured = row["provider_ports"]
        valid = [port for port in configured if _int_port(port)] if type(configured) is list else []
        if (
            type(configured) is not list
            or len(valid) != len(configured)
            or valid != sorted(set(valid))
            or not isinstance(allowed, list)
            or any(port not in allowed for port in valid)
        ):
            return "provider_ports must be sorted, unique ports the friend was allowed"
    return None


def recorded(row: Mapping[str, object]) -> tuple[int, ...]:
    """A row's blocked ports for display, or () if the field is not valid."""
    if "blocked_ports" not in row or check_recorded(row) is not None:
        return ()
    raw = row["blocked_ports"]
    assert isinstance(raw, list)
    return tuple(port for port in raw if _int_port(port))


def recorded_provider_ports(row: Mapping[str, object]) -> tuple[int, ...]:
    """A row's configured provider ports, or () when absent or invalid."""
    raw = row.get("provider_ports")
    if not recorded(row) or type(raw) is not list:
        return ()
    return tuple(port for port in raw if _int_port(port))


def row_hint(row: Mapping[str, object]) -> str | None:
    """The hint for a saved friend row, built only from validated digits."""
    ports = recorded(row)
    provider = row.get("provider", row.get("cli"))
    if not ports:
        return None
    return hint(
        ports, provider, recorded_provider_ports(row), source=row.get("blocked_ports_source")
    )
