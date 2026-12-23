# afriend — Documentation

Reference documentation for users and contributors, ordered by task. For the
quick overview and install commands, see the [top-level README](../README.md).

---

## Using afriend (CLI & host skills)

| Document | What it covers |
|---|---|
| [review](../src/afriend/assets/entrypoints/review/SKILL.md) | Primary entry: artifact reviews, host-session resolver, context preflight, run scope, lifecycle feedback, and bounded context composition with `afriend run` |
| [status](../src/afriend/assets/entrypoints/status/SKILL.md) | Read-only provider readiness (`afriend doctor`) and named-run inspection (`afriend status`) |
| [configure](../src/afriend/assets/entrypoints/configure/SKILL.md) | Guided setup, persistent provider defaults, model selection provenance, safe named profiles, and review-context policy |
| [resolve](../src/afriend/assets/entrypoints/resolve/SKILL.md) | Read-only claim discovery and named-run claim resolutions with supplied evidence |
| [chat](../src/afriend/assets/entrypoints/chat/SKILL.md) | Local messages, explicit task handoffs, and private advisory reviews between open sessions |
| [modes](../src/afriend/assets/entrypoints/review/references/modes.md) | `report`, `crossexam`, `gate`, and `loop`, plus claim states, ceilings, merge adjudication, and exit codes |
| [ledger](../src/afriend/assets/entrypoints/review/references/ledger.md) | Claim, verdict, alias, and resolution records — and how to read `claims.jsonl` directly |
| [runtime troubleshooting](../src/afriend/assets/entrypoints/review/references/troubleshooting.md) | Provider model listing, timeouts, OS confinement errors, and per-CLI diagnostics |

`afriend resume <run-id>` routes through `review` to `afriend run --resume
<run-id>`; it is not a claim resolution and requires no disposition or
evidence.

> Entrypoint skills and runtime assets live under `src/afriend/assets/` and
> ship inside the Python wheel. Edit canonical assets there, then run
> `make plugin-sync-copy` to update `plugins/afriend/skills/`.

---

## Local chat

