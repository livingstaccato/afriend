"""Compact, terminal-safe views of local chat responses. JSON retains the full data."""

from datetime import UTC, datetime
import os
import shutil
import sys
import textwrap
import time
from typing import Any, TextIO

Fields = dict[str, Any]
_ASCII = str.maketrans({"│": "|", "·": "-", "→": "->", "…": "..."})


def _safe(value: object) -> str:
    """Expose controls, including bidi overrides and non-ASCII line separators."""
    return "".join(c if c.isprintable() else ascii(c)[1:-1] for c in str(value))


def _time(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" + ("" if n == 1 else "s")


def _badge(emoji: object) -> str:
    """A peer's emoji and a space, where this terminal can show one."""
    try:
        str(emoji or "").encode(sys.stdout.encoding or "utf-8")
    except UnicodeEncodeError:
        return ""
    return f"{_safe(emoji)} " if emoji else ""


def _voice(peer: Fields) -> str:
    name = _safe(peer["name"])
    if peer.get("nickname"):
        name = f"{_safe(peer['nickname'])} · {name}"
    return _badge(peer.get("emoji")) + name


def _name(peer: Fields) -> str:
    """Always compound: `🎶 lark · codex · <task>`, then what the peer declared."""
    parts = [_voice(peer)]
    if peer.get("harness_mismatch") or peer.get("harness") not in (None, "unknown", peer["name"]):
        harness = _safe(peer["harness"])
        if peer.get("harness_mismatch"):
            harness += f" (declared, detected {_safe(peer['detected_harness'])})"
        parts.append(harness)
    if peer.get("task"):
        parts.append(_safe(peer["task"]))
    if peer.get("role"):
        parts.append(_safe(peer["role"]))
    if peer.get("model"):
        parts.append(_safe(peer["model"]))
    return " · ".join(parts)


def _speakers(item: Fields) -> tuple[str, str, str]:
    sender = item.get("sender_info", {"name": item["sender_name"]})
    audience = item.get("recipient_info") or [{"name": n} for n in item["recipient_names"]]
    return _voice(sender), _name(sender), ", ".join(_voice(peer) for peer in audience) or "room"


def _age(seconds: int) -> str:
    for divisor, unit in ((86400, "d"), (3600, "h"), (60, "m"), (1, "s")):
        if seconds >= divisor:
            return f"{seconds // divisor}{unit} ago"
    return "now"


class _Screen:
    """Apply colour to trusted labels only, after quoting user content."""

    def __init__(self, stream: TextIO) -> None:
        self.stream = stream
        self.color = (
            stream.isatty() and "NO_COLOR" not in os.environ and os.getenv("TERM") != "dumb"
        )
        self.width = min(100, max(32, shutil.get_terminal_size().columns))

    def paint(self, code: str, text: str) -> str:
        return f"\033[{code}m{text}\033[0m" if self.color else text

    def line(self, text: str = "") -> None:
        try:
            print(text, file=self.stream)
        except UnicodeEncodeError:
            fallback = text.translate(_ASCII).encode("ascii", "backslashreplace")
            print(fallback.decode("ascii"), file=self.stream)

    def title(self, heading: str, detail: str = "") -> None:
        self.line(
            self.paint("1;36", "afriend chat")
            + "  /  "
            + self.paint("1", _safe(heading))
            + ("  ·  " + _safe(detail) if detail else "")
        )

    def field(self, label: str, value: object) -> None:
        if value is not None:
            label_text = self.paint("2", f"{label:<11}")
            text = _safe(value)
            if len(text) + 14 > self.width:
                self.line("  " + label_text)
                self.note(text)
            else:
                self.line("  " + label_text + " " + text)

    def note(self, text: str) -> None:
        for line in textwrap.wrap(
            _safe(text), width=self.width - 2, break_long_words=False, break_on_hyphens=False
        ):
            self.line("  " + line)

    def quote(self, text: str, *, full_text: str = "Use --json for the full text.") -> None:
        # Keep each physical line recognisably peer-authored. Don't let a large
        # artifact drown the surrounding identifiers or the next peer's reply.
        prefix = self.paint("36", "  │ ")
        remaining = 30
        for line in text[:4096].split("\n"):
            for part in textwrap.wrap(
                _safe(line), width=self.width - 4, drop_whitespace=False, break_on_hyphens=False
            ) or [""]:
                if not remaining:
                    self.note(f"… preview limited. {full_text}")
                    return
                self.line(prefix + part)
                remaining -= 1
        if len(text) > 4096:
            self.note(f"… preview limited. {full_text}")


def display_error(code: str, message: str) -> None:
    screen = _Screen(sys.stderr)
    screen.line(screen.paint("1;31", "afriend chat") + "  /  " + _safe(code))
    screen.note(message)


def display(op: str, data: Fields, *, confirmed: bool = False) -> None:
    screen = _Screen(sys.stdout)
    if op == "setup":
        action = (
            "uninstall"
            if data["uninstall"]
            else "repair"
            if data["repair"]
            else "installation"
            if data["install"]
            else "preview"
        )
        screen.title("Chat receivers", action)
        for row in data["receivers"]:
            screen.field(row["host"], row["status"] + "  ·  " + row["target"])
        screen.note("Plugin and external skills are managed separately.")
        states = {row["status"] for row in data["receivers"]}
        if states & {"unavailable", "conflict"}:
            screen.note("Check the listed paths or MCP registration. Conflicts are left alone.")
        for row in data["receivers"]:
            if row["status"] == "left behind":
                screen.note(
                    "Codex is not on PATH, so its registration is still there. Run "
                    "codex mcp remove afriend-chat, or delete [mcp_servers.afriend-chat] from "
                    + row["config"]
                )
        if "update plugin" in states:
            screen.note("Run afriend skills update to refresh older plugins.")
        if "moved" in states:
            screen.note("Use afriend chat setup --repair to point Codex at this executable.")
        if data["uninstall"]:
            screen.note("Reload affected hosts. Messages and plugin installations are unchanged.")
        elif states & {"installed", "updated"}:
            screen.note("Reload changed hosts. Listening starts only on request.")
        elif states & {"missing", "outdated"}:
            screen.note("Use afriend chat setup --install to apply changes.")
        elif states <= {"ready", "external", "plugin"}:
            screen.note("Receivers are up to date. Listening starts only on request.")
    elif op in ("join", "checkin", "leave", "peers", "unlisten"):
        _presence(screen, op, data)
    elif op == "who":
        _roster(screen, data)
    elif op == "retract":
        screen.title("Parked message withdrawn")
        screen.field("Message", data["message"])
        for selector in data["retracted"]:
            screen.field("Was for", selector)
    elif op in ("send", "reply"):
        title = "Message queued" if op == "send" else "Reply queued"
        if data.get("delivery") == "parked":
            title = "Message parked · no recipient yet"
        elif not data["recipients"]:
            title = "Room post · no inbox recipients"
        screen.title(title)
        if data.get("visibility") == "room":
            screen.note("Room watchers can see this message and its replies.")
        for name, recipient in zip(data["recipient_names"], data["recipients"], strict=True):
            screen.field("To", f"{name}  ·  {recipient}")
        for hold in data.get("parked", ()):
            screen.field("Parked for", hold["selector"])
        if data.get("parked"):
            screen.note("It reaches the first single peer who answers to that selector.")
        for peer in data.get("recipient_status", ()):
            if peer["unread"] > 1:
                # More than the message just sent: earlier mail is waiting too.
                screen.note(f"{peer['display']}: {peer['mail_status']}")
        _ids(screen, data)
    elif op in ("claim", "claims", "release"):
        _claims(screen, op, data)
    elif op == "updates":
        every = data["every"]
        screen.title("Updates", f"every {every} min" if every else "off")
        screen.note(
            "This session is reminded between steps, while it is working."
            if every
            else "Use --every MIN to be reminded to post one while you work."
        )
    elif op == "ack":
        screen.title("Receipt acknowledged")
        screen.field("Message", data["message"])
    elif op in ("thread", "inbox", "wait") and "items" in data:
        _messages(screen, op, data)
    elif op == "review":
        screen.title("Advisory review queued", _count(len(data["requests"]), "private request"))
        screen.field("Group", data["group"])
        for request in data["requests"]:
            screen.field("Request", request)
        screen.field("Deadline", _time(data["deadline"]))
        screen.field("Digest", data["digest"])
    elif op == "result":
        _report(screen, data)
    elif op == "prune":
        screen.title("Cleanup" if confirmed else "Cleanup preview", "all local rooms")
        for action in ("eligible", "deleted"):
            totals = [
                _count(data[action], "thread"),
                _count(data[action + "_members"], "membership"),
                _count(data[action + "_rooms"], "room"),
            ]
            screen.field(action.title(), ", ".join(totals))
        if not confirmed and any(data.values()):
            screen.note("Run again with --confirm to delete eligible data.")
    else:
        _request(screen, data)
    screen.field("Retry key", data.get("key"))


def display_ambient(op: str, ambient: Fields) -> None:
    """Say what arrived, after whatever the operation itself printed."""
    screen = _Screen(sys.stdout)
    if ambient.get("auto_joined"):
        screen.note("Joined this room as " + _name(ambient["you"]))
    if ambient["unread"] and op != "inbox":
        who = ", ".join(_name(sender) for sender in ambient["unread_from"])
        waited = int(time.time()) - ambient["oldest"]
        oldest = f"  ·  oldest {_age(waited)}" if waited >= 60 else ""
        screen.note(f"{ambient['unread']} unread from {who}{oldest}")
    if ambient["joined"] and op not in ("peers", "who"):
        screen.note(", ".join(_name(peer) for peer in ambient["joined"]) + " joined")
    for hold in ambient.get("held", ()):
        screen.note(
            f"A message from {_safe(hold['sender_name'])} for {_safe(hold['selector'])} is held: "
            "more than one peer answers to it."
        )


def _claims(screen: _Screen, op: str, data: Fields) -> None:
    if op == "release":
        screen.title("Work finished" if data["state"] == "done" else "Work released")
        screen.field("Claim", data["claim"])
        return
    if op == "claim":
        screen.title("Yours", data["work"])
        screen.field("Claim", data["claim"])
        if data["others"]:
            screen.note("Others are working on this. Check that yours does not overlap:")
    else:
        screen.title("Work taken on", _count(len(data["claims"]), "claim"))
    for item in data["others"] if op == "claim" else data["claims"]:
        state = "finished" if item["state"] == "done" else f"active {item['seen']}"
        who = item["by"] + ("  (you)" if item["yours"] else "")
        screen.note(f"{who}: {item['work']}  ·  {state}")
        if item["paths"]:
            screen.note("  " + ", ".join(item["paths"]))
        if item["yours"]:
            screen.field("Claim", item["claim"])


def _roster(screen: _Screen, data: Fields) -> None:
    members = data["members"]
    screen.title(_count(len(members), "member"), data["scope"])
    now = int(time.time())
    for member in members:
        name = _name(member) + ("  (you)" if member["you"] else "")
        screen.line("  " + screen.paint("1", name))
        facts = [
            _safe(member["harness_source"]) + " harness",
            _safe(member.get("where", "no worktree")),
            "seen " + _age(now - member["seen"]),
            _safe(member["mail_status"]),
            _safe(member["effective_delivery"]) + " delivery",
        ]
        screen.note("  ·  ".join(facts))
        screen.note(member["id"])


def _presence(screen: _Screen, op: str, data: Fields) -> None:
    scope = data["scope"]
    if op == "peers":
        peers = data["peers"]
        screen.title(_count(len(peers), "peer"), scope)
        if "wait_state" in data:
            wanted = _safe(data.get("match", "a new peer"))
            arrived = data["wait_state"] == "ready"
            screen.note(f"{wanted}: " + ("here" if arrived else "not here yet"))
        if not peers:
            screen.note("You're the only session here. Join this room from another terminal.")
            return
        now = int(time.time())
        width = max(4, max(len(_name(p)) for p in peers))
        compact = width + 60 <= screen.width
        if compact:
            screen.line(screen.paint("2", f"  {'Peer':<{width + 1}}  Status     Seen     ID"))
        for peer in peers:
            age = _age(now - peer["seen"])
            status = _safe(peer["availability"])
            name = _name(peer)
            if compact:
                role = screen.paint("1", name.ljust(width))
                mode = screen.paint("32" if status == "listening" else "2", status.ljust(9))
                screen.line(f"  {role}  {mode}  {age:<7}  " + _safe(peer["id"]))
            else:
                screen.note(f"{name}  ·  {status}  ·  seen {age}")
                screen.note(peer["id"])
            if peer["unread"]:
                screen.note("  " + peer["mail_status"])
        return
    action = {
        "join": "Joined",
        "checkin": "Checked in",
        "leave": "Left",
        "unlisten": "Listener stopped",
    }[op]
    screen.title(action, scope)
    screen.field("Name", _name(data))
    screen.field("Room", data["room"])
    screen.field("Session", data["session"] + "  ·  private to this conversation")
    screen.field("Peers see", data["id"])
    if op != "leave":
        screen.field("Delivery", data["effective_delivery"])
        if data.get("delivery_reason"):
            screen.note(
                f"Delivery · {data['delivery_reason']}. Check your inbox before listening again."
            )
        if "expected" in data:
            expected = data["expected"]
            arrived = ", ".join(_name(peer) for peer in expected["matched"])
            screen.field(_safe(expected["match"]), arrived or "not here yet")
        screen.line()
        screen.note(f"afriend chat peers --session {data['session']}")


def _ids(screen: _Screen, event: Fields) -> None:
    if event["message"] == event["thread"]:
        screen.field("Msg/thread", event["message"])
    else:
        screen.field("Message", event["message"])
        screen.field("Thread", event["thread"])
    screen.field("Request", event.get("request"))


def _messages(screen: _Screen, op: str, data: Fields) -> None:
    items = data["items"]
    heading = {"inbox": "Inbox", "thread": "Thread", "wait": "Ready"}[op]
    if data.get("state") == "timeout":
        heading = "Wait timed out"
    screen.title(heading, _count(len(items), "message"))
    if op == "inbox" and not items:
        screen.note("No unacknowledged messages.")
    if op == "wait" and not items:
        screen.note("No messages arrived during this wait.")
    for item in items:
        screen.line()
        audience = ", ".join(item["recipient_names"])
        sender = _badge(item.get("sender_emoji")) + _safe(item["sender_name"])
        screen.line("  " + screen.paint("1", sender) + " → " + _safe(audience))
        screen.note(f"{item['kind']}  ·  {_time(item['created'])}")
        if item.get("visibility") == "room":
            screen.note("Room watchers can see this message and its replies.")
        screen.quote(item["body"])
        _ids(screen, item)
    if data.get("pending"):
        screen.field("Pending", ", ".join(data["pending"]))
    if data.get("next_cursor"):
        screen.field("Next page", "--cursor " + data["next_cursor"])
    if op == "inbox" and items:
        screen.line()
        screen.note("Mark received with afriend chat ack --session ID MESSAGE")


def _request(screen: _Screen, data: Fields) -> None:
    title = "Review request" if data["kind"] == "review" else "Task"
    screen.title(title, data["state"])
    if data.get("wait_state") == "timeout":
        screen.note("Wait timed out. The request remains open.")
    if data.get("warning"):
        screen.note(data["warning"])
    screen.field("Request", data["request"])
    screen.field("From", data["sender"])
    screen.field("To", data["recipient"])
    screen.field("Thread", data["thread"])
    screen.field("Replaces", data.get("predecessor"))
    screen.field("Deadline", _time(data["deadline"]))
    screen.field("Version", data["version"])
    screen.field("Lens", data.get("lens"))
    screen.field("Revision", data.get("revision"))
    screen.field("Digest", data.get("digest"))
    for key, label in (
        ("detail", "Update"),
        ("late", "Late response"),
        ("instructions", "Instructions"),
        ("lens_text", "Lens guidance"),
        ("artifact", "Frozen input"),
    ):
        if data.get(key) is not None:
            screen.note(label)
            screen.quote(data[key])


def _report(screen: _Screen, data: Fields) -> None:
    screen.title(
        "Advisory peer review",
        f"{data['state']}  ·  {data['answered']}/{data['requested']} answered",
    )
    screen.field(
        "Progress", "Finished" if data["finished"] else f"{data['outstanding']} outstanding"
    )
    if not data["answered"]:
        screen.note("No answers received. The artifact has no review coverage yet.")
    screen.field("Group", data["group"])
    screen.field("Digest", data["digest"])
    for review in data["reviews"]:
        screen.line()
        screen.note(f"{_name(review)}  ·  {review['lens']}  ·  {review['state']}")
        screen.field("Reviewer", review["reviewer"])
        screen.field("Request", review["request"])
        screen.field("Revision", review.get("revision"))
        if review.get("detail"):
            screen.quote(review["detail"])
        if review.get("late_answer"):
            screen.note("Late response excluded from coverage.")
        answer = review.get("answer")
        if not answer:
            continue
        if answer.get("no_findings"):
            screen.note("Peer reported no findings.")
            continue
        findings = answer["findings"]
        for finding in findings[:10]:
            screen.note(f"[{finding['severity']}]")
            screen.quote(finding["claim"])
            for key, label in (
                ("location", "Location"),
                ("evidence", "Evidence"),
                ("failure_scenario", "Risk"),
                ("suggested_fix", "Fix"),
            ):
                if finding.get(key):
                    screen.quote(f"{label}  {finding[key]}")
        if len(findings) > 10:
            screen.note("Showing the first 10 findings. Use --json for all findings.")
