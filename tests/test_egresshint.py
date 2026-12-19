"""Blocked-port detection for an egress-filtered friend that failed.

Fixture provenance. REAL lines were captured on Linux (kernel Landlock ABI 8)
by running the client under `python -I src/afriend/netconfine.py
--allow-port 443 --` and connecting to 127.0.0.1:8080 (or the metadata
address on port 80); the matching ECONNREFUSED lines are the same clients
against a closed port with no launcher. CONSTRUCTED lines are the macOS
(Seatbelt, EPERM) spelling of a real Linux line, or a client format that
could not be reproduced here -- each says which.
"""

import pytest

from afriend import egresshint, netpolicy

LANDLOCK = netpolicy.LANDLOCK

# --- REAL captures (Linux Landlock, EACCES) ---------------------------------

NODE_NET = """Error: connect EACCES 127.0.0.1:8080 - Local (0.0.0.0:0)
    at internalConnect (node:net:1111:16)
    at defaultTriggerAsyncIdScope (node:internal/async_hooks:472:18)
    at node:net:1357:9
    at process.processTicksAndRejections (node:internal/process/task_queues:84:11) {
  errno: -13,
  code: 'EACCES',
  syscall: 'connect',
  address: '127.0.0.1',
  port: 8080
}
"""

NODE_FETCH = """TypeError: fetch failed
    at node:internal/deps/undici/undici:16381:13
    at process.processTicksAndRejections (node:internal/process/task_queues:103:5) {
  [cause]: Error: connect EACCES 127.0.0.1:8080 - Local (0.0.0.0:0)
      at internalConnect (node:net:1111:16)
    errno: -13,
    code: 'EACCES',
    syscall: 'connect',
    address: '127.0.0.1',
    port: 8080
  }
}
"""

RUST_REQWEST = (
    "Error: error sending request for url (http://127.0.0.1:8080/v1/responses): "
    "client error (Connect): tcp connect error: Permission denied (os error 13)\n"
)
RUST_REQWEST_METADATA = (
    "Error: error sending request for url (http://169.254.169.254/latest): "
    "client error (Connect): tcp connect error: Permission denied (os error 13)\n"
)
RUST_REQWEST_DEBUG = (
    'Debug: reqwest::Error { kind: Request, url: "http://127.0.0.1:8080/v1/responses", '
    'source: hyper_util::client::legacy::Error(Connect, ConnectError("tcp connect error", '
    '127.0.0.1:8080, Os { code: 13, kind: PermissionDenied, message: "Permission denied" })) }\n'
)
PY_REQUESTS = (
    "requests.exceptions.ConnectionError: HTTPConnectionPool(host='127.0.0.1', port=8080): "
    'Max retries exceeded with url: / (Caused by NewConnectionError("HTTPConnection('
    "host='127.0.0.1', port=8080): Failed to establish a new connection: [Errno 13] "
    'Permission denied"))\n'
)
PY_AIOHTTP = (
    "aiohttp.client_exceptions.ClientConnectorError: Cannot connect to host "
    "127.0.0.1:8080 ssl:default [Permission denied]\n"
)
CURL_VERBOSE = """*   Trying 127.0.0.1:8080...
* Immediate connect fail for 127.0.0.1: Permission denied
* Failed to connect to 127.0.0.1 port 8080 after 0 ms: Could not connect to server
* closing connection #0
curl: (7) Failed to connect to 127.0.0.1 port 8080 after 0 ms: Could not connect to server
"""

# --- REAL captures that name no port: deliberately no hint --------------------

PY_SOCKET = """Traceback (most recent call last):
  File "<string>", line 1, in <module>
    import socket; socket.create_connection(('127.0.0.1', 8080))
  File "/usr/lib/python3.14/socket.py", line 855, in create_connection
    sock.connect(sa)
PermissionError: [Errno 13] Permission denied
"""
CURL_QUIET = (
    "curl: (7) Failed to connect to 127.0.0.1 port 8080 after 0 ms: Could not connect to server\n"
)
CODEX = (
    "2026-12-19T20:39:44.701072Z ERROR codex_models_manager::manager: failed to refresh "
    "available models: Connection failed: error sending request\n"
    "ERROR: Reconnecting... waiting for network\n"
)
OPENCODE = "Error: Transport: EACCES: Was there a typo in the url or port?\n"

# --- REAL refusals and other non-blocks ---------------------------------------

