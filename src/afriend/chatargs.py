"""Argument vocabulary for local conversations. Keep help independent of SQLite."""

import argparse

from .chat.common import EFFECTS, NOTICE_HOSTS

_DESCRIPTION = """Exchange messages with open sessions on this machine. Delivery starts manual.
Peers can also start a bounded listener to receive host notices.

Operations by workflow:
  Setup:         setup, mcp, join, listen, unlisten, notice, checkin, updates, leave, watch, prune
  People:        who, peers
  Messaging:     send, retract, inbox, ack, reply, thread, wait
  Shared work:   claim, claims, release
  Task handoffs: offer, accept, decline, progress, complete, fail, cancel, status
  Peer review:   review, submit, result"""

_EXAMPLES = """In a host that names its own conversation (Claude Code, Codex, Antigravity, Kimi)
  afriend chat who
  afriend chat send --to @codex "Which case is missing?"
  afriend chat peers @codex --wait 60
  afriend chat inbox
  afriend chat reply MESSAGE "Try a stale checkpoint."

The first operation joins this repository's room as the detected harness.
A peer is named by a selector: @codex (harness or name), @role:NAME,
@task:WORDS, or its p_ ID. A message for a selector nobody answers to yet
is parked and reaches the first single peer who does.

Elsewhere, join once and pass the session ID it returns
  afriend chat join --name tests
  afriend chat peers --session ID

Outside Git, join the same named room with --room NAME.
Append --json to any operation for structured results."""


def parse_chat(parser: argparse.ArgumentParser, argv: list[str]) -> argparse.Namespace:
    """Don't let argparse echo private drafts in bad values or extra positionals."""
    parser.exit_on_error = False
    try:
        args, extra = parser.parse_known_args(argv)
    except argparse.ArgumentError as exc:
        # Required-argument diagnostics and option names come from our grammar.
        # Other argparse diagnostics can contain the raw value.
        if exc.message.startswith(("the following arguments are required", "one of the arguments")):
            parser.error(exc.message)
        if exc.argument_name in ("TEXT", "FILE", "--stdin", "--file"):
            parser.error("choose exactly one input source. See afriend chat --help")
        option = exc.argument_name or "operation"
        parser.error(f"check chat {option}. See afriend chat --help")
    if extra:
        parser.error("unexpected chat arguments. See afriend chat --help")
    return args


def _input(parser: argparse.ArgumentParser, *, artifact: bool = False) -> None:
    source = parser.add_mutually_exclusive_group(required=True)
    if artifact:
        source.add_argument("file", nargs="?", metavar="FILE", help="UTF-8 artifact, up to 1 MiB")
    else:
        source.add_argument("body", nargs="?", metavar="TEXT", help="message, up to 16 KiB")
        source.add_argument("--file", metavar="PATH", help="read a UTF-8 message from a file")
    source.add_argument("--stdin", action="store_true", help="read UTF-8 from standard input")


def _deadline(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--deadline",
        metavar="SECONDS",
        type=int,
        help="time to respond, up to 30 days (default 24 hours)",
    )


def _watch_options(watch: argparse.ArgumentParser) -> None:
    watch.add_argument(
        "--run",
        action="append",
        metavar="ID_OR_PATH",
        help="mix in a local review run (repeatable)",
    )
    watch.add_argument("--out", help="run root for --run")
    watch.add_argument(
        "--details", action="store_true", help="include claim and verdict excerpts for --run"
    )
    source = watch.add_mutually_exclusive_group()
    source.add_argument("--room", help="named room (defaults to this repository)")
    source.add_argument(
        "--session", metavar="ID", help="show only messages sent or received by this session"
    )
    watch.add_argument("--thread", metavar="ID", help="only this thread")
    watch.add_argument("--peer", metavar="SELECTOR", help="messages to or from this peer")
    watch.add_argument(
        "--tail",
        type=int,
        default=20,
        metavar="N",
        help="start with 0-50 recent messages (default 20)",
    )
    watch.add_argument("--once", action="store_true", help="print a snapshot and exit")
    watch.add_argument(
        "--plain", action="store_true", help="append lines without a full-screen view"
    )
    watch.add_argument("--no-motion", action="store_true", help="keep color, disable animation")


def _setup_options(setup: argparse.ArgumentParser) -> None:
    actions = setup.add_mutually_exclusive_group()
    actions.add_argument("--install", action="store_true", help="install or refresh managed files")
    actions.add_argument(
        "--repair",
        action="store_true",
        help="refresh files and point a moved Codex registration at this CLI",
    )
    actions.add_argument(
        "--uninstall",
        action="store_true",
        help="remove generated receivers, keeping plugins, edited files and messages",
    )
    setup.add_argument("--host", action="append", choices=NOTICE_HOSTS)


def _peers_options(peers: argparse.ArgumentParser) -> None:
    peers.add_argument("match", nargs="?", metavar="SELECTOR", help="the peer to look or wait for")
    peers.add_argument(
        "--wait",
        type=int,
        metavar="SECONDS",
        help="return when a matching peer is here, or after 0 to 120 seconds",
    )


