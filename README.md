![afriend](https://raw.githubusercontent.com/livingstaccato/afriend/main/docs/images/brand/afriend-banner.png)

# afriend

> Ask agents in open terminals to work together, or send a spec, plan or
> diff to fresh reviewers and have them challenge each other's findings.

[![Python](https://img.shields.io/badge/python-3.11%2B-blue)](pyproject.toml)
[![Dependencies](https://img.shields.io/badge/runtime%20deps-none-brightgreen)](pyproject.toml)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Tests](https://img.shields.io/badge/tests-4741-brightgreen)](tests/)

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
- [Reference & host contracts](#reference--host-contracts)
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

For the full detail, `afriend doctor` reports each provider's effective readiness (`ready`,
`reachable-unconfigured`, `unavailable`, `disabled`, `host-excluded`,
`policy-blocked`) and what controls it can genuinely enforce. `ready` is a
lookup; `afriend doctor --probe` goes further and runs one small test review
through each friend, confined as a real run confines it, so a CLI that cannot
start under the sandbox shows up in seconds rather than a review round later.
The probe makes real model calls on your own logins.

**Upgrading.** The CLI and the skills a host harness loads are installed
separately. After `uv tool upgrade afriend`, bring every host that already has
afriend to the same version from the CLI's own copy:

```bash
afriend skills                    # each host: installed?, version, where it loads from
afriend skills update --dry-run   # every command and file change, none run
afriend skills update             # refresh hosts that already have afriend
```

It never installs into a host that lacks afriend. A host loading from a git
checkout is left alone until you pass `--migrate`. `afriend doctor` and bare
`afriend` print one line when an installed host is behind the CLI.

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

Linux and macOS apply OS-level filesystem confinement (`bwrap` /
`sandbox-exec`). Windows has no equivalent OS sandbox, so adapters that rely on
OS confinement (`codex`, `agy`, `opencode`, `pi`, `kimi`, `omp`) require
`--allow-unsandboxed-friend` there — the same fallback used on Linux without
`bwrap`. `claude` confines its own writes and needs no flag. Process-tree
cleanup on Windows uses a
[Job Object](https://learn.microsoft.com/windows/win32/procthread/job-objects)
(`src/afriend/wingroup.py`). See
[installation and platform notes](docs/installation-troubleshooting.md) for
full details.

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
instead of broadcasting. The room view omits targeted messages. Use
`afriend chat watch --session ID` with your own participating session ID.
Anyone with access to the same OS account can read the local database.

**Watch an independent review.** Add `--run RUN --details` to a
[chat watch](docs/README.md#watch-a-conversation) command for claims and
verdicts alongside the conversation. These cards stay on your screen. For
just the review, use `afriend status RUN --watch --details`.

**Control delivery.** Use manual inbox checks, a short wait or an automatic
listener with a time and message limit. See [delivery options](docs/README.md#automatic-notices)
for Codex, Claude Code, OMP, Antigravity, OpenCode, Kimi and Pi.
[Repair or remove a receiver](docs/installation-troubleshooting.md#chat-receivers)
without clearing the inbox.

**Try it in this checkout.** Run `python3 evals/chat/replay.py` for the
animated recording. Run `make eval-chat` to watch a fresh discussion between
Codex, Claude Code and OMP using your own logins. Replay it with
`python3 evals/chat/replay.py latest.json`. The [idle checks](evals/chat/README.md#check-idle-delivery-on-each-harness)
cover Codex, Claude Code, OMP, Antigravity, OpenCode, Kimi and Pi. To check
a single host, run `python3 evals/chat/notice.py --live agy` with its CLI
name. Live checks use your model logins.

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
disagree at `--max-rounds` leave a claim `deadlocked`, quoting both sides
verbatim. `--disposition fixed` verifies that the named location actually
changed since the run's frozen snapshot; unchanged or unverifiable evidence is
refused (use `accepted-risk` when verification is intentionally unavailable).

---

## Supported friends

| Friend | Transport | OS sandbox | External tools | Output schema | Effort | Token usage | Notes |
|---|---|---|---|---|---|---|---|
| `claude` | exec | self-confines writes | denied by default | enforced | native | reported | Read-unconfined (macOS Keychain); `--tools Read,Grep,Glob` enforces writes. |
| `codex` | exec | `bwrap` / `sandbox-exec` | denied by default | enforced | native | reported | Ephemeral per-run `CODEX_HOME` wiped on exit; outer OS policy provides read-only workdir. |
| `omp` | exec | `bwrap` / `sandbox-exec` | denied by default | enforced | native | reported | oh-my-pi CLI; native `--output-schema`, `--tools read,grep,glob`, `models --json`, ephemeral `PI_CODING_AGENT_DIR`, auto-detected via `OMPCODE`. |
| `pi` | exec | `bwrap` / `sandbox-exec` | denied by default | prompt-only | reported | reported | Write allowlist (`--tools read,grep,find,ls`); OS sandbox guards reads (private copies of `auth.json`/`models.json`, excludes `settings.json`). Effort is checked against the level pi says it ran at. |
| `agy` | exec | `bwrap` / `sandbox-exec` | `uncontrolled` *(opt-in)* | enforced | native | reported | Google Antigravity; staged `afriend-reviewer` harness; needs an external-tools grant (`--allow-external-tools=agy` or a standing grant); auto-detected via `ANTIGRAVITY_CONVERSATION_ID`. |
| `opencode` | exec | `bwrap` / `sandbox-exec` | denied by default (private config) | prompt-only | native, explicit only | reported | No built-in read-only mode; runs on a private seeded `OPENCODE_CONFIG_DIR` with project config disabled; effort is the model variant (`--model provider/model --effort high` sends `provider/model#high`). |
| `kimi` | exec | `bwrap` / `sandbox-exec` | denied by default (private config) | prompt-only | none | reported | Moonshot Kimi Code; staged reviewer + ephemeral `KIMI_CODE_HOME` with hooks stripped and the workspace untrusted; usage read from its session log. |
| `ollama` | HTTP | doc-scope worker | denied | enforced | native, explicit only | reported | Local HTTP endpoint; schema sent as `format`, effort as `think`; requires an explicit model (`--friend ollama:LENS:MODEL` or `providers set-model`). |

**Output schema** `enforced` means the CLI or endpoint constrains the answer to
afriend's JSON schema; `prompt-only` means the schema is only in the prompt, so
the answer can be misshaped. **Effort** `native` goes to the CLI's own control,
which refuses an unknown value; `reported` is checked after the run against the
level the CLI says it ran at; "explicit only" means `--preset` leaves it alone
because the levels depend on the model. `afriend doctor` shows all three, and
each run's `report.md` has an **Output guarantees** table saying what every
friend actually had.

**Reported model.** Beside the model afriend asked for, `report.md`'s friends
table shows the model each CLI named in its own output (`CLI default → reported
gemini-4-neon`), and findings and verdicts are attributed with it
(`omp/security (gemini-4-neon)`). It is what the CLI said, not proof of the
backend model that answered. claude, omp, pi, kimi (from its session log),
ollama and codex (from the session rollout it writes under its per-run
`CODEX_HOME`) name one; opencode and agy print none, shown as `not reported`.

<details>
<summary>Per-provider setup &amp; security notes (Antigravity, OpenCode, Kimi Code, oh-my-pi)</summary>

**Antigravity (`agy`):** Antigravity's controlled reviewer is staged into the
run's isolated workspace; it does not edit global Antigravity configuration.
The staged agent and `--sandbox` are defense in depth, but sandbox does not
mean external tools were denied. Antigravity remains
`external_tools=uncontrolled`. Measured on agy 1.6.1, a print-mode run starts
the MCP servers in the user's `~/.gemini` configuration and in the reviewed
repository's `.agents/` / `.agent/` directories. A confined friend gets
neither: its private home carries no MCP configuration, and the OS sandbox
masks the repository's agent directories (afriend's staged reviewer kept).
But its agent always offers built-in web, browser, image and messaging
tools, and no flag or `--settings` key turns those off. agy is policy-blocked until you grant it, per run with
`--allow-external-tools=agy` or standing with
`afriend providers allow-external-tools agy`; either is recorded as
`explicitly-allowed` with its source. An agy agent's shell is auto-detected as
the host (`ANTIGRAVITY_CONVERSATION_ID`).

**OpenCode (`opencode`):** afriend launches OpenCode on a private
configuration directory (`OPENCODE_CONFIG_DIR`) seeded with only the
provider, model and auth keys of your own config, with
`OPENCODE_DISABLE_PROJECT_CONFIG=1` and `OPENCODE_DISABLE_CLAUDE_CODE=1`, and
without `OPENCODE_CONFIG` / `OPENCODE_CONFIG_CONTENT`. Measured on OpenCode
2.5.1 with canary MCP servers and plugins: none from user or repository
configuration started. That makes its external tools `denied` without a
grant. OpenCode always loads a system-wide config directory (`/etc/opencode`,
macOS `/Library/Application Support/opencode`); the OS sandbox masks it, and
without a sandbox a non-empty one there means OpenCode needs a grant again.
afriend also starts OpenCode's server itself (`opencode serve --stdio`) on a
loopback port it chooses and runs `opencode run --server` against it, under
the same sandbox, so a confined OpenCode is admitted that one port rather than
the kernel's ephemeral range.

**Kimi Code (`kimi`):** Install `@moonshot-ai/kimi-code` (Node 22.19+) and
log in with `kimi` → `/login`, or configure an OpenAI-compatible provider in
`~/.kimi-code/config.toml` (`--friend kimi:LENS:MODEL` takes a `[models.<alias>]`
key from that file). Under OS confinement, `afriend` seeds a per-run
`KIMI_CODE_HOME` copy (`config.toml`, `local.toml`, `device_id`, `region.json`,
`credentials/`) and deletes the entire private root on exit even with `--keep`.
The copy drops `[[hooks]]` from `config.toml`, and the friend runs with
`KIMI_CODE_TRUST_WORKSPACE=0`, so a repository's `.mcp.json` or
`.kimi-code/mcp.json` servers are skipped (measured on Kimi Code 2.5.0). MCP
servers in your own `mcp.json` are not copied. That makes its external tools
`denied` without a grant. Kimi takes
prompts in argv (very large prompts warn about `E2BIG`) and exports no host
environment marker to the commands it runs, so `afriend` finds it among its
parent processes instead (it names itself `kimi-code`; `/proc` on Linux, `ps`
on macOS, not on Windows, where `--host-provider kimi` is still needed). Never paste `kimi provider list --json` (it prints API keys).

**oh-my-pi (`omp`):** Under OS confinement, `afriend` seeds a per-run
`PI_CODING_AGENT_DIR` copy (`agent.db*`, `config.yml`, `models.yml`, excluding
`mcp.json` and `sessions/`) and wipes it on exit even with `--keep`. The login
(`agent.db*`) comes from `$XDG_DATA_HOME/omp` when omp keeps it there. `afriend`
auto-detects `omp` sessions via `OMPCODE` (ahead of `omp`'s compatibility
`CLAUDECODE` marker), so `omp` is excluded as the host while `claude` remains
available as an independent reviewer.

</details>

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
| **Stage harnesses** | Digest-pinned workspace assets (Antigravity's `--agent afriend-reviewer` with `--disable-slash-commands` and `--sandbox`; Kimi's reviewer profile) are copied into each isolated workspace; confined Codex, Kimi, and `omp` get ephemeral per-run homes wiped on exit |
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

## Reference & host contracts

<details>
<summary>Using afriend inside an agent host (skills, preflight &amp; composed context)</summary>

In an agent host, select the review skill for an explicit review:
`/afriend:review` in Claude Code, `$afriend:review` in Codex, or the host's
own skill selector elsewhere (OpenCode, oh-my-pi, Kimi Code, Antigravity). Five focused
skills split the surface: `review` (artifact reviews, scope, resume), `status`
(read-only readiness and run inspection), `configure` (setup, provider
defaults, profiles, review-context policy), `resolve` (claim discovery and
resolutions), and `chat` (messaging, handoffs, and peer critiques).

Conversational phrases such as `afriend review` and `afriend status` route to
skills and are not executable aliases: the CLI commands remain `afriend run`,
`afriend status`, and `afriend doctor`. `afriend resume <run-id>` routes to
`afriend run --resume <run-id>` and needs no disposition or evidence.

On the first review request in a host task, `review` presents one compact
preflight before dispatch:

> Standalone artifact: about to start afriend to review `<artifact>` in
> `<mode>` mode with `<profile>`. Scope:
> `<repository snapshot|document only>`.
>
> Composed context: about to start afriend to `<intent>` with plan
> `<plan|none>`, review `<review|none>`, and changes `<every selected member>`
> in repository `<root>`. Profile/mode: `<profile>/<mode>`.
>
> Friends: `<name, provider, lens, role>`; downgrade: `<none|reason>`;
> external tools: `<denied|explicit grant>`. You can cancel, changes only,
> review only, plan only, or change the profile or mode before dispatch.

For composed context, the preflight names the intent and every selected plan,
review, and change member. Before dispatch, you can cancel, changes only,
review only, plan only, or change the profile or mode. The preflight is
descriptive — it never grants external tools, provider enablement, unsafe
arguments, or sandbox exceptions. Direct CLI runs stay non-interactive.

The built-in profiles are `quick` (`report`), `balanced` (`crossexam`), and
`thorough` (`loop`). `quick` is the default. Profiles carry only review-safe
settings (mode, preset, lenses, friend/timeout/round/iteration ceilings) — never
providers, models, credentials, forwarded env, external tools, unsafe args, or
sandbox exceptions.

**Context-aware host reviews:** An explicit supplied artifact is authoritative.
For host-assisted chain reviews, the host-session resolver considers only
host-visible explicit evidence within its configured session window — it never
invents a path, reads CLI session history, or combines unrelated repositories:

```bash
afriend context show
afriend context set --sources current-task --automatic-combine --ambiguity ask
afriend context compose --repo <root> --out <composite> \
  --plan <plan> --review <review> --worktree-diff --range <base..head>
afriend run <composite> --repo <root>
```

Review context and automatic combining are enabled by default; ambiguity
defaults to `ask` (`newest` picks same-repository candidates and announces it;
`refuse` requires an explicit source choice). This policy does not grant
repository, provider, external-tool, or write authority. The composer produces
a deterministic, content-bound composite plus sidecar manifest. It is
replaceable before run with another valid bound manifest; unmarked artifacts
ignore adjacent JSON, while marked composites require a valid bound manifest.
Once started, a run freezes run-owned artifact and manifest copies, and resume
verifies those frozen run-owned artifact and manifest copies.

**Host roles & qualification:** The host -- whichever harness runs afriend --
is the orchestrator, and one rule covers every host: it is excluded from its
own roster by default. `--include-self` adds it labeled `host-self-review
(advisory)`, `independent=false`: it contributes findings and advisory
verdicts but cannot satisfy qualifying-worker admission, `--require-friends`,
judging quorum, gate clearance, or loop convergence. `--exclude-self` keeps
strict exclusion, and `--fresh-host-worker` marks an explicit separate worker
of the host's provider. When the host's provider is the only one ready,
`report` runs one fresh worker of it as a recorded `host-only fallback:`
downgrade, and judging modes refuse with exit 3, naming the ways out. Judging modes default to `--qualification-policy
cross-provider` (two independent non-host friends from distinct provider
families), with explicit alternatives `distinct-sessions` and
`distinct-models`.

**Installing the plugin:** The skill payload ships inside the Python wheel,
manifests included, and is mirrored under [`plugins/`](plugins/) for host
loaders. `afriend skills update` writes the installed CLI's copy to
`$XDG_DATA_HOME/afriend/plugins/current` (default
`~/.local/share/afriend/plugins/current`); the first install into a host is
yours to make, from there or from a checkout:

```bash
# Claude Code
claude plugin marketplace add ~/.local/share/afriend/plugins/current
claude plugin install afriend@afriend

# Codex
codex plugin marketplace add ~/.local/share/afriend/plugins/current
codex plugin add afriend@afriend

# Kimi Code (then /reload or /new)
/plugins install ~/.local/share/afriend/plugins/current/afriend
```

Run `afriend skills update` once first so that directory exists. After that,
`afriend skills update` keeps each of these hosts on the CLI's version: it
updates through `claude plugin` and `codex plugin`, replaces Kimi Code's
managed copy, and refreshes afriend's skill folders for OpenCode
(`~/.config/opencode/skills`), pi (`~/.pi/agent/skills`) and omp
(`~/.omp/agent/skills`), linking each to `current` or replacing a copy with a
fresh one. A chat-only installation stays chat-only.
Run `afriend chat setup --install` to refresh standalone receivers.
Both commands report the outcome for each host. Add `--json` for scripts.

See [installation and plugin troubleshooting](docs/installation-troubleshooting.md)
for marketplace verification and recovery.

</details>

<details>
<summary>Model selection provenance &amp; external-tool authority</summary>

Model selection resolves in exact precedence order: invocation `--model` >
explicit `--friend`/roster > provider `set-model` > adapter default > CLI
default. A named model is requested and passed to the provider; it is not
verified as the backend model that answered. When no model is selected, no
`--model` is passed; the exact model is not verified and the record names that
provider's CLI default.

```bash
afriend run spec.md --friend opencode:security:openai/gpt-5.6-sol
```

Without an explicit OpenCode model, the startup record says
`OpenCode CLI default (no --model passed; exact model not verified)`. Under the
default external-tools-denied policy, Codex receives `--ignore-user-config` (so
with no `--model`, it selects its built-in default rather than user config); an
explicit `--allow-external-tools=codex` does not supply `--ignore-user-config`,
so no built-in-default claim is made.

**Provider enablement & authority:** For automatic discovery,
`--enable-provider NAME` and `--disable-provider NAME` override saved defaults
for one run. Disabled providers are not probed. External-tool authority is
separate: pass repeatable `--allow-external-tools=PROVIDER` or explicit global
`--allow-external-tools=*` (unknown, duplicate, or mixed `*` plus provider grants, and valueless grants,
are invalid). `--unsafe-extra-args` requires global `*` plus
`--i-accept-unsandboxed`. Run-flag grants do not change provider defaults and
must be repeated as the same normalized set on `--resume`.

A grant can also be standing, from your own configuration only:
`afriend providers allow-external-tools NAME` (undo with
`deny-external-tools NAME`), or `allow_external_tools = ["NAME"]` in a review
profile you select (`afriend profiles create trusted --allow-external-tools
agy --base quick`), so a trusted profile grants while the default does not. Nothing in the
reviewed repository can grant one, `*` is a run flag only, and the host agent
never grants external tools on your behalf. `afriend doctor` and `afriend
providers list` show each provider's effective grant and where it came from;
run.json (`external_tool_grant_sources`) and report.md record it per run.

</details>

<details>
<summary>Repository scope, OS confinement, orchestrator merge &amp; exit codes</summary>

**Repository scope:**

```bash
afriend run docs/plan.md --mode report
afriend run /tmp/reviews/plan.md --repo "$PWD" --mode report
```

The first form creates a repository snapshot automatically only when the
artifact's resolved target lies inside the invocation repository (a path
outside a Git repository or an out-of-repo symlink stays doc scope with a
visible doc-scope warning on stderr; gitignored artifacts refuse automatic binding rather than falling back
to stale `HEAD`). The second form binds an independently frozen external
artifact with an explicit Git worktree root via `--repo` without granting new
provider, external-tool, or write authority. Resume uses the saved repository
scope and rejects `--repo`.

**Confinement & DNS:** A read-only mode controls writes, not filesystem reads,
and does not replace OS read confinement. On Linux, `bwrap` exposes a safe
`/etc/resolv.conf` resolver target read-only when it resolves outside `/etc`,
preserving DNS without widening host reads. `--allow-unsandboxed-friend` is
explicit risk acceptance when no OS sandbox exists; it drops any flag justified
only by the outer OS policy and records withdrawn write protection honestly.

**Merge adjudication & resume:** `--merge exact` (default) merges identical
claims unaided. `--merge orchestrator` halts with exit `10`, writes
`REQUEST.json`, and waits for `RESPONSE.json` before `afriend run --resume
<run-id>` continues without re-running round 1. The same halt handles
unparseable friend output. `afriend init` writes `~/.config/afriend/roster.toml`
(repo-local rosters are never auto-loaded).

**Lifecycle & retention:** `events.jsonl` records safe lifecycle events
(`run_started`, per-friend completion/failure, round completion, `run_finished`)
without prompts, raw output, credentials, or grants. `status` surfaces
transcript-safe triage; `runs list` retains all runs; `runs prune` previews
terminal runs unless `--confirm` is passed; `plan` writes a claim-linked
`PLAN.md` proposal.

**Exit codes** (there is no `--max-spend-usd`; use `--max-tokens` or `--max-calls`):

| Code | Meaning |
|---|---|
| `0` | Terminal states reached with nothing blocked |
| `1` | `gate` has blocking claims, or the run is incomplete: every dispatched friend failed, a friend's login failed, or a judging run left claims undecided |
| `2` | Usage or validation error |
| `3` | No usable friends found, or judging qualification policy not met (refused before a run directory) |
| `10` | `--merge orchestrator` halted waiting for `RESPONSE.json` |
| `11` | Ceiling reached (`--max-calls`, `--max-wall-clock`, `--max-tokens`, `--max-loop-iterations`); cannot be resumed, so start a new run with a higher value |
| `12` | `--require-friends N` quorum not met |
| `128+N` | Aborted by signal `N` (isolation torn down, child trees reaped); cannot be resumed, so run the review again |

</details>

---

## Documentation

| Document | What it covers |
|---|---|
| [docs/](docs/README.md) | Full documentation index |
| [review skill](src/afriend/assets/entrypoints/review/SKILL.md) | Primary host entry: start, scope, preflight, and resume reviews |
| [chat skill](src/afriend/assets/entrypoints/chat/SKILL.md) | Exchange selected content with open sessions and collect advisory critiques |
| [status](src/afriend/assets/entrypoints/status/SKILL.md) · [configure](src/afriend/assets/entrypoints/configure/SKILL.md) · [resolve](src/afriend/assets/entrypoints/resolve/SKILL.md) | Focused host skills for readiness, defaults/profiles, and claim resolutions |
| [modes & flags](src/afriend/assets/entrypoints/review/references/modes.md) | `report`, `crossexam`, `gate`, `loop`, ceilings, and exit codes |
| [ledger](src/afriend/assets/entrypoints/review/references/ledger.md) | Reading `claims.jsonl` records directly |
| [troubleshooting](src/afriend/assets/entrypoints/review/references/troubleshooting.md) | Provider quirks, model listing, timeouts, and sandbox errors |
| [installation & platforms](docs/installation-troubleshooting.md) | CLI/plugin setup, marketplace recovery, and Windows notes |
| [architecture](docs/architecture/README.md) | Seven diagrams covering chat, reviews and skill selection |
| [release process](docs/release-process.md) | Exact-commit CI gates, OIDC publishing, and upload recovery |

---

## Development

```bash
make install    # uv sync
make test       # pytest
make quality    # every portable CI gate, wheel checks, and tests
make diagrams   # re-render docs/architecture/*.puml
```

CI runs on **Linux** (Python 3.11–3.13 + real `bwrap` confinement + mutation
probe), **macOS** (`macos-26` arm64 and `macos-26-intel`, real `sandbox-exec`, its containment
tests required to run), and **Windows**
(`windows-2025` + native CLI startup matrix). Use `make act-ci` for the
closest local Linux CI run.

Key repository gates:

- **`max-loc`** — enforces a 650-SLOC file cap (`src/`, `scripts/`, `ci/`) and
  a ratcheted 150-SLOC per-function cap in `src/`.
- **`plugin-sync`** — `src/afriend/assets/` is canonical and projects into
  `plugins/afriend/skills/`. Edit `assets/`, then run `make plugin-sync-copy`.
- **`version-sync`** — `VERSION` must match every plugin manifest.

Manual live evals (real model calls, not run in CI):

```bash
make eval-claude    # Claude Code skill activation eval
make eval-codex     # Codex skill activation eval (containerized)
make eval-friends   # End-to-end defect-finding eval
make eval-chat      # Codex, Claude Code and OMP
make eval-chat-idle # Individual delivery checks for all seven chat hosts
```

See [evals/skill-selection/README.md](evals/skill-selection/README.md),
[evals/friends/README.md](evals/friends/README.md),
[evals/chat/README.md](evals/chat/README.md), and [AGENTS.md](AGENTS.md).

---

## License

MIT — see [LICENSE](LICENSE).
