# Local agent chatter implementation plan

> Historical design notes. Version 0.16.0 also includes opt-in idle delivery,
> a Codex MCP server and a shared view of chat and review events. See the
> [current guide](../../README.md#local-chat) for commands and limits.
> Remote rooms remain a design proposal.

> **For agentic workers** — Use superpowers:executing-plans inline, task by task. Tim owns the delegation decision. Do this work directly.

**Goal** — Let separately opened sessions discover one another, exchange messages, coordinate tasks, and request a peer-only adversarial report without launching a provider.

**Architecture** — The CLI and the chat skill call a local service backed by one SQLite file per OS user. Use opaque session handles, room-scoped addressing, and typed requests. A future host integration can call the same service without parsing terminal text or accessing tables.

**Tech stack** — Python 3.11+, standard library only, SQLite, argparse, pytest, packaged Markdown and YAML.

## Global constraints

- Follow the [approved design](../specs/2026-12-22-agent-chatter-design.md). This is the first independently shippable part. The last section maps the remaining work to separate milestones.
- Keep existing `afriend run`, gate qualification, confinement, resume, export, and ledger semantics unchanged. No model calls, daemon, automatic enrollment, automatic execution of offers, or network connections in this milestone.
- Default to `manual`. Preserve room and delivery fields in the API. Report `turn` and `live` as unavailable until a receiver integration can actually deliver them.
- Use the existing Git wrapper, secure filesystem primitives, and claim checks. Preserve Linux, macOS, and Windows support. Document inherited Windows ACLs and SQLite's name-based file access.
- Keep source under 650 logical lines per file and new functions under 150. Run strict mypy on `src`. Edit canonical assets and regenerate the projection. No version bump or release.
- Proposed conservative local defaults for testing are 16 KiB per text body, 1 MiB per artifact or submission, 50 items per page, 32 active requests per sender, 24-hour request deadlines, and 30-day idle membership and history retention. Measure UTF-8 bytes before storage. Expose bounded overrides for deadlines and retention. Keep tests independent of real time.

---

## File and interface map

Create `src/afriend/chat/__init__.py` with a package docstring only. Inside that package use `store.py` for transactions and file checks, `schema.py` for migrations, `service.py` for validated operations, `rooms.py` for membership, `messages.py` for delivery, `tasks.py` for request transitions, `reviews.py` for frozen inputs and answers, and `retention.py` for cleanup. Keep `src/afriend/chatargs.py` and `src/afriend/commands/chat.py` responsible for parsing and presentation.

Expose one public operation boundary in `service.py`. The signatures below are shared across tasks. The CLI supplies the caller's working directory and time. A host bridge can substitute its own authenticated local binding. Validate fields per operation before dispatch and reject unknown keys. Never accept a sender inside the payload.

```python
from pathlib import Path
from typing import Protocol

Fields = dict[str, object]


class ChatService(Protocol):
    def call(
        self, operation: str, *, session: str | None, fields: Fields, cwd: Path, now: int
    ) -> Fields: ...
```

`LocalChat(state_home: Path)` implements this protocol. Internally each operation receives a connection, validated session or `None`, validated fields, cwd and integer UTC seconds. Return data only. Map safe failures to `ChatError(AfError)` carrying `code: str` and `retryable: bool`. Use `afriend.chat/1` as the JSON response schema with `ok` and either `data` or `error`. Use exit 0 for successful reads including partial status, 2 for invalid usage, 1 for unavailable operations or conflicts. Never interpret a status read as a passing gate.

## Task 1 — Prove two independent processes can join a room

Create `src/afriend/chat/__init__.py` and the package files `store.py`, `schema.py`, `service.py` and `rooms.py`, the two CLI modules above, `tests/chat_support.py` and `tests/test_chat_rooms.py`. Edit `src/afriend/cliargs.py` in `build_parser`, `src/afriend/commandhelp.py` in `COMMAND_HELP` and `src/afriend/cli.py` in `main`.

- [ ] Put this helper in `tests/chat_support.py`. Use it from all CLI tests. Each invocation gets a new process and an isolated state location. Import the helper with `from chat_support import chat`.

```python
import json
import os
import subprocess
import sys
from pathlib import Path


def chat(root, *args, cwd=None, error=None):
    env = dict(
        os.environ,
        XDG_STATE_HOME=str(root / "state"),
        XDG_CONFIG_HOME=str(root / "config"),
        PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"),
    )
    result = subprocess.run(
        [sys.executable, "-m", "afriend", "chat", *args, "--json"],
        cwd=cwd or root,
        env=env,
        text=True,
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == (0 if error is None else 1), result
    body = json.loads(result.stdout)
    assert body["schema"] == "afriend.chat/1"
    assert body["ok"] is (error is None)
    if error is not None:
        assert body["error"]["code"] == error
        return body["error"]
    return body["data"]
```

- [ ] Add the first CLI contract and run `.venv/bin/pytest -q tests/test_chat_rooms.py`. Expect an unrecognized chat command.

```python
from chat_support import chat


def test_two_sessions(tmp_path):
    a, b, c = [
        chat(tmp_path, "join", "--room", room, "--name", name)
        for room, name in [("repo", "a"), ("repo", "b"), ("other", "c")]
    ]
    assert len({x["session"] for x in (a, b, c)}) == 3
    assert a["effective_delivery"] == "manual"
    result = chat(tmp_path, "peers", "--session", a["session"])
    assert [p["name"] for p in result["peers"]] == ["b"]
```

- [ ] Register `configure_chat(_command(sub, "chat"))` and route to `cmd_chat(args: argparse.Namespace) -> int`. Lazy-load SQLite only inside chat operations. Reuse the top-level parser's rule that `--json` follows the command. Add `join --name NAME [--room ROOM] [--delivery MODE] [--harness NAME]`, `peers`, `checkin` and `leave`. Require `--session` on all except join. Limit names to `[A-Za-z0-9][A-Za-z0-9_.-]{0,63}`. Use distinct prefixes for room and session IDs.

```python
from uuid import uuid4


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex}"
```

- [ ] Resolve only an absolute `XDG_STATE_HOME` or use `Path.home() / ".local" / "state"`. Call `secure_init_root` on the chat directory. Reject an existing POSIX directory owned by another user or accessible by group or others. Pre-create the database with `secure_create_bytes`, revalidate a concurrent creator's file, and reject links, junctions and unsafe existing database or side files. Use the default rollback journal, private directory, parameterized SQL, foreign keys on every connection and a bounded busy timeout. Close connections on every path. Catch missing SQLite, unsupported schema, operational and busy errors separately. Never print SQL values.
- [ ] Apply individual schema statements inside `BEGIN IMMEDIATE`, with `PRAGMA user_version` checked after acquiring the lock. Commit the new version last. Roll back on failure. Start with the following tables and index. Further tasks advance the schema one version at a time.

```sql
CREATE TABLE rooms(id TEXT PRIMARY KEY, scope TEXT NOT NULL UNIQUE);
CREATE TABLE members(
  id TEXT PRIMARY KEY, room TEXT NOT NULL REFERENCES rooms(id),
  name TEXT NOT NULL, harness TEXT NOT NULL, delivery TEXT NOT NULL,
  joined INTEGER NOT NULL, seen INTEGER NOT NULL, closed INTEGER
);
CREATE INDEX member_lookup ON members(room, name, closed);
```

- [ ] For implicit rooms use `gitproc.run_git(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")`, verify success and an existing absolute path, then canonicalize with `resolve` and `os.path.normcase`. Prefix scope keys with `git:` or `named:`. Expose only opaque room IDs to peers. No Git context requires an explicit room. A session binds to one room and survives cwd changes. Update last seen on successful use. Exclude closed, expired and self rows. Keep duplicate display names and reject ambiguous sends. Report requested and effective delivery, last seen, availability, harness and capabilities. Manual membership never implies a live listener.
- [ ] Extend the test with a real linked worktree and separate clone, same-name sessions, check-in after leave, unsupported delivery, concurrent first open, interrupted migration, unsafe file permissions and a missing SQLite module. Use project platform markers. Re-run the room tests and `tests/test_home.py`. Expect both suites green and ordinary CLI help available without SQLite.
- [ ] Commit this slice with `git commit -S -m "feat: add local chat rooms and opt-in session presence"` after staging just these files.

## Task 2 — Deliver messages once per recipient with replay

Create `src/afriend/chat/messages.py` and `tests/test_chat_messages.py`. Extend `schema.py`, `service.py` and `chatargs.py`. Consume `LocalChat.call`. Produce `send`, `inbox`, `ack`, `reply` and `thread` operations. Send and reply return `message` and `thread` IDs. Inbox returns `items` and `next_cursor`.

- [ ] Add the example below. Run `.venv/bin/pytest -q tests/test_chat_messages.py` and expect the missing send operation.

```python
from chat_support import chat


def test_replay_and_ack(tmp_path):
    a, b = [chat(tmp_path, "join", "--room", "x", "--name", n)["session"] for n in ("a", "b")]
    send = ("send", "--session", a, "--to", "b", "--key", "retry", "question")
    first = chat(tmp_path, *send)
    assert chat(tmp_path, *send)["message"] == first["message"]
    chat(tmp_path, *send[:-1], "changed", error="key_conflict")
    inbox = ("inbox", "--session", b)
    for _ in range(2):
        assert [x["message"] for x in chat(tmp_path, *inbox)["items"]] == [first["message"]]
    chat(tmp_path, "ack", "--session", b, first["message"])
    assert chat(tmp_path, *inbox)["items"] == []
```

- [ ] Add version 2 storage. Use one transaction for key lookup, member checks, audience resolution, event creation and inbox writes. Keep an immutable list of original audience IDs including the sender in the envelope. Enforce audience membership on every reply and thread read.

```sql
CREATE TABLE events(
  seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL,
  room TEXT NOT NULL REFERENCES rooms(id), sender TEXT NOT NULL REFERENCES members(id),
  retry_key TEXT NOT NULL, input_json TEXT NOT NULL, thread TEXT NOT NULL,
  parent TEXT, request_id TEXT, kind TEXT NOT NULL, envelope TEXT NOT NULL,
  created INTEGER NOT NULL, expires INTEGER NOT NULL, UNIQUE(sender, retry_key)
);
CREATE TABLE inbox(
  recipient TEXT REFERENCES members(id), event INTEGER REFERENCES events(seq) ON DELETE CASCADE,
  acked INTEGER, PRIMARY KEY(recipient,event)
);
```

- [ ] Build `afriend.chat.event/1` envelopes with the fields in the design. Compare canonical client input before resolving a retry's display name, excluding generated IDs and time. Accept optional `--key` on mutations, generate one when omitted and return it. For a new send require exactly one of `--to NAME_OR_ID` and `--broadcast`. Reject self targets, closed recipients and cross-room IDs. Snapshot current recipients. A reply targets the other active members of the original audience only. Do not silently drop a direct reply to a closed peer.
- [ ] Return the oldest unacknowledged items first. Encode the last event ID as an opaque cursor and resolve it against that reader's inbox. Acknowledge only the caller's row. Keep thread history after acknowledgement. Bound pages by count and total bytes, escape terminal controls in human output, and omit message bodies from errors. Reject oversized messages before inserting anything.

```sql
SELECT e.id,e.envelope FROM events e JOIN inbox i ON e.seq=i.event
WHERE i.recipient=? AND e.room=? AND i.acked IS NULL AND e.seq>? AND e.expires>?
ORDER BY e.seq LIMIT ?;
```

- [ ] Run the message suite with added cases for two simultaneous retries, guessing an unrelated thread ID, page boundaries, late join after broadcast, and a name reused after leave. Verify a retry goes to the original recipient and no new process receives another session's inbox. Commit the touched files as `feat: add durable threaded messages and acknowledgements`.

## Task 3 — Stop copying proposals between Codex, Claude Code and OMP

**First usable checkpoint.** Start three independent sessions. Ask Claude Code and OMP once to listen for questions for a bounded window. Ask Codex to send its current proposal to both and bring back their critiques. Codex shares only the selected content, waits for distinct replies, and summarizes each answer with attribution. Reverse all three roles. No human carries text, filenames, thread IDs or session IDs between terminals. No session reads another's history.

Create `tests/test_chat_roundtrip.py` and `src/afriend/chat/wait.py`. Extend `messages.py`, `service.py`, `chatargs.py` and `commands/chat.py`. Ship the chat skill in this task. The next tasks extend it. Consume Task 2 events and expose `wait --session ID [--thread ID] [--replies N] --timeout SECONDS`, which returns `state`, `items` and `pending`.

- [ ] Extend `chat` in `tests/chat_support.py` with keyword `stdin=None` and pass `input=stdin` to `subprocess.run`. Write this acceptance test. Run `.venv/bin/pytest -q tests/test_chat_roundtrip.py` and expect a missing stdin or wait option.

```python
import pytest
from chat_support import chat


@pytest.mark.parametrize(
    "lead,b,c",
    [
        ("codex", "claude", "omp"),
        ("claude", "omp", "codex"),
        ("omp", "codex", "claude"),
    ],
)
def test_three_way_exchange(tmp_path, lead, b, c):
    ids = {
        n: chat(tmp_path, "join", "--room", "x", "--name", n, "--harness", n)["session"]
        for n in (lead, b, c, "observer")
    }
    text = "Current draft\n\n```py\nprint('λ')\n```\n"
    q = chat(tmp_path, "send", "--session", ids[lead], "--to", b, "--to", c, "--stdin", stdin=text)
    for name in (b, c):
        (msg,) = chat(tmp_path, "wait", "--session", ids[name], "--timeout", "0")["items"]
        assert msg["body"] == text
        chat(
            tmp_path,
            "reply",
            "--session",
            ids[name],
            msg["message"],
            "--stdin",
            stdin=f"{name} feedback",
        )
    result = chat(
        tmp_path,
        "wait",
        "--session",
        ids[lead],
        "--thread",
        q["thread"],
        "--replies",
        "2",
        "--timeout",
        "0",
    )
    assert result["state"] == "ready"
    assert {m["body"] for m in result["items"]} == {f"{b} feedback", f"{c} feedback"}
    assert not chat(tmp_path, "inbox", "--session", ids["observer"])["items"]
```

- [ ] For send and reply allow one source among positional text, `--stdin` and `--file PATH`. Use bounded binary reads, strict UTF-8, no stripping, no shell interpolation and no implied transcript access. For explicit files use `secure_read_bytes` on a regular file anchored at its validated parent. Keep the 16 KiB chat limit. Larger drafts use Task 5. For repeated `--to`, validate the entire audience before sending, deduplicate resolved IDs and show the audience. A group reply is visible to the original group. Use individual requests for blind critiques.
- [ ] Read a thread snapshot on each iteration. Count distinct requested responders only, excluding self, acknowledgements and unrelated events. Untargeted waits select the oldest unread item. Return partial replies and pending IDs on timeout. No automatic acknowledgement. Make `--timeout 0` a single read. Cap waits at 120 seconds and use a monotonic deadline. The host can issue another wait within the user's listening window.

```python
import time
from collections.abc import Callable
from typing import TypeAlias

Fields: TypeAlias = dict[str, object]


def wait_for(read: Callable[[], Fields], seconds: int) -> Fields:
    end = time.monotonic() + seconds
    while True:
        page = read()
        if page["state"] == "ready":
            return page
        remaining = end - time.monotonic()
        if remaining <= 0:
            return {**page, "state": "timeout"}
        time.sleep(min(0.25, remaining))
```

- [ ] Add `src/afriend/assets/entrypoints/chat/SKILL.md` and `agents/openai.yaml` under that directory. Use the following metadata and include example instructions for all three harnesses. Describe host-side selection of the last proposal, explicit pasted text, file or diff. Prefer a file when byte fidelity matters. Never claim access to hidden turns. Store the join result in the current conversation and resolve friendly names via peers. Pass IDs internally. For an explicit listening window, receive, answer once in-thread under existing authority, acknowledge, and stop on timeout, cancellation or reply budget. Report queued versus answered. If the receiver is idle with no listener, tell the user which peer has pending work. Avoid auto-reply loops and never forward an entire inbox.

```yaml
---
name: chat
description: 'Use for explicit afriend chat, inbox, or peer messaging requests and direct selection. Keep ordinary conversation and normal afriend reviews separate.'
---
```

```yaml
interface:
  display_name: "afriend chat"
  short_description: "Exchange messages with open agent sessions"
  default_prompt: "Use afriend chat to show joined peers and pending messages."
```

- [ ] Extend `SKILL_NAMES` in `src/afriend/pluginpayload.py`, update `src/afriend/assets/manifests/codex-plugin.json`, `src/afriend/assets/entrypoints/review/SKILL.md`, `tests/test_docs.py`, `tests/test_skill_layer.py` and `tests/test_docs_selectors.py` for the fifth entrypoint. Preserve all prior selectors. Update `AGENTS.md`, `README.md`, `docs/README.md` and `docs/architecture/skill-routing.puml`. Run `make plugin-sync-copy` and `make diagrams`. Inspect generated diffs. Test managed installs with `tests/test_skillsync.py` and `tests/test_pluginpayload.py`.
- [ ] Exercise simultaneous waits in subprocesses, a duplicate reply from one peer, and one offline peer. Run `.venv/bin/pytest -q tests/test_chat*.py tests/test_docs*.py tests/test_skill_layer.py tests/test_plugin*.py tests/test_skillsync.py` and `make plugin-sync`. Expect all green. Commit as `feat: exchange selected content and collect replies across open sessions`. The fake CLI exercise proves message transport only. Before claiming real harness support, verify a round trip on the installed hosts with user-authorized model calls and test write access to the shared state root from each sandbox.

## Task 4 — Hand off work explicitly

Create `src/afriend/chat/tasks.py` and `tests/test_chat_tasks.py`. Extend `schema.py`, `service.py`, `chatargs.py`, `wait.py` and the canonical chat skill. Consume the atomic delivery operation and produce `offer`, `accept`, `decline`, `progress`, `complete`, `fail`, `cancel`, `status` and `wait --request ID`. Return `request`, `state`, `version` and `deadline`.

- [ ] Run `.venv/bin/pytest -q tests/test_chat_tasks.py` after adding this test. Expect missing offer.

```python
from chat_support import chat


def test_owner_only(tmp_path):
    a, b, c = [chat(tmp_path, "join", "--room", "x", "--name", name)["session"] for name in "abc"]
    task = chat(tmp_path, "offer", "--session", a, "--to", "b", "Check resume")
    rid = task["request"]
    chat(tmp_path, "accept", "--session", c, rid, error="unavailable")
    assert chat(tmp_path, "accept", "--session", b, rid)["state"] == "active"
    assert chat(tmp_path, "cancel", "--session", a, rid)["state"] == "stop_requested"
    assert chat(tmp_path, "cancel", "--session", b, rid)["state"] == "cancelled"
```

- [ ] In migration 3 create `requests` with text primary key `id`, room, sender, recipient, kind, thread, state, optional predecessor ID, deadline and integer version. Reference rooms and members. Insert offer, request and inbox rows together. Resolve idempotency before applying transitions. Use one guarded update and check that exactly one row changed.

```sql
UPDATE requests SET state=?,version=version+1
WHERE id=? AND room=? AND recipient=? AND state=? AND version=? AND deadline>?;
```

- [ ] Authorize sender cancellation separately. Pending goes to active or declined by recipient, cancelled by sender. Active goes to complete with evidence or failed with reason by owner, or stop_requested by sender. The owner confirms cancellation or reports actual outcome. Expire unfinished requests on access. Record late evidence without reopening the request. Support linked reissue with a warning for an unconfirmed stop. Only participants see status. Require explicit acceptance and local authority for any offer to run afriend. No message-to-shell execution.
- [ ] Race cancellation against acceptance using two subprocesses. Advance `now` past the deadline and ensure a late completion cannot replace expired status. Verify timeout does not cancel. Run the chat suite and plugin sync after regenerating the projection. Commit as `feat: track task ownership and explicit handoffs`.

## Task 5 — Collect private advisory critiques

Create `src/afriend/chat/reviews.py` and `tests/test_chat_reviews.py`. Extend `schema.py`, `tasks.py`, `service.py`, `chatargs.py` and the chat skill. Consume request ownership, `prompt.available_lenses`, `prompt._load_lens`, `claimschema.validate_payload` and `claimschema.is_successful_payload`. Produce `review FILE|--stdin --peer NAME:LENS` (repeatable peer), `status REQUEST --include-artifact`, `submit REQUEST --digest DIGEST --stdin` and `result GROUP`.

- [ ] Run `.venv/bin/pytest -q tests/test_chat_reviews.py` with this contract. Expect missing review.

```python
from chat_support import chat


def test_freeze_and_submit(tmp_path):
    a, b = [chat(tmp_path, "join", "--room", "x", "--name", name)["session"] for name in "ab"]
    source = tmp_path / "draft.md"
    source.write_bytes(b"first")
    group = chat(tmp_path, "review", "--session", a, str(source), "--peer", "b:ops")
    source.write_bytes(b"second")
    (rid,) = group["requests"]
    chat(tmp_path, "accept", "--session", b, rid)
    view = chat(tmp_path, "status", "--session", b, rid, "--include-artifact")
    assert view["artifact"] == "first"
    submit = ("submit", "--session", b, rid, "--digest", view["digest"], "--stdin")
    chat(tmp_path, *submit, stdin='{"findings":[]}', error="invalid_payload")
    chat(tmp_path, *submit, stdin='{"no_findings":true,"findings":null}')
    report = chat(tmp_path, "result", "--session", a, group["group"])
    assert report["advisory"] and report["answered"] == report["requested"] == 1
```

- [ ] Migration 4 adds groups with sender, frozen bytes, digest and creation time, plus review rows keyed by request ID with group, reviewer, lens, lens text, optional revision and nullable final JSON. Enforce unique reviewer per group. Read the bounded UTF-8 input once. Store `"sha256:" + hashlib.sha256(raw).hexdigest()`. Verify all names against `available_lenses()` before loading. Insert one private request per recipient atomically. No peer can read sibling responses. Use the same selected content for every lens.
- [ ] Permit only the assigned active reviewer to submit. Reject a mismatched digest, wrong sender, invalid JSON, duplicate keys, non-finite numbers, oversized nesting and invalid fields. Check the existing success predicate as well as schema validation. Prevent bypass via ordinary task completion. Apply the response and terminal transition together. Preserve late submissions as history only.

```python
from afriend.claimschema import is_successful_payload, validate_payload


def accepts_answer(value: object) -> bool:
    return isinstance(value, dict) and not validate_payload(value) and is_successful_payload(value)
```

- [ ] Report answered and requested counts, provenance, digest, failure reasons and advisory findings. Distinguish pending, partial and complete. Never equate zero answers with a clean result. Test stale digest, duplicate completion, one missing reviewer, no configured providers, unknown lens, cross-peer access and late response. Regenerate the plugin. Run `.venv/bin/pytest -q tests/test_chat*.py tests/test_claimschema.py` and commit as `feat: collect private peer critiques against frozen artifacts`.

## Task 6 — Bound retention and verify local delivery

Create `src/afriend/chat/retention.py` and `tests/test_chat_retention.py`. Extend `service.py`, `chatargs.py`, the canonical chat skill and `docs/README.md`. Implement `prune --older-than DAYS [--confirm]` as a user-level operation returning counts only. No session handle required.

- [ ] Run `.venv/bin/pytest -q tests/test_chat_retention.py` with the following test. Expect missing prune.

```python
from chat_support import chat


def test_preview_preserves_inbox(tmp_path):
    a, b = [chat(tmp_path, "join", "--room", "x", "--name", n)["session"] for n in "ab"]
    chat(tmp_path, "send", "--session", a, "--to", "b", "keep")
    preview = chat(tmp_path, "prune", "--older-than", "30")
    assert preview["deleted"] == 0
    assert len(chat(tmp_path, "inbox", "--session", b)["items"]) == 1
```

- [ ] Calculate the cutoff in UTC and select whole eligible threads. Require all events to be beyond expiry and the retry window. Retain threads with open requests or referenced reviews. Preview and confirm use the same eligibility query. Recompute under the write lock. Delete dependent rows in foreign-key order and release unreferenced artifact bytes. Never delete normal runs.

```sql
SELECT thread FROM events GROUP BY thread
HAVING MAX(created) < ? AND MAX(expires) <= ?
AND NOT EXISTS (SELECT 1 FROM requests r WHERE r.thread=events.thread
                AND r.state IN ('pending','active','stop_requested'));
```

- [ ] Test an expired thread, an active request in the same room, repeated confirmation, interrupted cleanup and a preview followed by new activity. Re-run the six suites, `make plugin-sync-copy`, `make quality` and `git diff --check`. Verify the wheel supports `afriend chat --help` outside the checkout. Record platform skips separately. Commit as `feat: preview and prune expired conversations`. Do not trigger CI or publish as part of this plan.

## Next milestones and acceptance criteria

**Host delivery** comes immediately after the portable exchange if unattended pickup is the priority. Test [Codex](https://developers.openai.com/codex/hooks/) and [Claude Code](https://code.claude.com/docs/en/hooks) prompt hooks with metadata-only notices. Test an [OMP extension](https://github.com/can1357/oh-my-pi/blob/main/docs/extensions.md) against the installed version, including session switches. Add an optional stdio MCP facade using the same operation fixtures. Advertise live delivery only after a real idle-session test, with receiver opt-in, expiring leases, bounded replies, fallback reporting and no accidental instruction elevation. No terminal injection or background transcript polling.

**Mixed reviews** require a separate run-lifecycle plan covering immutable shared input, bounded collection, deduplication on resume, advisory report and export sections, and tests proving no effect on qualification, gates or loop convergence.

**Remote rooms** require the relay design described in the approved spec before network work. Reuse the three-way tests against an authenticated relay, then add revocation, offline replay, two-device contention and explicit artifact sharing. Demonstrate that local-only sessions never contact the relay.
