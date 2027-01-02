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

## Watch a review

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

---

## Local chat

The [chat guide](chat.md) covers messages between open sessions: naming a peer,
unread mail, sharing out work, automatic notices, the live viewer and cleanup.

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
