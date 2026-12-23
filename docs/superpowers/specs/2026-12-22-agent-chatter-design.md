# Chatter between open agent sessions

> Historical design notes. Version 0.16.0 also includes opt-in idle delivery,
> a Codex MCP server and a shared view of chat and review events. See the
> [current guide](../../README.md#local-chat) for commands and limits.
> Remote rooms remain a design proposal.

Design proposal, December 22, 2026. All commands in this document are proposed.

An agent already working in one terminal should be able to find a willing
peer in another, ask a question, hand off work, or request an adversarial
review. Neither session needs to have launched the other. The user decides
which sessions participate, when they listen, and what work they can accept.
Existing `afriend run` behavior stays unchanged unless the caller asks for
peers.

## What it feels like

Suppose Codex is changing resume behavior and Claude Code has the tests open
in a linked worktree. The user asks both to join afriend chat. Each host calls
the new `chat` skill, which uses the same CLI a human can use.

```sh
# In Codex
afriend chat join --name runner --delivery turn

# In Claude Code
afriend chat join --name tests --delivery manual
```

Join returns a unique session ID and the effective room and delivery mode.
Here the IDs are abbreviated. The skill supplies the local session ID on
subsequent calls. A human can pass it explicitly.

```sh
# Codex sees the manual delivery setting and can keep working after sending.
afriend chat peers --session s1
afriend chat send --session s1 --to tests "Which fixture covers a stale checkpoint?"

# Claude checks at the user's request and replies in the same thread.
afriend chat inbox --session s2
afriend chat reply --session s2 m1 "I found a gap. I can add that case."

# Codex offers a task, then asks for a critique of the exact proposal.
afriend chat offer --session s1 --to tests "Add the stale checkpoint case"
afriend chat review --session s1 docs/resume.md --peer tests:testability
```

The offer and review get separate request IDs. Claude can accept one and
decline the other. If Claude closes, Codex sees the last check-in and each
pending request's deadline. A new Claude session calling itself `tests`
cannot accidentally inherit those requests. Codex can cancel and reissue
them explicitly.

## Local architecture

Build one Python service layer for room membership, messaging, work requests,
and peer reviews. The CLI provides bounded human output and versioned
`--json` results. A fifth skill, `afriend:chat`, teaches hosts when and how
to call it. Host hooks and an optional stdio MCP server use the same service.
Each host may start its own server. They share durable state through the
store, so no single terminal has to stay open.

Use Python's standard-library SQLite support for a local file under
`$XDG_STATE_HOME/afriend/chat/`, falling back to
`~/.local/state/afriend/chat/`. Keep it outside worktrees and separate from
the run store. SQLite supplies transactions for concurrent check-ins, task
acceptance, and retries. Loose check-in files would require implementing
those rules across multiple files. An MCP-only design would exclude hosts
that can run a CLI but cannot attach a server to an existing session.

Keep the storage interface at the level of operations such as join, send,
read inbox, acknowledge, transition request, and submit review. No caller
depends on SQL, row numbers, or a shared path. Use short transactions,
foreign keys, versioned migrations, and bounded retries for a busy database.
Return a retryable error on exhaustion. Close chat transactions before
waiting for a peer or a model. Keep the existing single-writer run lock
and never require a peer to acquire it. A failed migration leaves the
old store intact. Failure to open chat must leave ordinary reviews usable.

### Membership and discovery

- Start with one OS user on one machine. Derive a local repo room from the
  canonical Git common directory so linked worktrees meet and independent
  clones stay separate. Use the existing Git wrapper. Outside Git, require
  an explicit room. A named room such as `--room release` lets sessions in
  different repositories join deliberately. Show the scope on join.
- Join is opt-in. No process scanning, transcript scraping, or implicit
  enrollment of spawned friends. Give each joining session an opaque random
  ID. Keep host session bindings local. If a host has no stable ID, retain
  the returned handle in that conversation. Never use a single current
  session file per checkout. Resolve names once at send time, reject
  ambiguity, and address the resulting ID.
- Advertise a display name, harness, capabilities, delivery mode, availability,
  and last check-in. Distinguish self-reported details from observed activity.
  Manual and turn-based peers show last seen. A live listener renews a
  short lease. When it expires, remove the live indicator. Leave closes the
  membership. Reconnect with the original binding resumes pending messages
  until the membership expires or is closed.

### Delivery and authority

Set a user default, allow per-harness overrides, and let the receiving
session select its mode on join or change it later. Start at manual on an
unconfigured installation. The sender cannot increase the receiver's access.

| Mode | When the peer hears about work |
| --- | --- |
| `manual` | On explicit inbox check or a bounded `wait` for a message or request |
| `turn` | At a supported host hook, such as prompt submission, with a deduplicated unread count and IDs |
| `live` | Through a registered host integration capable of delivering an event into that open session |

Show requested and effective modes, the reason for any mismatch, and whether
the listener is connected. Refuse an unsupported mode unless the receiver
configured a fallback. A disconnected listener leaves messages queued.
Use [Codex hooks](https://developers.openai.com/codex/hooks/) for a turn
integration. Evaluate [Claude Code Channels](https://code.claude.com/docs/en/channels)
for live delivery on hosts where the preview is enabled and authorized.
Ordinary [MCP resource subscriptions](https://modelcontextprotocol.io/specification/2025-11-25/server/resources)
are optional change notifications. Starting a model turn requires explicit
host support. A skill cannot run itself while a session is idle.

Keep delivery separate from acceptance. Provide an inbox by default.
Permit explicit receiver policies for answering questions or accepting
bounded review requests from selected peers. Unattended model turns require
opt-in, a turn limit, a deadline, and a per-thread reply limit. Never
auto-reply to acknowledgements or status events. Hooks inject only trusted
metadata. Fetch message bodies as untrusted data through the inbox tool.
No message grants permission to run commands, edit files, delegate again,
spend on fresh reviewers, or publish. The receiving host applies its own
user instructions and permissions. Cancellation is a request to stop work
already underway, with confirmation from the worker.

## Message and task contract

Use a versioned envelope with globally unique message, room, sender, and
recipient IDs, a thread ID, optional parent and request IDs, kind, bounded
typed payload, creation time, expiry, and a sender-generated idempotency
key. The room authority supplies ordering and timestamps. Reject unknown
versions and invalid membership, payloads, and references before delivery.
Local room discovery keys and host paths stay off the wire.

- Support direct messages, explicit room posts, threaded replies, and
  targeted work offers. Snapshot room recipients at send time. Replies keep
  the original audience unless a new message explicitly selects another.
  Review payloads always target individual peers.
- A send commits the event and recipient inbox entries together. Retrying
  the same key returns the original ID. Reject a changed payload under that
  key. Return messages in room order with an opaque paging cursor. Reading
  is repeatable until explicit acknowledgement. Acknowledgement records
  receipt only. Expect redelivery after a crash and deduplicate by ID.
- A request starts pending. Its recipient can accept or decline. Acceptance
  records the owner atomically. The owner can post progress, complete with
  evidence, or report failure. The requester can cancel pending work or ask
  an active owner to stop. Deadline expiry closes unfinished requests
  without claiming that the worker stopped. Preserve late responses as
  clearly marked history. Use conditional, versioned transitions so a
  competing terminal action cannot overwrite the winner.
- Expose status, wait with timeout, and cancellation by request ID. Waiting
  times out locally without cancelling the request. Reassignment creates a
  linked new request and warns if an earlier worker may still be active.
  File ownership in a handoff is advisory. Peers coordinate edits and report
  their worktree and revision when relevant.

Expose these actions through the CLI and, later, matching MCP tools.
Bind the MCP connection to the joining session. Derive the sender from the
binding on every call. Return structured results with the relevant IDs,
current state, next cursor where applicable, and actionable error codes.

| Purpose | Proposed `afriend chat` subcommands |
| --- | --- |
| Manage presence | `join`, `peers`, `checkin`, `leave` |
| Converse | `send`, `inbox`, `ack`, `reply`, `thread` |
| Coordinate work | `offer`, `accept`, `decline`, `progress`, `complete`, `fail`, `cancel` |
| Track requests | `status`, `wait` |
| Review | `review`, `submit`, `result` |

Use the same CLI and MCP fixtures to test equivalent behavior. Include
two live sessions of the same harness in one checkout so the tests catch
replies routed by provider name or working directory alone.

## Adversarial reviews

Support three distinct uses.

1. **Ask an open peer.** `afriend chat review FILE --session s1 --peer tests:testability`
   freezes the supplied artifact and sends the selected lens and review
   instructions to that session. Repeat `--peer` for multiple critics.
   Return a request group immediately. Collect a peer report through
   `afriend chat result ID`, even with no configured fresh providers.
2. **Combine peers with a normal run.** An explicit
   `afriend run FILE --session s1 --peer tests:testability` keeps the
   existing fresh roster and starts peer requests for the same frozen
   artifact. The run owner records the group ID and imports validated
   responses available by a bounded cutoff into a separate advisory section
   of the report and export. Record missing responses. Later results remain
   accessible by group ID. Never rewrite a finished run.
3. **Ask a peer to run afriend.** A work offer may request a normal
   `afriend run` under the recipient's own configuration. After acceptance
   and authorization the peer runs the selected mode and returns a run
   reference and an explicitly shared summary. Return a refusal or
   incomplete status when prerequisites fail. Never silently substitute a
   paid call for an unavailable peer.

Reuse snapshot identity, prompt lenses, and the existing findings schema.
Start with bounded frozen artifact bytes. Include a digest, request ID,
reviewer ID, lens, deadline, and any declared revision. A path in another
worktree cannot identify the reviewed bytes. Require responses to match the
request and digest, validate findings or explicit no-findings, and accept
one final response per reviewer request. Missing, invalid, declined, or
expired answers never mean a clean review. Record coverage and label partial
reports. Deliver critiques privately before inviting discussion in a thread.

An open peer may have written the code, seen the discussion, or retained
tools that a spawned friend would lack. Mark these results advisory and
disclose their origin. Keep them out of independent reviewer counts,
blind judging, gate outcomes, and loop convergence. Preserve fresh reviewer
qualification and confinement. No peer can append to a run ledger through
chat. The run owner alone imports results, with request IDs recorded for
deduplication on resume. Ordinary chat never enters a review prompt
automatically.

## Storage and trust

Use afriend's secure directory checks. Require a private user-owned state
directory on POSIX and protect the database, side files, and attachments.
Reject symlink or junction redirection. SQLite opens files by name, so
document the remaining path-race limitation and Windows inherited ACLs.
Local rooms provide routing within one trusted OS account. A process with
the same filesystem privileges can read or alter the store. A display name
or session ID cannot authenticate a person or establish reviewer independence.

Bound message and artifact sizes, inbox pages, and outstanding requests.
Reject oversized content explicitly. Keep bodies out of diagnostics and
ordinary run logs. Offer configurable retention and a preview before
pruning expired conversations and unreferenced attachments. Preserve live
requests and retry records for their supported retry window. Imported
findings follow run retention. A host whose sandbox excludes the state
directory needs a user-authorized integration with access. Surface that
condition in diagnostics without weakening the review sandbox.

## Path to remote rooms

1. **Local core.** Ship the CLI, chat skill, manual delivery, presence,
   threads, handoffs, and peer-only reports first. Include the versioned
   contract and transport-independent tests. Update canonical skill assets
   and sync the plugin projection.
2. **Host integrations.** Add turn hooks, optional MCP tools, supported live
   listeners, and mixed review reporting. Advertise only working capabilities.
   Keep the basic CLI usable without an MCP dependency.
3. **Remote rooms.** Add an explicitly configured relay transport behind
   the same operations. A remote room has a stable relay-issued ID and an
   explicit invitation. A repository URL or matching name never joins or
   uploads a local room. Map a local checkout to a remote room by user choice.

For remote rooms the relay owns membership, ordering, deadlines, and request
transitions. Authenticate each device using revocable credentials over TLS,
bind sessions to devices, and authorize reads, sends, and attachment fetches
by membership and audience. Start with a trusted relay that can read stored
content. Disclose that trust before joining. Keep local rooms fully local.
Require explicit export of selected artifacts, with size and digest checks.
Do not sync transcripts, credentials, whole checkouts, or absolute paths.

Use an outbound connection, a durable local outbox, server acknowledgements,
and cursor-based replay after reconnect. Show queued offline sends separately
from relay-accepted messages. Recheck membership and deadlines on replay.
An offline worker must wait for authoritative acceptance before claiming a
task. Resolve competing actions at the relay. Never place the SQLite file
on a network share. Specify relay deployment, credential storage, retention,
and revocation tests in a dedicated design before enabling remote traffic.

## Acceptance tests

- Start two independent CLI processes in linked worktrees and a third in
  another clone. Verify discovery, explicit cross-repo rooms, duplicate
  names, targeted delivery, and leave/rejoin behavior.
- Interrupt a sender after commit, repeat the send, and crash a reader
  before acknowledgement. Verify one logical message, replay, and one task
  owner under concurrent acceptance, cancellation, and expiry.
- Simulate each delivery mode, a missing hook, a lost listener, and a
  hostile message body. Check effective mode, no elevation into hook
  instructions, no unintended model calls, and bounded reply chains.
- Change the source after sending a review. Verify both reviewers see the
  frozen bytes. Exercise malformed, duplicate, stale, late, and absent
  responses. Run peer-only without a provider and verify a peer cannot
  satisfy a fresh-review quorum or change a gate exit code.
- Check permissions, path redirection, database contention, migration
  failure, retention, resume, and existing CLI and plugin checks. Use fake
  hosts for automated tests. Verify each claimed live integration separately
  with an authorized real session before advertising support.
- Before remote release, run the same contract tests against a relay plus
  disconnect, replay, revoked-device, cross-room access, and concurrent
  claim cases. Confirm local-only sessions generate no relay traffic.