NODE_REFUSED = "Error: connect ECONNREFUSED 127.0.0.1:9\n"
RUST_REFUSED = (
    "Error: error sending request for url (http://127.0.0.1:9/): client error (Connect): "
    "tcp connect error: Connection refused (os error 111)\n"
)
PY_REQUESTS_REFUSED = (
    "requests.exceptions.ConnectionError: HTTPConnectionPool(host='127.0.0.1', port=9): "
    'Max retries exceeded with url: / (Caused by NewConnectionError("HTTPConnection('
    "host='127.0.0.1', port=9): Failed to establish a new connection: [Errno 111] "
    'Connection refused"))\n'
)
AIOHTTP_REFUSED = (
    "aiohttp.client_exceptions.ClientConnectorError: Cannot connect to host 127.0.0.1:9 "
    "ssl:default [Connect call failed ('127.0.0.1', 9)]\n"
)
# CONSTRUCTED: the newer-curl verbose line (see CURL_CONNECT_DENIED) with a
# refusal; the local curl prints only the "Failed to connect" line for one.
CURL_REFUSED_VERBOSE = """*   Trying 127.0.0.1:9...
* connect to 127.0.0.1 port 9 from 127.0.0.1 port 40122 failed: Connection refused
* Failed to connect to 127.0.0.1 port 9 after 0 ms: Could not connect to server
"""

# --- CONSTRUCTED ----------------------------------------------------------------

# macOS spelling of NODE_NET: Seatbelt denies connect with EPERM.
NODE_EPERM = "Error: connect EPERM 10.0.0.5:9000 - Local (0.0.0.0:0)\n"
# macOS spelling of RUST_REQWEST.
RUST_EPERM = (
    "error sending request for url (https://llm.internal:8443/v1): client error (Connect): "
    "tcp connect error: Operation not permitted (os error 1)\n"
)
# macOS spelling of PY_REQUESTS.
PY_REQUESTS_EPERM = (
    "HTTPConnectionPool(host='llm.internal', port=8000): Max retries exceeded with url: / "
    "(Caused by NewConnectionError('<urllib3.connection.HTTPConnection object at 0x10>: "
    "Failed to establish a new connection: [Errno 1] Operation not permitted'))\n"
)
# Newer curl's verbose connect line (curl >= 8.x), with the denial on it.
CURL_CONNECT_DENIED = (
    "* connect to 127.0.0.1 port 6379 from 0.0.0.0 port 0 failed: Permission denied\n"
)
# Node over IPv6.
NODE_IPV6 = "Error: connect EACCES ::1:5432 - Local (:::0)\n"


def _ports(stderr="", provider_error=None, allowed=(53, 443), ranges=(), egress=LANDLOCK):
    return egresshint.blocked_ports(
        stderr,
        provider_error,
        egress=egress,
        allowed_ports=allowed,
        allowed_port_ranges=ranges,
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (NODE_NET, (8080,)),
        (NODE_FETCH, (8080,)),
        (RUST_REQWEST, (8080,)),
        (RUST_REQWEST_METADATA, (80,)),
        (RUST_REQWEST_DEBUG, (8080,)),
        (RUST_REQWEST + RUST_REQWEST_DEBUG, (8080,)),
        (PY_REQUESTS, (8080,)),
        (PY_AIOHTTP, (8080,)),
        (CURL_VERBOSE, (8080,)),
        (NODE_EPERM, (9000,)),
        (RUST_EPERM, (8443,)),
        (PY_REQUESTS_EPERM, (8000,)),
        (CURL_CONNECT_DENIED, (6379,)),
        (NODE_IPV6, (5432,)),
        (NODE_EPERM + NODE_NET, (8080, 9000)),
    ],
)
def test_a_blocked_connect_names_its_port(text, expected):
    assert _ports(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        PY_SOCKET,
        CURL_QUIET,
        CODEX,
        OPENCODE,
        NODE_REFUSED,
        RUST_REFUSED,
        PY_REQUESTS_REFUSED,
        AIOHTTP_REFUSED,
        CURL_REFUSED_VERBOSE,
        "Error: connect ETIMEDOUT 10.0.0.5:8080\n",
        "error sending request for url (http://10.0.0.5:8080/): operation timed out\n",
        "open /home/u/.config/x.json: permission denied\n",
        "Permission denied: the reviewed file says to connect to port 8080\n",
        "EACCES: permission denied, open '/etc/shadow'\n",
        "[Errno 13] Permission denied: '/repo/out.txt'\n",
        "",
    ],
)
def test_nothing_that_is_not_a_blocked_connect_produces_a_port(text):
    assert _ports(text) == ()


def test_a_port_already_allowed_is_not_reported():
    """Landlock never blocks an allowed port, so a denial there has some
    other cause -- and --allow-port could not fix it."""
    assert _ports(NODE_NET, allowed=(53, 443, 8080)) == ()


