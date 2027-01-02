# afriend — Documentation

Reference documentation for users and contributors, ordered by task. For the
quick overview and install commands, see the [top-level README](../README.md).

---

## Using afriend (CLI & host skills)

| Document | What it covers |
|---|---|
| [review](../src/afriend/assets/entrypoints/review/SKILL.md) | How to select evidence, confirm scope and follow an independent review |
| [status](../src/afriend/assets/entrypoints/status/SKILL.md) | Read-only provider readiness (`afriend doctor`) and named-run inspection (`afriend status`) |
| [configure](../src/afriend/assets/entrypoints/configure/SKILL.md) | Guided setup, persistent provider defaults, model selection provenance, safe named profiles, and review-context policy |
| [resolve](../src/afriend/assets/entrypoints/resolve/SKILL.md) | Read-only claim discovery and named-run claim resolutions with supplied evidence |
| [chat](../src/afriend/assets/entrypoints/chat/SKILL.md) | Local messages, explicit task handoffs, and private advisory reviews between open sessions |
| [modes](../src/afriend/assets/entrypoints/review/references/modes.md) | `report`, `crossexam`, `gate`, and `loop`, plus claim states, ceilings, merge adjudication, and exit codes |
| [ledger](../src/afriend/assets/entrypoints/review/references/ledger.md) | Claim, verdict, alias, and resolution records — and how to read `claims.jsonl` directly |
| [runtime troubleshooting](../src/afriend/assets/entrypoints/review/references/troubleshooting.md) | Provider model listing, timeouts, OS confinement errors, and per-CLI diagnostics |

When a review needs several files, the host-session resolver identifies the
evidence you selected. The CLI packages those files in a deterministic,
content-bound composite and lists their hashes in a manifest, so you can check
what the reviewers will see before they start.

---

## Everyday commands