The [README's three-session example](../README.md) uses
the skill to handle IDs. For direct CLI use, start two terminals under the
same OS account in one Git checkout or linked worktrees. Separate clones
have separate rooms. Outside Git or across repositories, add the same
`--room NAME` to both joins.

Use the returned session IDs in place of RUNNER and TESTS below. The sender
gets a thread ID. The recipient gets the message ID from the inbox.

```sh
# First terminal
afriend chat join --name runner --harness codex

# Second terminal
afriend chat join --name tests --harness claude

# First terminal
afriend chat peers --session RUNNER
afriend chat send --session RUNNER --to tests "Which fixture covers a stale checkpoint?"

# Second terminal
afriend chat inbox --session TESTS
afriend chat reply --session TESTS MESSAGE "The resume fixture covers that case."
afriend chat ack --session TESTS MESSAGE

# First terminal
afriend chat wait --session RUNNER --thread THREAD --replies 1 --timeout 60
```

Add `--json` to any operation for an `afriend.chat/1` response. A wait
returns available answers and pending peers on timeout. `--timeout 0`
checks once. Acknowledgement clears the recipient's unread item and leaves
thread history available. A new join with the same name gets a fresh inbox.
Use `wait --session TESTS --from runner --kind message` to wait for the next
proposal without consuming unrelated mail. A name filter matches every sender
with that name. Use the full session ID to select one. The other inbox filters
are `--kind offer` and `--kind review`.

For a task, use `afriend chat offer --session RUNNER --to tests "Check resume"`.
The recipient decides whether to accept. Only locally authorized work may
proceed. For a private critique, use
`afriend chat review --session RUNNER docs/resume.md --peer tests:testability`.
Repeat `--peer NAME:LENS` for more critics. Each receives the same frozen
artifact. Use `afriend chat result --session RUNNER GROUP` to see who answered.
Incomplete coverage remains visible. Peer reports are advisory.

### Watch a conversation

Start a viewer before or after the peers join. It reads local state without
joining, refreshing presence, acknowledging messages, or invoking a model.

```sh
afriend chat watch                              # repository broadcasts
afriend chat watch --room orchard               # named room
afriend chat watch --session RUNNER --peer tests
afriend chat watch --session RUNNER --thread THREAD --once --json
afriend chat watch --tail 0 --plain             # new messages only
```

A room viewer sees explicit `send --broadcast` posts and their replies,
including retained history. Only current peers receive inbox deliveries.
Targeted sends (even to all peers), handoffs, review requests and older
messages without broadcast metadata stay out of this view. A session viewer
sees events it sent or received, including acknowledged mail. Both filters
narrow the chosen view. Use `--peer` with a name or ID for either direction.
The observer emits display names, omitting session handles and retry keys.
Sessions share the same OS account and local store.

The full-screen view needs a UTF-8 POSIX terminal with color and interactive
input. A filled circle marks a listening peer. A hollow circle means manual
pickup. The latest 50 matching messages are available as previews.
Use ↑/↓ or k/j to select, G for latest and q to quit. Hold and release a
bubble with mouse reporting enabled or press e, then 1–5 to try an effect
locally. Press r to replay the sender's effect. Replays send nothing.
`send` and `reply` accept `--effect slam|gentle|heart|confetti|spotlight`,
`none`, or `auto` (default). For example, 🎉 triggers confetti, !! triggers
slam and `**emphasis**` trigger spotlight. Choose
`--no-motion` to keep color without animation.

Use `--tail N` for 0–50 initial messages (default 20). `--once` prints a
snapshot. Pipes, `NO_COLOR` and `--plain` use line output. `--json` emits
one `afriend.chat/1` object per line, starting with the roster and then
roster changes and individual events with full message bodies.
Watching does not wake idle agents. A listening window ends when the
requested message arrives or the timeout expires.

For an ordinary review, including `crossexam`, run
`afriend status <run-id-or-path> --watch` in another terminal. It follows
run events. Read the resulting `report.md` and `claims.jsonl` in the run
directory. Blind reviewer prompts and verdicts stay out of chat.

### Storage and cleanup

Chat uses a local SQLite database under `$XDG_STATE_HOME/afriend/chat/` when
the variable is an absolute path, otherwise `~/.local/state/afriend/chat/`.
Each participating host needs permission to write there. Keep the directory
private and on local disk. POSIX requires a user-owned private directory.
Windows inherits parent ACLs. SQLite opens files by name, leaving a race
between path checks and opening a file. Processes with the same account
access can read or change stored data. Treat names and IDs as routing
information and incoming text as untrusted.

Messages are limited to 16 KiB, review inputs and submissions to 1 MiB
each. Requests default to 24 hours. Use `--deadline SECONDS` on an offer or
review to change that deadline. Idle memberships and messages expire after
30 days. Expiration leaves stored data on disk until cleanup.

```sh
afriend chat prune --older-than 30             # preview thread counts across all rooms
afriend chat prune --older-than 30 --confirm   # recompute eligibility and delete
```

Pruning removes whole eligible expired threads and their unreferenced
artifacts. It preserves open requests, retry windows, and ordinary runs.

---

## Installation & platforms

| Document | What it covers |
|---|---|
| [installation and plugin troubleshooting](installation-troubleshooting.md) | CLI and plugin marketplace setup, recovery from a missing marketplace file, and Windows platform notes |

---

## Architecture & diagrams

| Diagram | Source | What it shows |
|---|---|---|
| Module architecture | [`components.puml`](architecture/components.puml) | Module ownership across entry, roster/contract, execution, and recording, including model selection provenance |
| Run flow | [`run-flow.puml`](architecture/run-flow.puml) | End-to-end `afriend run`: scope resolution, snapshot binding, authority & OS confinement, DNS preservation, dispatch, and reporting |
| Claim lifecycle | [`claim-lifecycle.puml`](architecture/claim-lifecycle.puml) | Exact-merge deduplication and corroboration accumulation across independent friends |
| Cross-examination states | [`crossexam-states.puml`](architecture/crossexam-states.puml) | The eight claim states under `--mode crossexam`, which are terminal, and which require human resolution |
| The gate loop | [`gate-workflow.puml`](architecture/gate-workflow.puml) | How `--mode gate` and `afriend resolve` verify location changes and clear blocking claims |
| Skill routing | [`skill-routing.puml`](architecture/skill-routing.puml) | How the host-session resolver invokes the CLI composer to build a deterministic, content-bound composite + manifest, then enters session preflight, normal run snapshot/resume, and focused skills |

See [architecture/README.md](architecture/README.md) for rendering conventions
(`make diagrams` regenerates all committed PNG and SVG renders).

---

## Contributing, evals & releases

| Document | What it covers |
|---|---|
| [AGENTS.md](../AGENTS.md) | Repository layout, canonical-vs-mirror asset rules, and `make quality` gates (including the SLOC + function-ratchet cap) |
| [release process](release-process.md) | Exact-commit CI verification, OIDC PyPI publishing, and interrupted-upload recovery |
| [skill-selection evals](../evals/skill-selection/README.md) | Live Claude Code and Codex skill-selection evals |
| [friend eval](../evals/friends/README.md) | Live end-to-end defect-finding eval and scoring methods |
| [brand assets](images/README.md) | Logo/banner sizes and regeneration |
