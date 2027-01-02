"""A stand-in for `opencode serve --stdio` and `opencode run --server`.

`serve` binds the port it is given, prints the readiness line opencode
prints (`{"url": ...}`), answers each connection with the password it was
started with, and exits when its stdin closes -- the lifecycle afriend relies
on. Anything else is the client: it connects to `--server`, sends its own
password, and prints what came back as one JSON line.

`FAKE_SERVER_MODE` makes `serve` misbehave: `die` exits before it is ready,
`silent` never prints the readiness line, `wrongurl` reports a port it was
not given, `garbage` prints something else first, `stubborn` ignores both
stdin closing and SIGTERM, `escapee` leaves a `setsid()` descendant holding
its stdout and stderr (its pid in `FAKE_ESCAPEE_PIDFILE`).
`FAKE_SERVER_PIDFILE` records the serving process's pid. `FAKE_CLIENT_MODE`
`hang` makes the client sleep after connecting.
"""

import contextlib
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import threading
import time


def _serve(args: list[str]) -> int:
    host = args[args.index("--hostname") + 1]
    port = int(args[args.index("--port") + 1])
    mode = os.environ.get("FAKE_SERVER_MODE", "")
    pidfile = os.environ.get("FAKE_SERVER_PIDFILE")
    if pidfile:
        Path(pidfile).write_text(str(os.getpid()))
    if mode == "die":
        sys.stderr.write(f"Failed to start server on port {port}\n")
        return 3
    password = os.environ.get("OPENCODE_PASSWORD", "")
    listener = socket.socket()
    listener.bind((host, port))
    listener.listen()

    def answer() -> None:
        while True:
            conn, _ = listener.accept()
            with conn:
                got = conn.recv(1024).decode()
                conn.sendall(json.dumps({"auth": got == password and bool(password)}).encode())

    threading.Thread(target=answer, daemon=True).start()
    if mode == "stubborn":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    if mode == "garbage":
        print("Listening, probably", flush=True)
    elif mode != "silent":
        reported = port + 1 if mode == "wrongurl" else port
        print(json.dumps({"url": f"http://{host}:{reported}"}), flush=True)
    if mode == "escapee":
        # Inherits stdout and stderr, in a session of its own: invisible to
        # a process-group sweep, but still holding the server's pipes.
        child = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            stdin=subprocess.DEVNULL,
            start_new_session=True,
        )
        Path(os.environ["FAKE_ESCAPEE_PIDFILE"]).write_text(str(child.pid))
    sys.stdin.read()
    if mode == "stubborn":
        while True:
            time.sleep(1)
    return 0


def _client(args: list[str]) -> int:
    url = args[args.index("--server") + 1]
    port = int(url.rsplit(":", 1)[1])
    sys.stdin.read()
    with socket.create_connection(("127.0.0.1", port), timeout=5) as conn:
        conn.sendall(os.environ.get("OPENCODE_PASSWORD", "").encode())
        reply = json.loads(conn.recv(1024).decode())
    if os.environ.get("FAKE_CLIENT_MODE") == "hang":
        with contextlib.suppress(KeyboardInterrupt):
            time.sleep(120)
    print(json.dumps({"server": url, "friend": os.environ.get("AFRIEND_FRIEND"), **reply}))
    return 0


def main(args: list[str]) -> int:
    if args and args[0] == "serve":
        return _serve(args)
    return _client(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
