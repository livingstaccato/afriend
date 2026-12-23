"""Play captured afriend chat watch JSON through the checkout's terminal viewer."""

from contextlib import suppress
import json
from pathlib import Path
import sys
import time

root = Path(__file__).resolve().parent
sys.path.insert(0, str(root.parents[1] / "src"))

from afriend.chat.watch import Batch  # noqa: E402
from afriend.chatterm import interactive  # noqa: E402


class Replay:
    session = None

    def __init__(self) -> None:
        capture = sys.argv[1] if len(sys.argv) > 1 else "sample.json"
        if capture not in ("sample.json", "latest.json"):
            raise SystemExit("Expected sample.json or latest.json")
        self.events = json.loads((root / capture).read_text())
        self.peers = []
        self.ready = time.monotonic()

    def poll(self) -> Batch:
        items = []
        if self.events and time.monotonic() >= self.ready:
            event = self.events.pop(0)
            if "peers" in event:
                self.peers = event["peers"]
            elif "message" in event:
                items.append(event)
                self.ready = time.monotonic() + 2.65
        return Batch("named:orchard · replay", self.peers, items)


if __name__ == "__main__":
    if not (sys.stdout.isatty() and sys.stdin.isatty()):
        raise SystemExit("Open a terminal to see the animated replay.")
    with suppress(KeyboardInterrupt):
        interactive(Replay(), motion=True)
