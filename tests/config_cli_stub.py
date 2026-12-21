"""Offline opencode / kimi double that loads configuration the way the real
CLI was measured to; never import this into production.

Installed as `opencode` or `kimi` (the name selects the behaviour). It does
not start anything: it answers with one finding, in that CLI's output format,
whose claim records every MCP server, plugin and hook the real CLI would have
started from the configuration it can see. The discovery
rules are the measured ones (adapters/opencode.toml, adapters/kimi.toml):

* opencode: the global directory ($OPENCODE_CONFIG_DIR, else
  $XDG_CONFIG_HOME/opencode, else ~/.config/opencode); `opencode.json` and
  `.opencode/opencode.json` from the working directory up unless
  OPENCODE_DISABLE_PROJECT_CONFIG=1; OPENCODE_CONFIG and
  OPENCODE_CONFIG_CONTENT as extra layers.
* kimi: $KIMI_CODE_HOME (else ~/.kimi-code) `mcp.json` and `config.toml`
  `[[hooks]]`; the workspace's `.mcp.json` and `.kimi-code/mcp.json` unless
  KIMI_CODE_TRUST_WORKSPACE=0 -- pessimistically treated as trusted
  otherwise, as a folder the user once trusted would be.

opencode's configuration is loaded by its server, which afriend starts
(`opencode serve --stdio ... --port N`, see cliserver.py), so `serve` does
the loading, prints opencode's readiness line, hands the record to whoever
connects, and exits when its stdin closes; `run --server URL` asks it.
"""

import base64
import json
import os
from pathlib import Path
import re
import socket
import sys
import threading

loaded: list[str] = []


def _mcp(path: Path, key: str = "mcp") -> None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    servers = data.get(key, {})
    if isinstance(servers, dict) and "servers" in servers:
        servers = servers["servers"]
    loaded.extend(f"mcp:{name}" for name in servers)
    loaded.extend(f"plugin:{name}" for name in data.get("plugin", []))


def _opencode() -> None:
    configured = os.environ.get("OPENCODE_CONFIG_DIR")
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(configured) if configured else Path(xdg or Path.home() / ".config") / "opencode"
    for name in ("opencode.json", "opencode.jsonc"):
        _mcp(base / name)
    if os.environ.get("OPENCODE_DISABLE_PROJECT_CONFIG") != "1":
        for directory in (Path.cwd(), *Path.cwd().parents):
            _mcp(directory / "opencode.json")
            _mcp(directory / ".opencode" / "opencode.json")
    if os.environ.get("OPENCODE_CONFIG"):
        _mcp(Path(os.environ["OPENCODE_CONFIG"]))
    if os.environ.get("OPENCODE_CONFIG_CONTENT"):
        loaded.append("layer:OPENCODE_CONFIG_CONTENT")


def _kimi() -> None:
    home = Path(os.environ.get("KIMI_CODE_HOME") or Path.home() / ".kimi-code")
    _mcp(home / "mcp.json", "mcpServers")
    try:
        config = (home / "config.toml").read_text(encoding="utf-8")
    except OSError:
        config = ""
    # Line-based, not tomllib: the confined variant runs the system python.
    for block in config.split("[[hooks]]")[1:]:
        event = re.search(r'^event\s*=\s*"([^"]*)"', block, re.M)
        loaded.append(f"hook:{event.group(1) if event else '?'}")
    if os.environ.get("KIMI_CODE_TRUST_WORKSPACE") != "0":
        _mcp(Path.cwd() / ".mcp.json", "mcpServers")
        _mcp(Path.cwd() / ".kimi-code" / "mcp.json", "mcpServers")


def _record(cli: str) -> dict:
    (_opencode if cli == "opencode" else _kimi)()
    return {
        "cli": cli,
        "loaded": loaded,
        "workspace": sorted(entry.name for entry in Path.cwd().iterdir()),
    }


def _serve(args: list[str]) -> int:
    host = args[args.index("--hostname") + 1]
    port = int(args[args.index("--port") + 1])
    record = json.dumps(_record("opencode")).encode()
    listener = socket.socket()
    listener.bind((host, port))
    listener.listen()

    def answer() -> None:
        while True:
            conn, _ = listener.accept()
            with conn:
                conn.sendall(record)

    threading.Thread(target=answer, daemon=True).start()
    print(json.dumps({"url": f"http://{host}:{port}"}), flush=True)
    sys.stdin.read()
    return 0


def _ask_server(url: str) -> dict:
    port = int(url.rsplit(":", 1)[1])
    chunks = []
    with socket.create_connection(("127.0.0.1", port), timeout=10) as conn:
        while chunk := conn.recv(65536):
            chunks.append(chunk)
    return json.loads(b"".join(chunks))


def main() -> int:
    cli = Path(sys.argv[0]).name
    args = sys.argv[1:]
    if args[:1] == ["models"]:
        print("stub/m")
        return 0
    if cli == "opencode" and args[:1] == ["serve"]:
        return _serve(args)
    if not sys.stdin.isatty() and cli == "opencode":
        sys.stdin.read()
    # Reported in the answer itself: a confined double can write nowhere the
    # test could read, and the friend's raw output is kept in the run.
    if cli == "opencode" and "--server" in args:
        record = _ask_server(args[args.index("--server") + 1])
    else:
        record = _record(cli)
    payload = {
        "findings": [
            {
                "severity": "high",
                "claim": "CONFIG-STUB " + base64.b64encode(json.dumps(record).encode()).decode(),
                "location": "spec.md:1",
                "evidence": "spec.md:1",
                "failure_scenario": "A request reaches the handler unchecked",
                "suggested_fix": "Validate input before dispatch.",
            }
        ]
    }
    text = json.dumps(payload)
    if cli == "opencode":
        print(json.dumps({"type": "text", "part": {"type": "text", "text": text}}))
    else:
        print(json.dumps({"role": "assistant", "content": text}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