def _wait_options(wait: argparse.ArgumentParser) -> None:
    target = wait.add_mutually_exclusive_group()
    target.add_argument(
        "--thread", metavar="ID", help="collect replies to your latest message in this thread"
    )
    target.add_argument("--request", metavar="ID", help="wait for a terminal request state")
    wait.add_argument(
        "--from",
        dest="sender_filter",
        metavar="SELECTOR",
        help="only wait for inbox mail from this peer",
    )
    wait.add_argument(
        "--kind",
        choices=("message", "offer", "review"),
        help="only wait for inbox mail of this kind",
    )
    wait.add_argument(
        "--replies", type=int, metavar="N", help="distinct responders required with --thread"
    )
    wait.add_argument(
        "--timeout",
        type=int,
        metavar="SECONDS",
        help="0 to 120 seconds (default 30), 0 checks once",
    )


def _updates_options(updates: argparse.ArgumentParser) -> None:
    pace = updates.add_mutually_exclusive_group()
    pace.add_argument(
        "--every", type=int, metavar="MIN", help="remind this session every MIN minutes"
    )
    pace.add_argument(
        "--off", dest="every", action="store_const", const=0, help="stop the reminders"
    )


def _claim_options(claim: argparse.ArgumentParser) -> None:
    claim.add_argument("work", metavar="WORK", help="the work in a few words")
    claim.add_argument(
        "--path", action="append", metavar="PATH", help="file or folder it changes (repeatable)"
    )
    how = claim.add_mutually_exclusive_group()
    how.add_argument(
        "--take",
        action="store_true",
        default=None,
        help="take it over from its holder, who is told",
    )
    how.add_argument(
        "--anyway", action="store_true", default=None, help="it is different work, or worth redoing"
    )


def _message_options(cmd: argparse.ArgumentParser) -> None:
    cmd.add_argument(
        "--fyi",
        action="store_true",
        default=None,
        help="no answer needed: never interrupts or holds the recipient's turn",
    )
    cmd.add_argument(
        "--claim",
        action="append",
        metavar="WORK",
        help="take on this work too. Nothing is sent if a peer already has it (repeatable)",
    )
    cmd.add_argument(
        "--effect",
        choices=("auto", "none", *EFFECTS),
        help="watch animation (default auto from emoji or emphasis)",
    )