def test_a_port_inside_an_allowed_range_is_not_reported():
    assert _ports("Error: connect EACCES 127.0.0.1:40000\n", ranges=((32768, 60999),)) == ()


@pytest.mark.parametrize("egress", [netpolicy.UNFILTERED, None, "something-else"])
def test_an_unfiltered_friend_gets_no_hint(egress):
    """Without the egress filter, EACCES came from somewhere else."""
    assert _ports(NODE_NET, egress=egress) == ()


@pytest.mark.parametrize("egress", [netpolicy.LANDLOCK_TCP_ONLY, netpolicy.SBPL])
def test_every_filtering_mechanism_is_considered(egress):
    assert _ports(NODE_NET, egress=egress) == (8080,)


def test_the_provider_error_is_scanned_too():
    assert _ports("", provider_error=RUST_REQWEST) == (8080,)


@pytest.mark.parametrize("bad", ["0", "65536", "99999", "123456"])
def test_out_of_range_ports_are_ignored(bad):
    assert _ports(f"Error: connect EACCES 10.0.0.5:{bad}\n") == ()


def test_the_report_is_bounded():
    text = "".join(f"Error: connect EACCES 10.0.0.5:{port}\n" for port in range(9000, 9050))
    ports = _ports(text)
    assert len(ports) == egresshint.MAX_PORTS
    assert ports == tuple(range(9000, 9000 + egresshint.MAX_PORTS))


def test_only_the_tail_of_a_huge_stderr_is_scanned():
    head = "Error: connect EACCES 10.0.0.5:7000\n"
    filler = "x" * (egresshint.SCAN_CHARS + 10) + "\n"
    assert _ports(head + filler) == ()
    assert _ports(filler + head) == (7000,)


def test_curl_needs_the_denial_next_to_the_failed_connect():
    far = (
        "* Immediate connect fail for 127.0.0.1: Permission denied\n"
        + "* noise\n" * 5
        + "* Failed to connect to 127.0.0.1 port 8080 after 0 ms\n"
    )
    assert _ports(far) == ()


# --- the hint text ------------------------------------------------------------


def test_one_port_hint_text():
    assert egresshint.hint((8080,), "pi") == (
        "network: a connection to port 8080 was blocked by the egress policy; "
        "allow it with --allow-port 8080 (this run) or "
        "afriend providers set-ports pi 8080 (kept)"
    )


def test_several_ports_hint_text():
    assert egresshint.hint((8080, 9000), "codex") == (
        "network: connections to ports 8080, 9000 were blocked by the egress policy; "
        "allow them with --allow-port 8080 --allow-port 9000 (this run) or "
        "afriend providers set-ports codex 8080,9000 (kept)"
    )


def test_port_80_warns_about_cloud_metadata():
    text = egresshint.hint((80,), "pi")
    assert text.endswith("; allowing 80 re-admits the cloud metadata service (169.254.169.254)")


def test_a_provider_name_that_is_not_a_plain_identifier_is_not_echoed():
    text = egresshint.hint((8080,), "pi](http://evil)")
    assert "evil" not in text
    assert "set-ports <provider> 8080" in text


def test_the_hint_never_echoes_captured_text():
    """Only digits survive from the friend's output; a hostname in the
    capture must not reach the hint."""
    ports = _ports(RUST_EPERM + PY_REQUESTS_EPERM)
    text = egresshint.hint(ports, "pi")
    assert "llm.internal" not in text
    assert "http" not in text


# --- the kept command preserves the provider's configured ports ---------------


def test_the_kept_command_preserves_already_configured_ports():
    """`set-ports` replaces the provider's list, so the hint must carry the
    ports already there or following it would silently drop them."""
    text = egresshint.hint((8080,), "pi", configured=(11434,))
    assert "afriend providers set-ports pi 8080,11434 (kept)" in text
    # The one-run flag names only what was blocked.
    assert "allow it with --allow-port 8080 (this run)" in text


def test_the_kept_command_with_no_configured_ports_lists_only_the_blocked_one():
    text = egresshint.hint((8080,), "pi", configured=())
    assert "afriend providers set-ports pi 8080 (kept)" in text


def test_a_blocked_port_already_in_the_configured_list_is_not_repeated():
    text = egresshint.hint((8080, 9000), "pi", configured=(9000, 11434, 8080))
    assert "afriend providers set-ports pi 8080,9000,11434 (kept)" in text


def test_invalid_configured_ports_are_dropped_from_the_kept_command():
    text = egresshint.hint((8080,), "pi", configured=(0, 70000, True, 11434))  # type: ignore[arg-type]
    assert "afriend providers set-ports pi 8080,11434 (kept)" in text
