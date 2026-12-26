![afriend](https://raw.githubusercontent.com/livingstaccato/afriend/main/docs/images/brand/afriend-banner.png)

# afriend

> Ask agents in open terminals to work together, or send a spec, plan or
> diff to fresh reviewers and have them challenge each other's findings.

[![Python](https://img.shields.io/badge/python-3.11%2B-blue)](pyproject.toml)
[![Dependencies](https://img.shields.io/badge/runtime%20deps-none-brightgreen)](pyproject.toml)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Tests](https://img.shields.io/badge/tests-4774-brightgreen)](tests/)

Use **chat** when another session already has the context you need.
Use **run** for an independent review. You get a ranked report and an
append-only claim ledger that records what each reviewer found and how
the other reviewers judged it.

---

## Contents

- [Install](#install)
- [Quickstart](#quickstart)
- [Chat between open sessions](#chat-between-open-sessions)
- [Modes](#modes)
- [Supported friends](#supported-friends)
- [How it works](#how-it-works)
- [Lenses & output](#lenses--output)
- [Using afriend inside an agent host](#using-afriend-inside-an-agent-host)
- [Documentation](#documentation)
- [Development](#development)

---

## Install

Requires **Python 3.11+**. Local chat uses Python's SQLite support.
Running a review with `afriend run` requires at least one installed agent CLI. Judging modes
(`crossexam`, `gate`, `loop`) require two independent non-host friends. The
runner itself is **stdlib-only** — zero runtime dependencies on Linux, macOS,
and Windows.

```bash
uv tool install afriend
afriend
```

Run bare, `afriend` prints a home screen: each friend on this machine with a
short readiness label, what a plain `afriend run FILE` would dispatch, and the
commands to reach for (`afriend --json` gives the same as JSON):

```text
Friends on this machine  (host: claude, detected)
  ready      codex      schema enforced   read-only
  ready      pi         schema prompt     read-only   model verda/kimi-k3-1-pro
  host       claude     left out (you're running inside it) — add a fresh worker: --friend
                        claude:LENS --fresh-host-worker
  off        agy        disabled — enable: afriend providers enable agy

A plain `afriend run FILE` here would use:
  codex-assumptions, pi-kimi-ops
  mode report · profile quick · roster discovery · egress landlock, ports 53,443
```

`afriend doctor` gives the full detail for each provider: its readiness and the
controls it can enforce. `ready` is only a lookup. `afriend doctor --probe` runs
one small test review through each friend, confined as a real run confines it,
so a CLI that cannot start under the sandbox shows up before a review does. The
probe makes real model calls on your own logins.

**Upgrading.** The CLI and the skills a host loads are installed separately.
After upgrading the CLI, refresh the hosts that already have afriend:

```bash
uv tool upgrade afriend
afriend skills update --dry-run   # show every change, make none
afriend skills update
```

See [installation](docs/installation-troubleshooting.md) for adding the skills
to a host, moving a host off a Git checkout, and recovery.

<details>
<summary>Other install methods &amp; platform notes</summary>

```bash
# Directly from git
uv tool install git+https://github.com/livingstaccato/afriend

# From a local checkout
git clone https://github.com/livingstaccato/afriend
cd afriend
uv tool install .

# Without installing
python -m afriend doctor
```

Linux and macOS confine friends with `bwrap` and `sandbox-exec`. Windows has
neither, so most friends need `--allow-unsandboxed-friend` there. See the
[Windows notes](docs/installation-troubleshooting.md#windows-notes).

</details>

---

## Quickstart

Run a review — **stdout** prints one path (the run directory), while progress
streams to **stderr**:

```bash
# Default review (report mode, auto-discovered friends)
afriend run docs/my-design.md

# Print the ranked report directly
cat "$(afriend run docs/my-design.md --mode report)/report.md"

# Pick specific friends, lenses, and optional requested models
afriend run spec.md --friend codex:security --friend omp:ops
afriend run spec.md --friend ollama:security:qwen3:0.6b
```

Configure persistent defaults, inspect available models, or manage runs without
dispatching anything:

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
```

> **Note:** `--friend` **replaces** automatic discovery. A `report` with one friend
> runs as a recorded downgrade in `run.json` and `report.md`;
> `crossexam`, `gate`, and `loop` require at least two independent non-host
> friends and refuse with exit 3 before a run directory is created.

---

## Chat between open sessions

Suppose Codex has a proposal and you want Claude Code and OMP to critique
it. You can send the proposal once and see both replies in one terminal.
Use the same account on one machine and the same checkout or linked
worktrees. For separate clones, ask everyone to join the same named room.

**Set up once.** Preview the changes, install the receivers you want, then
reload those hosts. Leave out the host flags to install for every supported
CLI on PATH. Installation alone starts no conversations.

```sh
afriend chat setup
afriend chat setup --install --host codex --host claude --host omp
afriend doctor --chat
```

**Watch a shared discussion.** Run `afriend chat watch` in another terminal
in the checkout. Then give these instructions to each session, in order.
Wait for each session to confirm before moving on. A notice may start a
paid turn. If either listener times out, ask that session to listen again
before sending the question.

| Session | Prompt |
|---|---|
| Codex | Use afriend chat to join as codex. Tell me when you've joined and wait for my next instruction. |
| Claude Code | Use afriend chat to join as claude. Enable one automatic notice for two minutes and answer one question from codex about the proposal. |
| oh-my-pi | Use afriend chat to join as omp. Enable one automatic notice for two minutes and answer one question from codex about the proposal. |
| Codex | Broadcast your last proposal to this afriend room. Ask for critiques, wait up to two minutes for both replies and post your decision in the same thread. |

Any session can lead. The host selects the text and keeps track of IDs.
Group replies are visible to the original audience. For separate critiques
of a frozen file, use `afriend chat review`. These answers are advisory and
never clear a gate.

**Keep a discussion private.** Ask Codex to send only to claude and omp
instead of broadcasting. The room view omits targeted messages. To see them,
run `afriend chat watch --session ID` with your own participating session ID.
Anyone with access to the same OS account can read the local database.

The [chat guide](docs/README.md#local-chat) covers direct CLI use, delivery
options for each host, following a review alongside the conversation, storage
and cleanup. To see chat without setting anything up, run
`python3 evals/chat/replay.py` in a checkout: it replays a recorded exchange
and calls no model.

---

## Modes

| Mode | Profile | What it does |
|---|---|---|
| `report` | `quick` *(default)* | Parallel critique fan-out; identical claims merge into one ranked report. |
| `crossexam` | `balanced` | Friends judge claims they did not write, blind, for three total rounds by default until each settles or deadlocks. |
| `gate` | — | Fails with exit `1` while any non-advisory claim remains unresolved; clear claims explicitly with `afriend resolve`. |
| `loop` | `thorough` | Repeats for a maximum of five iterations by default until two consecutive dry rounds surface nothing new. |

```bash
afriend run docs/design.md --mode crossexam
afriend run docs/design.md --mode gate       # exit 1 while anything blocks
afriend resolve <run-id> --list
afriend resolve <run-id> --next
afriend resolve <run-id> --claim c-0001@1 \
    --disposition fixed --evidence src/auth.py:38
```

Disagreement is preserved rather than averaged away: two judges who still
disagree at `--max-rounds` leave a claim `deadlocked`, and the report quotes
both sides verbatim. `--disposition fixed` is accepted only when the location
you name has changed since the run's snapshot.

The built-in profiles select a mode: `quick`, `balanced` and `thorough`.
[Modes and flags](src/afriend/assets/entrypoints/review/references/modes.md) covers claim states, ceilings, token budgets,
rosters, merge adjudication, resuming and [exit codes](src/afriend/assets/entrypoints/review/references/modes.md#exit-codes).

---

## Supported friends

| Friend | CLI | Needs OS sandbox | External tools | Notes |
|---|---|---|---|---|
| `claude` | Claude Code | no, confines its own writes | denied | Can read outside the review directory |
| `codex` | Codex | yes | denied | Runs in a private `CODEX_HOME` |
| `omp` | oh-my-pi | yes | denied | Runs on a private copy of its settings and login |
| `pi` | pi | yes | denied | Runs on private copies of its login and model list |
| `agy` | Google Antigravity | yes | need your grant | Its built-in web and messaging tools cannot be turned off |
| `opencode` | OpenCode | yes | denied | Has no read-only mode, so it reviews the document alone by default |
| `kimi` | Kimi Code | yes | denied | Takes its prompt as an argument, so very large reviews are refused |
| `ollama` | local HTTP endpoint | no, gets only the document | none | Needs an explicit model |

The reference covers what differs between them:

- [how each one denies external tools](src/afriend/assets/entrypoints/review/references/troubleshooting.md#a-provider-is-policy-blocked-for-external-tools), and how to grant them
- [output schema, effort and token usage](src/afriend/assets/entrypoints/review/references/troubleshooting.md#which-guarantees-a-friend-had)
- [which model a friend reported](src/afriend/assets/entrypoints/review/references/troubleshooting.md#which-model-a-friend-reported)
- [what the sandbox allows, network ports included](src/afriend/assets/entrypoints/review/references/troubleshooting.md#the-sandbox-breaks-a-friend-that-used-to-work)

---

## How it works

![module architecture](https://raw.githubusercontent.com/livingstaccato/afriend/main/docs/architecture/components.png)

A single reviewer produces confident prose; independent reviewers produce
claims that can be compared and corroborated. Every friend gets its **own**
prompt built from its **own** lens, runs in its **own** isolated directory, and
runs in its **own** process group (or Windows Job Object):

| Stage | What happens |
|---|---|
| **Resolve** | Discover ready CLIs on `PATH`, enforce qualification & authority policy, round-robin lenses |
| **Prompt** | Build a per-friend prompt: contract header + lens prose + boundary-framed artifact |
| **Isolate** | Each friend's effective scope selects its isolation directory: repo scope gets a private `git worktree` from one shared snapshot (including untracked files, without touching your working tree), while doc scope gets an artifact-only directory. Adapter read-only controls and, where required, OS confinement (`sandbox-exec` / `bwrap`) are then applied separately — or the friend is refused. Codex uses the outer OS policy as its read-only control because macOS cannot nest its command sandbox inside that policy |
| **Deny authority** | External tools are denied by default. Any adapter that cannot neutralize provider-managed tools, plugins, apps, MCP servers, or built-in browser/computer/web-search tools is `policy-blocked` unless `--allow-external-tools=PROVIDER` opts it in for that run, or a standing grant in the user's own configuration does. OpenCode and Kimi Code are denied by launching them on a private seeded configuration |
| **Stage harnesses** | Digest-pinned workspace assets (Antigravity's `--agent afriend-reviewer` with `--disable-slash-commands` and `--sandbox`; Kimi's reviewer profile) are copied into each isolated workspace; confined friends that need their own settings get private per-run copies, wiped on exit |
| **Dispatch** | Parallel, one thread per friend, each in its own process group / Job Object with `--timeout + 60s` kill grace |
| **Normalize** | Unwrap the CLI's JSON/NDJSON envelope, strip ANSI, recover JSON, validate against the claim schema |
| **Merge** | Exact-merge identical claims (whitespace/case) into aliases, accumulating origins so corroboration survives |
| **Report** | Rank findings, render `report.md`, write `run.json`, `events.jsonl`, and append-only `claims.jsonl` |

<details>
<summary>Visual diagrams: run flow, claim lifecycle, cross-examination states, and gate loop</summary>

### Run flow

![run flow](https://raw.githubusercontent.com/livingstaccato/afriend/main/docs/architecture/run-flow.png)

### Claim lifecycle &amp; corroboration

![claim lifecycle](https://raw.githubusercontent.com/livingstaccato/afriend/main/docs/architecture/claim-lifecycle.png)

### Claim states in cross-examination

![crossexam states](https://raw.githubusercontent.com/livingstaccato/afriend/main/docs/architecture/crossexam-states.png)

### The gate loop

![gate workflow](https://raw.githubusercontent.com/livingstaccato/afriend/main/docs/architecture/gate-workflow.png)

</details>

---

## Lenses & output

A lens is prose injected into a friend's prompt so each reviewer hunts for a
different class of defect:

| Lens | Default scope | Requires failure scenario |
|---|---|---|
| `assumptions` | doc | Yes |
| `security` | repo | Yes |
| `ops` | repo | Yes |
| `testability` | repo | Yes |
| `spec-vs-reality` | repo | Yes |
| `scope` | doc | No — advisory only |

Runs land under `${XDG_STATE_HOME:-~/.local/state}/afriend/runs/` (or `--out`):

```text
<run-dir>/
├── report.md          # ranked findings, corroboration, downgrades
├── run.json           # machine-readable run metadata & outcome
├── events.jsonl       # append-only safe lifecycle events
├── claims.jsonl       # append-only claim, alias, verdict & resolution ledger
├── artifact/          # frozen, hashed copy of the reviewed artifact
└── round-1/
    ├── <friend>.prompt
    ├── <friend>.raw
    ├── <friend>.err
    ├── <friend>.meta
    └── <friend>.sandbox
```

Everything a friend was asked and everything it returned stays on disk for
auditability.

---

## Using afriend inside an agent host

Five skills cover the surface: `review`, `status`, `configure`, `resolve` and
`chat`. Select one directly, for example `/afriend:review` in Claude Code or
`$afriend:review` in Codex, or ask in words: "afriend this plan". Phrases such
as `afriend review` select a skill and are not executable aliases. The
command is `afriend run`.

Before the first review in a task, the host states what it will send, to whom
and in which mode, and waits for you. The host is excluded from its own roster
by default, because it wrote or is about to act on the work under review. It
never grants external tools on your behalf.

[Add the skills to a host](docs/installation-troubleshooting.md#add-the-skills-to-a-host)
once, then `afriend skills update` keeps them on the CLI's version.

---

## Documentation

The [documentation index](docs/README.md) lists everything. Start with:

- [Modes and flags](src/afriend/assets/entrypoints/review/references/modes.md)
- [Chat guide](docs/README.md#local-chat)
- [Installation and platforms](docs/installation-troubleshooting.md)
- [Runtime troubleshooting](src/afriend/assets/entrypoints/review/references/troubleshooting.md)

---

## Development

```bash
make install    # uv sync
make test       # pytest
make quality    # every portable CI gate, wheel checks, and tests
```

CI runs on Linux, macOS (Apple silicon and Intel) and Windows. See
[AGENTS.md](AGENTS.md) for the layout, the gates and the live evals.

---

## License

MIT — see [LICENSE](LICENSE).