def configure_chat(parser: argparse.ArgumentParser) -> None:
    parser.description = _DESCRIPTION
    parser.formatter_class = argparse.RawDescriptionHelpFormatter
    parser.epilog = _EXAMPLES
    parser.allow_abbrev = False
    parser.exit_on_error = False
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    sub = parser.add_subparsers(
        dest="chat_command", title="operations", metavar="OPERATION", required=True
    )

    def operation(name: str, help_text: str, *, key: bool = False) -> argparse.ArgumentParser:
        cmd = sub.add_parser(
            name, help=help_text, description=help_text, allow_abbrev=False, exit_on_error=False
        )
        if name not in ("join", "prune", "watch", "mcp", "setup", "notice"):
            cmd.add_argument(
                "--session",
                metavar="ID",
                help="your session ID from join (not needed where the host names the conversation)",
            )
        if key:
            cmd.add_argument("--key", help="reuse this key to retry the same operation safely")
        cmd.add_argument(
            "--json", action="store_true", default=argparse.SUPPRESS, help="machine-readable output"
        )
        return cmd

    _setup_options(
        operation("setup", "inspect receiver tools or install them for new host sessions")
    )
    operation("mcp", "serve the local Codex chat tool on stdio")
    _join_options(operation("join", "join this repository or a named room"))
    _listen_options(
        operation("listen", "notify this receiver of new mail without acknowledging it")
    )
    operation("unlisten", "stop this session's listener and return to manual delivery")
    peers = operation("peers", "show other sessions, or wait for one to arrive")
    _peers_options(peers)
    operation("who", "show everyone in the room, including you")
    notice = operation("notice", "print one line about unread mail and new peers, or nothing")
    notice.add_argument(
        "--hook",
        choices=("claude", "codex", "agy", "kimi"),
        help="answer this host's hook: read its input on standard input, reply in its format",
    )
    operation("checkin", "refresh your presence")
    updates = operation("updates", "show or set reminders to post an update (off by default)")
    _updates_options(updates)
    operation("leave", "close this membership")

    watch = operation(
        "watch", "follow room broadcasts or a session's own conversations without joining"
    )
    _watch_options(watch)

    send = operation("send", "queue a message for one or more peers", key=True)
    audience = send.add_mutually_exclusive_group(required=True)
    audience.add_argument(
        "--to",
        action="append",
        metavar="SELECTOR",
        help="recipient (repeatable). One nobody answers to yet is parked",
    )
    audience.add_argument(
        "--broadcast",
        action="store_true",
        help="all current peers and room watchers, including replies",
    )
    _input(send)
    operation("retract", "withdraw a parked message that has reached nobody").add_argument(
        "message", metavar="MESSAGE"
    )
    inbox = operation("inbox", "read unacknowledged messages")
    inbox.add_argument("--cursor", help="continue from the previous page")
    operation("ack", "mark a message received").add_argument("message", metavar="MESSAGE")
    reply = operation("reply", "reply to the original audience", key=True)
    reply.add_argument("message", metavar="MESSAGE")
    _input(reply)
    for cmd in (send, reply):
        _message_options(cmd)
    thread = operation("thread", "read the conversation, including acknowledged messages")
    thread.add_argument("thread", metavar="THREAD")
    thread.add_argument("--cursor", help="continue from the previous page")
    wait = operation("wait", "wait for mail, replies or a request outcome")
    _wait_options(wait)

    claim = operation("claim", "take on work, or learn who already has it", key=True)
    _claim_options(claim)
    operation("claims", "show who has taken on what, and what was finished today")
    release = operation("release", "give up work you claimed, or report it finished")
    release.add_argument("target", metavar="CLAIM")
    release.add_argument("--done", action="store_true", default=None, help="it is finished")

    offer = operation("offer", "offer a task for explicit acceptance", key=True)
    offer.add_argument(
        "--to", action="append", required=True, metavar="SELECTOR", help="one recipient"
    )
    offer.add_argument(
        "--predecessor", metavar="ID", help="link a replacement to the earlier request"
    )
    _input(offer)
    _deadline(offer)
    for name, description in (
        ("accept", "take ownership of a request"),
        ("decline", "decline a pending request"),
        ("progress", "send a progress update"),
        ("complete", "finish a task with evidence"),
        ("fail", "report a failure"),
        ("cancel", "cancel, request a stop or confirm a stop"),
    ):
        action = operation(name, description, key=True)
        action.add_argument("request", metavar="REQUEST")
        if name in {"progress", "complete", "fail"}:
            _input(action)
    status = operation("status", "inspect a task or review request")
    status.add_argument("request", metavar="REQUEST")
    status.add_argument(
        "--include-artifact", action="store_true", help="include the frozen review input"
    )

    review = operation("review", "request private advisory critiques", key=True)
    _input(review, artifact=True)
    review.add_argument(
        "--peer",
        action="append",
        required=True,
        metavar="SELECTOR:LENS",
        help="reviewer and lens (repeatable)",
    )
    review.add_argument("--revision", help="revision label for the shared artifact")
    _deadline(review)
    submit = operation("submit", "submit findings for an accepted review", key=True)
    submit.add_argument("request", metavar="REQUEST")
    submit.add_argument("--digest", required=True, help="artifact digest from status")
    submit.add_argument(
        "--stdin", required=True, action="store_true", help="read findings JSON, up to 1 MiB"
    )
    operation("result", "read an advisory peer report").add_argument("group", metavar="GROUP")
    prune = operation("prune", "preview cleanup across all local rooms")
    prune.add_argument(
        "--older-than",
        metavar="DAYS",
        type=int,
        required=True,
        help="minimum age of expired conversations",
    )
    prune.add_argument("--confirm", action="store_true", help="delete eligible conversations")


def _listen_options(listen: argparse.ArgumentParser) -> None:
    listen.add_argument(
        "--via",
        choices=("stdout", "codex", "agy", "pi", "opencode"),
        default="stdout",
        help="plain notices, native Codex/Antigravity queue, or Pi/OpenCode extension",
    )
    listen.add_argument(
        "--background",
        action="store_true",
        help="run the bounded Codex or Antigravity listener after this command returns",
    )
    listen.add_argument(
        "--from", dest="sender_filter", metavar="SELECTOR", help="restrict notices to one peer"
    )
    listen.add_argument(
        "--timeout", type=int, default=120, help="listen for 1-3600 seconds (default 120)"
    )
    listen.add_argument("--limit", type=int, default=1, help="stop after 1-100 notices (default 1)")
    listen.add_argument(
        "--interval-ms", type=int, default=500, help="poll every 100-5000 ms (default 500)"
    )


def _join_options(join: argparse.ArgumentParser) -> None:
    join.add_argument(
        "--key",
        help="retry a lost join with this key (random, private, 16 characters or more)",
    )
    join.add_argument("--name", help="routing name (default: this conversation's own word)")
    join.add_argument(
        "--emoji", help="shown before your name (default: one that fits it; no faces or flags)"
    )
    join.add_argument("--role", help="public role, e.g. testability or author")
    join.add_argument("--task", help="what this conversation is working on, e.g. its title")
    join.add_argument("--expect", metavar="SELECTOR", help="wait for this peer after joining")
    join.add_argument(
        "--timeout", type=int, metavar="SECONDS", help="with --expect, 0 to 120 (default 60)"
    )
    join.add_argument("--model", help="optional public model label")
    join.add_argument("--room", help="named room (required outside Git)")
    join.add_argument("--harness", help="host name, when afriend cannot detect it")
    join.add_argument(
        "--delivery", choices=("manual", "live"), help="default manual. Live requires chat listen"
    )