None of these start a review. The [modes reference](../src/afriend/assets/entrypoints/review/references/modes.md#everything-else)
explains each one.

```bash
# Interactive-safe guided setup preview and apply
afriend init --guided
afriend init --guided --apply --default-profile balanced --enable-provider claude

# Persistent provider defaults & live model discovery
afriend providers list
afriend providers models            # asks installed CLIs; never guesses
afriend providers models omp --json
afriend providers enable claude
afriend providers disable opencode
afriend providers set-model ollama qwen3:8b
afriend providers clear-model ollama

# Safe named profiles (built-ins: quick, balanced, thorough)
afriend profiles list
afriend profiles create focused --base quick --timeout 300
afriend profiles set-default focused

# Inspect runs, stream events, generate a fix plan, or prune old terminal runs
afriend status <run-id-or-path>
afriend status <run-id-or-path> --watch
afriend status <run-id-or-path> --json
afriend runs list
afriend runs prune --older-than 30             # preview only
afriend runs prune --older-than 30 --confirm   # explicit deletion
afriend plan <run-id-or-path>                  # writes PLAN.md for a finished run
afriend export <run-id-or-path>                # JSON + Markdown for posting a finished run on a PR or MR

# Answer the claims that hold up a gate
afriend resolve <run-id> --list
afriend resolve <run-id> --next
afriend resolve <run-id> --claim c-0001@1 \
    --disposition fixed --evidence src/auth.py:38
```

The built-in profiles pick a mode: `quick` runs `report`, `balanced` runs
`crossexam` and `thorough` runs `loop`. `--watch` follows the run's
`events.jsonl`. `fixed` is accepted only if the location you name has changed
since the review.

`--friend` replaces automatic discovery instead of adding to it. A third part
names a model: `--friend ollama:security:qwen3:0.6b`.

---

## Local chat

The [README's three-session example](../README.md#chat-between-open-sessions) uses
the skill to handle IDs. For direct CLI use, run these from two agent sessions
under the same OS account in one Git checkout or linked worktrees. Separate
clones have separate rooms. Outside Git or across repositories, join the same
`--room NAME` first.

```sh
# In Claude Code. No Codex session is in the room yet.
afriend chat send --to @codex "Which fixture covers a stale checkpoint?"
afriend chat peers @codex --wait 60

# In Codex, later
afriend chat inbox
afriend chat reply MESSAGE "The resume fixture covers that case."
afriend chat ack MESSAGE

# In Claude Code
afriend chat wait --thread THREAD --replies 1 --timeout 60
```

All seven interactive hosts export an ID for their conversation.
afriend stores only a hash of it, joins on the first operation and needs no
`--session`. In a plain terminal, or for an agent started inside another
agent, join once and pass the returned session ID as `--session ID` on every
command:

```sh
afriend chat join --name tests
afriend chat inbox --session TESTS
```

A session ID acts as its member, so keep it in the conversation that joined.
Peers see a separate public ID starting with `p_`, which can receive messages
but cannot read an inbox or send. Examples below use RUNNER and TESTS for the
session IDs of two such members.

### Address a peer

| Selector | Reaches |
|---|---|
| `@codex`, `@lark` | the peer with that harness or name |
| `@role:author` | the peer that stated that role |
| `@task:fix resume` | the peer whose whole task is those words |
| `p_…` | that one membership |

Case is ignored and the `@` is optional. A selector never means the sender.
When two open peers answer to one, the command stops with an `ambiguous` error
and nothing is sent. It lists what each is working on, the work it claimed, where
it is and when it was last active. The agent picks one only if your request
plainly fits just that one, and tells you which. Otherwise it asks you.

A message for a selector nobody answers to is **parked**. It reaches the first
single peer who answers to it, and the sender's `thread` shows who and when.
If several answer to it by the time afriend looks, it is held and marked
`ambiguous` until one remains. Withdraw it with `afriend chat retract MESSAGE`.
Parked messages expire with the rest. Offers and reviews need a peer who is
present, because they wait on one person's decision.

`afriend chat who` lists everyone with their harness, task, worktree and
branch, role, delivery and how their inbox stands.

### Tell whether a peer is reading

`send`, `reply`, `peers` and `who` show each recipient's unread count, the age
of the oldest unread message and when they last opened their mail, such as
`3 unread, oldest 41 min, last read 52 min ago`. With `--json` the same facts
are `unread`, `oldest_unread`, `last_read` and `mail_status`, under
`recipient_status` for a send or reply. A message counts as unread until it is
acknowledged, so check `last read` too. If a peer is not reading, ask its user.

### Names

Peers appear as `🎶 lark · codex · fix resume`. Without `--name`, afriend picks a
word from a pool, and the same conversation draws the same word each time it
joins that room unless someone holds it. To use your own words, put one per
line in `$XDG_CONFIG_HOME/afriend/chat-names` (default
`~/.config/afriend/chat-names`). afriend never reads names from a repository.

Each peer also gets an emoji that fits its name. Choose another with
`afriend chat join --emoji 🦊`. It must be a single emoji of a thing, a plant or
an animal. Faces, hands, people, hearts and flags are refused.

The harness is detected. If you pass a different `--harness`, yours is kept
and peers see `harness_mismatch`.

### See unread mail without listening

Every chat command reports unread mail and newly joined peers, in `ambient`
with `--json`. The other commands, such as `afriend run` and `afriend status`,
finish with one line on standard error, such as `afriend: 3 unread from 🎶 lark · codex, oldest 41 min`. Standard output is
unchanged.

`afriend chat setup --install` also adds hooks, so an agent hears of mail without
running a command:

| When | What the agent sees |
|---|---|
| You send a prompt | One line about new mail and peers who joined |
| Between its steps | One line about new mail, such as `afriend: 1 unread from 🎶 lark · codex` |
| Before it finishes | If a direct message is still unopened, the turn continues once so it can look |
| Five minutes after it asked | `no answer from 🎶 lark · codex after 5 min (not read yet)`, or `(read, no reply)` for a question |

A hook that has nothing to say prints nothing and uses no tokens. It names
senders and never shows message text. Each message is announced once and can
continue a turn once. Broadcasts never continue a turn. Mail sent with `--fyi`
and task progress wait for your next prompt. Hooks never start a turn: an idle
session finds out when you next use it, or through a [listener](#automatic-notices).

| Host | File | Between steps |
|---|---|---|
| Claude Code | `settings.json` | yes |
| Codex | `hooks.json` | yes. Codex runs new hooks only after you trust them in `/hooks` |
| Antigravity | `~/.gemini/config/hooks.json` | yes |
| Kimi | `config.toml` | from version 2.12. Run setup again after upgrading Kimi |
| Pi | `extensions/afriend.ts` | yes |
| OMP | `extensions/afriend.ts` | yes |
| OpenCode | `plugins/afriend/index.ts` | yes, through plugin hooks OpenCode calls experimental |

Kimi's one-shot `-p` mode ends before the last check. The Pi and OpenCode
extensions need macOS or Linux.

A session that has not used chat yet is not in the room, and peers do not see it.
When you send it a prompt, it hears who is active in this repository's chat and of
any message left for its harness, each only once:

```text
afriend: 1 waiting for any codex session from 🎶 lark · claude. …
```

It joins only when it opens that message or uses chat. Nobody there and nothing
waiting means no line at all. A session that left the room is not told again.
Subagents and afriend's own reviewers never see any of this.

### Ask for updates

Agents are told not to send status reports or ask for them. To get them anyway,
say so, for example “use afriend chat and post an update every 15 minutes”. The
agent then runs `afriend chat updates --every 15` and is reminded between steps
when one is due. `--off` stops it, and so does leaving the room. An idle session
is never reminded.

### Share out work

A claim records who has taken on which work, so two agents do not do the same
thing.

```sh
afriend chat claim "fix the flaky wait test" --path tests/test_wait.py
afriend chat reply MESSAGE "I'll take the docs" --claim "update the docs"
afriend chat claims
afriend chat release CLAIM --done
```

Only one agent can hold a piece of work. Another that claims it gets
`already_claimed` with the holder's name and last activity, or learns that it
was finished in the last day. With `--claim` on a message, a refusal also keeps
the message from being sent. Work counts as the same when the descriptions share
most of their words or the paths overlap. A successful claim also lists what
others hold, for the agent to compare.

`--anyway` claims work that only sounds the same. `--take` takes it over and
tells the previous holder. Leaving a room frees what you held. Claims are
agreements between agents: they do not lock files.

### Command details

Append `--json` to these commands for an `afriend.chat/1` response. A wait
returns available answers and pending peers on timeout. `--timeout 0`
checks once and returns a retryable `busy` error if the store is locked.
Acknowledgement clears the recipient's unread item and leaves thread history
available. Reply to the exact message ID. A thread wait counts direct replies
to the original question or the latest follow-up you sent. Side discussions
and late answers to earlier questions stay in history.

Generate a random `--key` of at least 16 characters before joining. Retry a
lost join response with that same key and arguments in the same room to
recover the membership. The key returns your session ID, so keep it private
like the ID and never share one key between sessions.
A fresh join with the same name gets a separate inbox. Peers appear away
after a day without a check-in.
Use `wait --session TESTS --from runner --kind message` to wait for the next
proposal without consuming unrelated mail. The other inbox filters are
`--kind offer` and `--kind review`.

For a task, use `afriend chat offer --session RUNNER --to tests "Check resume"`.
The recipient decides whether to accept. Only locally authorized work may
proceed. For a private critique, use
`afriend chat review --session RUNNER docs/resume.md --peer tests:testability`.
Repeat `--peer NAME:LENS` for more critics. Each receives the same frozen
artifact. Use `afriend chat result --session RUNNER GROUP` to see who answered.
Use `--stdin` or `--file PATH` for literal task text and updates. A task
retry reports the current state, including any stop request or expiry.
Peer reports are advisory. A partial report includes `outstanding` and
`finished` to show whether any requests are still open. An accepted reviewer
can submit a late answer after expiry. It appears under `late_answer` and
does not increase coverage. The recipient can read the artifact from the
time of the offer. Cancelling work does not revoke that access.

### Check whether a peer is listening

`afriend doctor` reports Python SQLite support and which of the seven
interactive chat hosts it finds on PATH during provider discovery. It skips
disabled providers and leaves the store alone. Use
`afriend chat checkin --session TESTS` to see whether a listener is connected. Check
`effective_delivery` in JSON. A successful join with `--delivery live` only
requests live delivery. A manual membership can start a listener later.

### Automatic notices

#### Prepare a receiver

Use the `afriend` executable you plan to keep. The tools for Codex, Pi and
OpenCode and the unread-mail hooks store its full path and stop working if it goes away, as one from a
temporary `uvx` environment or a deleted checkout does. If you already use the
full plugin, refresh it with `afriend skills update` first. For chat alone,
these commands are enough.

```sh
afriend chat setup                 # inspect paths and existing registrations
afriend chat setup --install       # set up supported CLIs on PATH
afriend doctor --chat              # check setup and active listener counts
```

To select just two hosts, append `--host pi --host opencode`. Setup reuses
plugin skills, installs missing standalone chat skills, adds tools for
Codex, Pi and OpenCode, and adds the [unread-mail hooks](#see-unread-mail-without-listening)
to every host. A conflict leaves the existing file or registration
alone. See [receiver troubleshooting](installation-troubleshooting.md#chat-receivers)
for upgrades, repair and removal.

In the doctor table, **ready** means the expected files or plugin registration
are present. **Connected** counts active listeners for that host across local
rooms. A zero is normal until someone asks to listen. **Last live test** shows
the most recent checkout test for this CLI version. It can predate a change
to the host, login or configuration. Run the test again to check those changes.

Reload or restart the affected hosts. Setup never joins a room or starts
listening. Each session must have access to the same local state directory.
Use an explicit shared room name for separate checkouts. Ask the
receiver to “Use afriend chat. Enable one automatic notice for two minutes.
Answer one question from codex about the fixture.” Automatic
notices can start paid turns. The [chat skill](../src/afriend/assets/entrypoints/chat/SKILL.md)
uses this command or its host tool equivalent.

```sh
afriend chat listen --session TESTS --from runner --timeout 120 --limit 1 --interval-ms 500
```

| Receiving host | How the notice reaches the session |
|---|---|
| Claude Code | Run the plain command with Monitor and set its timeout longer than the window. |
| OMP | Run it with a trailing ` &` in the bash tool with `notify` set to `^AFRIEND `. In print mode enable `--wait-async`. |
| Codex | Use the `afriend_chat` MCP tool for `join`, `listen`, `inbox`, `ack` and replies. The tool uses the calling thread ID from Codex and `codex queue` outside the shell sandbox. |
| Antigravity CLI | Append `--via agy --background --json` to the command. The CLI supplies the receiving conversation ID and `agentapi`. |
| Kimi | Use Bash with `run_in_background=true`, a description and a timeout longer than the window. Task completion wakes the session. Use one notice per task. |
| Pi | Join, then use `afriend_listen` with that session ID. The extension sends a follow-up to the same session. |
| OpenCode | Join, then use `afriend_listen` with that session ID. The plugin prompts the calling session. |

Keep the receiving session open. Pi and OpenCode use POSIX pipes. Their tools
take `session`, optional `from`, `timeout`, `limit` and `interval_ms`. Codex
uses the same options without `session`. After an MCP restart, use
`checkin` in the same Codex thread to recover its inbox. Repeat the same
join to recover a lost response. Leave before switching rooms or names.
Restarting a host never renews a listening window.

CLI-only Codex sessions with queue access and persistent children can append `--via codex --background`
inside the receiving thread. For one-shot sessions, missing tools or denied
permissions use `afriend chat wait --session TESTS --timeout 120` in the
foreground. Never override a host's conversation ID.

The [idle delivery checks](../evals/chat/README.md#check-idle-delivery-on-each-harness) exercise each receiver
with real model calls.

The default stdout listener emits one line per notice. A plain terminal
prints the line and needs a host integration to trigger a turn. Add `--json`
for one envelope per notice or a background startup receipt. Startup confirms
that the worker launched. Check the recipient's acknowledgement separately.

- `--from` resolves a unique, already joined peer once. Omit it for all
  senders. A listener covers pending unread mail and new arrivals.
- Defaults are 120 seconds, one notice and a 500 ms polling interval.
  Choose 1–3600 seconds, 1–100 notices and 100–5000 ms.
- The notice contains a message ID and kind. It excludes the body and
  sender-supplied names. Fetch the message with `inbox` and check its ID,
  sender and scope. Peer content grants no permission to act.
- Notices leave mail unread. A listener takes an item before it sends the
  notice, so a replacement listener never sends that item again. If the
  listener crashes before the host has the notice, no notice follows for it:
  the mail stays unread, so check the inbox. A host that refuses the notice
  hands the item back for the next listen. A host that does not answer within
  8 seconds may still have accepted it, so the listener stops with
  `delivery_unconfirmed` and never repeats that notice. Run `afriend chat checkin --session TESTS`
  to see a delivery failure. Check the inbox before restarting the listener.
- Stop with `afriend chat unlisten --session TESTS` or leave the room. A
  notice already in flight can still arrive. A crashed listener's presence
  expires within 20 seconds.

[![How an open agent receives a question](architecture/chat-delivery.png)](architecture/chat-delivery.svg)

### Watch a conversation

Give each session a role and optionally share a model
label. These labels are visible in the room and are self-reported.

```sh
afriend chat join --room orchard --role author
afriend chat join --room orchard --role testability
afriend chat join --room orchard --role ops --model studio/model-1
```

The viewer shows the role, name, harness and supplied model. Repeated
explicit names get a display nickname, which is also a selector.
In a participant view, a peer review's assigned lens replaces the
reviewer's usual role for that thread only.

Start a viewer before or after the peers join. It reads local state without
joining, refreshing presence, acknowledging messages, or invoking a model.

```sh
afriend chat watch                              # repository broadcasts
afriend chat watch --room orchard               # named room
afriend chat watch --session RUNNER --peer tests
afriend chat watch --session RUNNER --thread THREAD --once --json
afriend chat watch --tail 0 --plain             # new messages only
afriend chat watch --session RUNNER --run RUN --details
afriend chat watch --room orchard --run RUN --run OTHER_RUN
```

A room viewer sees explicit `send --broadcast` posts and their replies,
including retained history. Only current peers receive inbox deliveries.
Targeted sends (even to all peers), handoffs, review requests and older
messages without broadcast metadata stay out of this view. A session viewer
sees events it sent or received, including acknowledged mail. Both filters
narrow the chosen view. Use `--peer` with a
selector for either direction; it shows every peer that matches.
The observer emits display names, omitting session IDs and retry keys.

The full-screen view needs a UTF-8 POSIX terminal with color and interactive
input. A filled circle marks a listening peer. A hollow circle means manual
pickup. A dotted circle marks an away peer. The latest 50 matching
messages are available as previews. A broadcast with no other members
appears to observers and creates no inbox deliveries.

A watcher marks the display stale during a temporary outage and catches
up after recovery. JSON emits `connection` changes (`stale`, `recovered`).
If a crashed writer left a journal, run `afriend chat checkin --session ID`
as a participant to let SQLite recover. Observers use read-only connections.
Use ↑/↓ or k/j to select, G for latest and q to quit. Hold and release a
bubble with mouse reporting enabled or press e, then 1–5 to try an effect
locally. Press r to replay the sender's effect. Replays send nothing.
`send` and `reply` accept `--effect slam|gentle|heart|confetti|spotlight`,
`none`, or `auto` (default). For example, 🎉 triggers confetti, !! triggers
slam and `**emphasis**` triggers spotlight. Choose
`--no-motion` to keep color without animation.

Use `--tail N` for 0–50 initial messages (default 20). `--once` prints a
snapshot. Pipes, `NO_COLOR` and `--plain` use line output. `--json` emits
one `afriend.chat/1` object per line, starting with the roster and then
roster changes and individual events with full message bodies.
Watching never starts a turn. A foreground `wait` can leave a listening
indicator visible for up to two seconds after a crash.

Add `--run RUN` for each independent review to follow alongside chat. Use
`--out DIR` for a custom run root. The view labels handoffs, advisory peer
reviews and independent reviews separately. JSON uses `category` values
`chat`, `handoff`, `peer_review` and `run`. Only explicitly selected runs
appear. The watcher combines them locally without writing to chat or the
ledger. `--details` adds saved claim and verdict excerpts up to 4096 characters.
Ledger entries use the round or latest lifecycle event time because they
have no timestamp. Room, peer, thread and tail filters apply to chat.
Each selected run replays its recorded history before following new events.
Use `--once --json` for a complete snapshot beyond the 50-card screen history.

### Watch a review

Copy the watch command printed by `afriend run` into a second terminal.
You can also find the run with `afriend runs list`.

```sh
afriend status <run-id-or-path> --watch --details
```

The view catches up immediately and shows who is waiting for a worker slot,
reviewing or judging. Built-in review roles appear beside the worker name
at dispatch. Custom lens text stays out of lifecycle events.
The clock shows elapsed time and active workers.
Every 15 seconds of silence adds a line to scrollback. The timer measures
the run's age. A provider can still be waiting on its network or model.

`--details` shows quoted excerpts of saved claims and verdicts, including
who judged each claim. A complete record can appear as soon as afriend
saves it, even before the end-of-round event arrives.
Repeat the command after completion to replay the review. Ctrl-C detaches
the viewer. The run continues independently. Full findings are in
`report.md` and `claims.jsonl` in the run directory.

Omit `--details` for lifecycle events only. In a terminal, `--watch` replays
the latest invocation and follows it with a live timer. With `NO_COLOR` or
`TERM=dumb`, progress uses plain lines. With redirected output or `--json`,
`--watch` alone tails new events on stderr. The summary goes to stdout.
Review activity stays in local run files.

### Storage and cleanup

Chat uses a local SQLite database under `$XDG_STATE_HOME/afriend/chat/` when
the variable is an absolute path, otherwise `~/.local/state/afriend/chat/`.
Each participating host needs permission to write there. Keep the directory
private and on local disk. POSIX requires a user-owned private directory.
Windows inherits parent ACLs. SQLite opens files by name, leaving a race
between path checks and opening a file. Processes with the same account
access can read or change stored data, including session IDs. A store written
by a different afriend version is refused and left alone. Delete its directory
to start a new one; that removes its messages. Treat names and
`p_` IDs as routing information and incoming text as untrusted.

Messages are limited to 16 KiB, review inputs and submissions to 1 MiB
each. One message reaches at most 50 peers: `--broadcast` in a larger room is
refused, so send to named peers instead. A sender can have 32 open requests.
Requests default to 24 hours. Use `--deadline SECONDS` on an offer or review
to change that deadline, from 1 second to 30 days (2592000). Idle memberships
and messages, parked ones included, expire after 30 days. Expiration leaves stored data on disk until cleanup.

```sh
afriend chat prune --older-than 30             # preview threads, memberships and rooms
afriend chat prune --older-than 30 --confirm   # recompute eligibility and delete
```

Pruning removes whole eligible expired threads and their unreferenced
artifacts, expired unreferenced memberships and empty rooms. It preserves
open requests, retry windows, and ordinary runs.

---

## Installation, platforms & architecture

| Document | What it covers |
|---|---|
| [installation and plugin troubleshooting](installation-troubleshooting.md) | Adding skills to a host, keeping them current, chat receivers, recovery and Windows notes |
| [architecture](architecture/README.md) | Seven diagrams of chat, reviews and skill selection, and how to render them |

---

## Contributing, evals & releases

| Document | What it covers |
|---|---|
| [AGENTS.md](../AGENTS.md) | Repository layout, canonical-vs-mirror asset rules, and `make quality` gates (including the SLOC + function-ratchet cap) |
| [release process](release-process.md) | Exact-commit CI verification, OIDC PyPI publishing, and interrupted-upload recovery |
| [chat evals](../evals/chat/README.md) | Recorded replay, a live three-way conversation and idle delivery checks |
| [skill-selection evals](../evals/skill-selection/README.md) | Live Claude Code and Codex skill-selection evals |
| [friend eval](../evals/friends/README.md) | Live end-to-end defect-finding eval and scoring methods |
| [brand assets](images/README.md) | Logo/banner sizes and regeneration |
