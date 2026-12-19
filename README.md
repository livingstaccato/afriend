![afriend](https://raw.githubusercontent.com/livingstaccato/afriend/main/docs/images/brand/afriend-banner.png)

# afriend

> Hand your spec, plan, or review to agent CLIs — `claude`, `codex`,
> Antigravity (`agy`),
> `opencode`, `pi`, Kimi Code (`kimi`), oh-my-pi (`omp`) — under adversarial lenses, then merge their critiques into one
> ranked findings report.

[![Python](https://img.shields.io/badge/python-3.11%2B-blue)](pyproject.toml)
[![Dependencies](https://img.shields.io/badge/runtime%20deps-none-brightgreen)](pyproject.toml)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Tests](https://img.shields.io/badge/tests-3202-brightgreen)](tests/)

It automates a workflow you may already do by hand: run a review, paste the
findings into a different model, ask whether they hold up, carry the argument
back. Doing that manually means holding a claim ledger in your head. This
keeps the ledger on disk.

---

## 📋 Contents

- [Why more than one model](#-why-more-than-one-model)
- [Install](#-install)
- [Quickstart](#-quickstart)
- [How it works](#-how-it-works)
- [Lenses](#-lenses)
- [What you get back](#-what-you-get-back)
- [What's implemented](#-whats-implemented)
- [Documentation](#-documentation)
- [Development](#-development)

---

## 🎯 Why more than one model

A single reviewer produces confident prose. Several reviewers produce claims
that **can be compared** — and the disagreements are where the real problems
are.

This tool's own design spec was built exactly this way:

| Reviewer | Result |
|---|---|
| `codex` | 17 findings |
| `claude` | 15 findings, plus one marked `unproven` — *"lens leaks attribution"* |
| Antigravity (`agy`) | independently reproduced two of `claude`'s findings, **and** caught a shared-worktree race neither of the other two flagged |

That `unproven` claim was later confirmed and fixed. No single reviewer's pass
would have surfaced all of it — see the [revision history in the design
spec](docs/superpowers/specs/2026-08-22-adversarial-friends-design.md#19-revision-history)
for the full account.

---

## 📦 Install

Requires **Python 3.11+** and at least one agent CLI. Judging modes additionally
require two independent non-host friends. The runner itself is **stdlib-only**
— zero runtime dependencies, on every supported platform including Windows.

Linux and macOS get OS-level filesystem confinement for free (`bwrap` /
`sandbox-exec` — see [How it works](#-how-it-works)). Windows has no
equivalent mechanism, so a friend that doesn't confine itself (`codex`,
`agy`, `opencode`, `pi`, `kimi`) needs an explicit `--allow-unsandboxed-friend` there — the same
fallback a Linux host without `bwrap` installed already uses. `claude`
confines its own writes and needs no flag. Process-tree cleanup on Windows
uses a [Job Object](https://learn.microsoft.com/windows/win32/procthread/job-objects)
instead of a POSIX process group; see `src/afriend/wingroup.py`.

```bash
uv tool install afriend
```

`afriend` is the canonical distribution. `adversarial-friends` and `afriends`
are compatibility/reservation distributions that install the matching
`afriend` release; they add no alternate import or command.

<details>
<summary>Other install methods</summary>

```bash
# From git, for a version that is not yet released
uv tool install git+https://github.com/livingstaccato/afriend

# From a local checkout
git clone https://github.com/livingstaccato/afriend
cd afriend
uv tool install .

# Without installing at all
python -m afriend doctor
```

</details>

Then confirm what's actually available:

```bash
afriend doctor
```

`doctor` reports shared readiness — including `ready`,
`reachable-unconfigured`, `unavailable`, `disabled`, `host-excluded`, and
`policy-blocked` — plus what each friend can genuinely enforce. For Ollama,
reachability alone is insufficient because dispatch also requires a model.

---

## 🚀 Quickstart

In an agent host, select `$afriend:review` for an explicit afriend review of
an artifact. Four focused skills split the surface and each is selected on its
own: `review` (artifact reviews, run scope, resume), `status` (provider
readiness and named-run inspection), `configure` (setup, defaults, profiles,
review-context policy), and `resolve` (claim discovery and resolutions).

Conversational phrases such as `afriend review` and `afriend status` are
routing language, not executable aliases: the stable CLI commands remain
`afriend run`, `afriend status`, and `afriend doctor`.
`afriend resume <run-id>` similarly routes to `afriend run --resume <run-id>`;
it is not a claim resolution and needs no disposition or evidence.

```bash
afriend run docs/my-design.md
```

On the first review request in a host task, `review` presents one compact
preflight before dispatch. It names the applicable standalone-artifact or
composed-context form:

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
review, and change member; it does not collapse a plural change set into an
unnamed latest diff.
Before dispatch, you can cancel, changes only, review only, plan only, or
change the profile or mode.

You can accept it, make a task-only profile or mode choice, change the
task-only roster, or stop. It is shown again only before a requested new loop
iteration. The preflight describes authority; it never grants external tools,
provider enablement, unsafe arguments, or sandbox exceptions. Direct CLI runs
stay non-interactive.

The built-in profiles are `quick` (one `report` fan-out), `balanced`
(`crossexam`), and `thorough` (`loop`). `quick` is the default. Use
`--profile NAME` for one run; an explicit `--mode` wins over the profile's
mode and other explicit safe run flags win over profile values.

### Context-aware host reviews

An explicit supplied artifact is authoritative: a direct `afriend run
<artifact>` remains a standalone review. For a host-assisted chain review,
the host-session resolver considers only host-visible explicit evidence within
its configured session window. It never invents a path, reads CLI session
history, or combines unrelated repositories.

Inspect or change the bounded, user-owned policy with explicit settings:

```bash
afriend context show
afriend context set --sources current-task --automatic-combine --ambiguity ask
```

`current-task` considers explicit evidence in the current host task;
`recent-session` permits the configured host session window. Review context is
enabled and automatic combining is enabled by default. The default ambiguity
policy is `ask`, which presents candidate sources for selection. `newest`
considers same-repository candidates only and announces its selection;
`refuse` requires an explicit source choice. `--enabled`/`--disabled` and
`--automatic-combine`/`--no-automatic-combine` change only this host policy.
The policy does not grant repository, provider, external-tool, or write
authority.

When a plan and/or review plus one repository's change set are unambiguous,
the host supplies the exact evidence to the CLI composer, then preflights the
result before it dispatches friends:

```bash
afriend context compose --repo <root> --out <composite> \
  --plan <plan> --review <review> --worktree-diff --range <base..head>
afriend run <composite> --repo <root>
```

The preflight names the intent, every selected plan, review, and change member,
repository, profile/mode, friends, and any downgrade. Before dispatch, you can
cancel, choose changes only, review only, or plan only, or change the profile
or mode. The composer accepts only explicit paths and change flags; it does
not discover evidence or dispatch a review.

The composer produces a deterministic, content-bound composite with a sidecar
manifest bound to its exact content. Its output is replaceable before run, but
the replacement needs its own valid bound manifest. Unmarked artifacts ignore
adjacent JSON; marked composites require a valid bound manifest. A normal run
then freezes run-owned artifact and manifest copies, so resume verifies those
same frozen run-owned artifact and manifest copies rather than discovering
current session material.

The host is the orchestrator. In Codex, Codex remains the orchestrator and is
included as a friend by default. The report labels it
`host-self-review (advisory)`, `independent=false`: it contributes findings
and advisory verdicts, but cannot satisfy a qualifying-worker admission,
`--require-friends` participation, judging quorum, gate clearance, or loop
convergence. By default, judging modes need two fresh workers from different
provider families; a `report` can be host-only. A task or review profile can
instead select `--qualification-policy distinct-sessions` for two fresh
workers, or `distinct-models` for two fresh workers with different exact
requested models. The latter records provider requests, not proof of the
backend models that answered. A fresh worker from the host provider can be
explicitly selected with `--fresh-host-worker`; it is separate from the
current advisory harness and its host-family correlation remains disclosed.
Non-Codex hosts are excluded by
default. `--include-self` and `--exclude-self` are mutually exclusive
overrides.

Manage persistent user defaults, including a default Ollama model, with:

```bash
afriend providers list
afriend providers enable claude
afriend providers disable opencode
afriend providers set-model ollama qwen3:8b
afriend providers clear-model ollama
```

Set up those defaults with an inspectable no-write preview, then apply only
the exact choices you name:

```bash
afriend init --guided
afriend init --guided --default-profile balanced --enable-provider claude
afriend init --guided --apply --default-profile balanced --enable-provider claude
```

Guided setup reports discovered providers, the Codex advisory-host role when
applicable, built-in profiles, and that external tools remain denied. Plain
`afriend init` remains the direct roster-generation command.

Manage named user profiles separately:

```bash
afriend profiles list
afriend profiles create focused --base quick --timeout 300
afriend profiles set-default focused
```

Profiles can carry only review-safe mode, preset, lenses, friend/timeout
ceilings, and round/iteration ceilings. They cannot select providers, a
friend roster, models, credentials, forwarded environment, external tools,
unsafe arguments, or sandbox exceptions.

For one automatic roster, `--enable-provider NAME` and
`--disable-provider NAME` override those defaults. Disabled providers are not
probed. An explicit `--friend` roster remains authoritative and may name the
host or a disabled provider.

External-tool authority is separate from provider selection. The repeatable
required-value form is `--allow-external-tools=PROVIDER`; the explicit global
grant is `--allow-external-tools=*`. Unknown, duplicate, or mixed `*` plus
provider grants are invalid, and the old valueless form is invalid.
`--unsafe-extra-args` requires the global `*` grant plus
`--i-accept-unsandboxed`. Grants do not change provider defaults and must be
repeated as the same normalized set on resume.

**Stdout** carries one thing — the run directory. Read `report.md` inside it:

```bash
cat "$(afriend run docs/my-design.md --mode report)/report.md"
```

Pick your reviewers and lenses explicitly:

```bash
afriend run spec.md --friend codex:security --friend claude:ops
```

### Model selection provenance

Model selection is resolved in this exact order: invocation `--model` > explicit
`--friend`/roster > provider `set-model` > adapter default > CLI default. A
named model is requested and passed to the provider; it is not verified as the
backend model that answered. When no model is selected, no `--model` is
passed; the exact model is not verified and the record says that provider's
CLI default.

A third `--friend` slot picks a requested model — required for `ollama`, which
has no default:

```bash
afriend run spec.md --friend ollama:security:qwen3:0.6b
```

OpenCode model names are provider-specific strings, so pass one explicitly
when its generic CLI default is not the review you intend:

```bash
afriend run spec.md --friend opencode:security:openai/gpt-5.6-sol \
  --allow-external-tools=opencode
```

Without an explicit OpenCode model, the startup record says `OpenCode CLI default (no --model passed; exact model not verified)`.
Under the default external-tools-denied policy, Codex receives
`--ignore-user-config`; with no `--model`, that selects its built-in default
rather than user configuration, while the exact backend model remains
unverified. An explicit `--allow-external-tools=codex` does not supply
`--ignore-user-config`, so afriend makes no built-in-default claim for that
invocation.

> ⚠️ `--friend` **replaces** discovery rather than adding to it. One
> `--friend` flag means a one-friend roster. A `report` with one friend is
> allowed as a recorded downgrade in `run.json` and `report.md` rather than
> being presented as a full review. `crossexam`, `gate`, and `loop` require at
> least two independent non-host friends; with fewer, they refuse with exit 3
> before a run directory is created.

Runtime depends on the slowest selected friend, document size, and mode.
Progress goes to **stderr**: a line per friend as it finishes, and a heartbeat
naming whatever is still outstanding, so a quiet run is distinguishable from
a hung one. `--no-progress` silences it for a caller that captures both
streams together; reducing `--timeout` turns slow friends into failures rather
than making them faster.

Each run also appends safe lifecycle records to `events.jsonl`: `run_started`,
friend completion/failure, round completion, and `run_finished`. Records carry
only identity, mode/profile, scope, status, round, duration, and next action;
they never copy prompts, raw outputs, diagnostics, credentials, environment,
or authority grants. After the run, inspect it without dispatching anything:

```bash
afriend status <run-id-or-path>
afriend status <run-id-or-path> --watch
afriend status <run-id-or-path> --json
afriend runs list
afriend runs prune --older-than 30                 # preview only
afriend runs prune --older-than 30 --confirm       # explicit deletion
afriend plan <run-id-or-path>                      # writes that run's PLAN.md
```

`--watch` prints only new lifecycle events until the terminal event and treats
an unterminated final event line as still being written. Runs without an event
stream remain inspectable from `run.json`, `claims.jsonl`, and `report.md`.
`status` includes a transcript-safe final triage: canonical finding state and
paths to the report, ledger, and parsed evidence, never captured prompt/raw/
stderr contents. `runs list` retains all audit records by default. `runs prune`
selects only old terminal records and is a preview unless `--confirm` is also
given; it never performs automatic retention cleanup. `plan` writes one
durable, claim-linked `PLAN.md` for a complete terminal run. It is a proposal
for the host to review, not a resolution, code edit, or verification record.

---

## ⚙️ How it works

![module architecture](https://raw.githubusercontent.com/livingstaccato/afriend/main/docs/architecture/components.png)

Every friend gets its **own** prompt built from its **own** lens, runs in its
**own** isolated directory, in its **own** process group (a Job Object on
Windows):

| Stage | What happens |
|---|---|
| 🔍 **Resolve** | Discover agent CLIs on `PATH`, round-robin a lens to each |
| ✍️ **Prompt** | Build a per-friend prompt: shared contract header + that friend's lens prose + the artifact |
| 🔒 **Isolate** | Each friend's effective scope selects its isolation directory: repo scope gets a private `git worktree` from one shared snapshot, while doc scope gets an artifact-only directory. Adapter read-only controls and, where required, OS confinement (`sandbox-exec` / `bwrap`) are then applied separately — or the friend is refused. Codex uses the outer OS policy as its read-only control because macOS cannot nest its command sandbox inside that policy |
| 🛂 **Deny remote authority** | External tools are denied by default. An adapter that cannot neutralize provider-managed tools, plugins, apps, MCP servers, or built-in browser/computer/web-search tools is `policy-blocked` unless `--allow-external-tools=PROVIDER` explicitly opts that provider in for this run |
| 🧰 **Stage harnesses** | Adapter-owned workspace assets are copied into each isolated run workspace. Antigravity receives the controlled `afriend-reviewer` agent selected with `--agent`, `--disable-slash-commands`, and `--sandbox`. It runs under OS confinement: none of those flags were found to restrict it |
| ⚡ **Dispatch** | Parallel, one thread per friend, each in its own process group (a Job Object on Windows) with a kill deadline of `--timeout + 60s` |
| 🧩 **Normalize** | Unwrap the CLI's own JSON envelope, strip ANSI, recover the payload, validate against the claim schema |
| 🔗 **Merge** | Exact-merge identical claims into aliases — accumulating origins so corroboration survives |
| 📄 **Report** | Rank findings, render `report.md`, write the append-only ledger |

The snapshot includes **untracked** files (`git stash create` omits them), and
the working tree is never touched — a friend reviewing your repo can't see a
half-staged index or scribble on your checkout.

There are two supported ways to select review context:

```bash
afriend run docs/plan.md --mode report
afriend run /tmp/reviews/plan.md --repo "$PWD" --mode report
```

The first form selects scope automatically only when the artifact's resolved
final target is inside the invocation repository: it receives a repository
snapshot. An in-repository symlink whose target resolves outside that
repository is doc scope only, and no repository snapshot is minted; a path
outside a Git repository likewise produces a visible doc-scope warning on
stderr before friends start. The second form selects the named repository
explicitly; `--repo` must name that repository's Git worktree root. It is the
deliberate route for an independently frozen external artifact together
with selected repository code. It does not grant new provider, external-tool,
or write authority. Normal untracked, non-ignored files are included in an
automatic snapshot.

Gitignored artifacts are intentionally excluded from automatic Git-blob
binding and fail rather than falling back to a stale `HEAD` version. Use the
explicit `--repo` form when an ignored or outside artifact needs the named
repository's code context.

On Linux, a confined friend uses `bwrap` with the required system paths
read-only. If `/etc/resolv.conf` resolves to a safe regular file elsewhere on
the host, the sandbox exposes that resolver target read-only too. DNS therefore
continues to work without granting general access to the host filesystem.

For a provider that requires OS confinement, make `sandbox-exec` (macOS) or
`bwrap` (Linux) available, or choose a self-confining adapter (currently
`claude`). A read-only mode controls writes, not filesystem reads, and does
not replace OS read confinement. Pi's verified write allowlist, for example,
does not exempt it from its adapter's OS-confinement requirement.
`--allow-unsandboxed-friend` is explicit risk acceptance, not a
normal fix: the affected provider runs without OS confinement and retains
same-user filesystem read access. It never weakens that provider further to
run it — a flag whose only justification was the outer OS policy is dropped
rather than passed — and where the sandbox was itself the write protection,
the run records it as withdrawn instead of asserting it held.

<details>
<summary>Full run flow, step by step</summary>

![run flow](https://raw.githubusercontent.com/livingstaccato/afriend/main/docs/architecture/run-flow.png)

</details>

### Corroboration is the point

Two friends independently reaching the same conclusion is the strongest signal
this tool produces, so deduplication is built to never destroy it:

![claim lifecycle](https://raw.githubusercontent.com/livingstaccato/afriend/main/docs/architecture/claim-lifecycle.png)

Dedup is **deliberately** exact-match — whitespace and case only. Two friends
describing one defect in different words produce two claims, which costs a
round. Guessing at equivalence would corrupt the ledger, which is worse.

### Claim states in cross-examination

Every claim `--mode crossexam` produces ends in one of eight states. Two of
them — `deadlocked` and `settled-upheld` — deliberately need a human, and the
report says so rather than quietly resolving them.

![crossexam states](https://raw.githubusercontent.com/livingstaccato/afriend/main/docs/architecture/crossexam-states.png)

### The gate loop

`--mode gate` is the one that fails a build, and clearing it is a
back-and-forth rather than a single command:

![gate workflow](https://raw.githubusercontent.com/livingstaccato/afriend/main/docs/architecture/gate-workflow.png)

---

## 🔬 Lenses

A lens is prose, not a config string. Its text is injected into that friend's
prompt, so it shapes what the friend actually looks for.

| Lens | Default scope | Requires a failure scenario |
|---|---|---|
| `assumptions` | doc | ✅ |
| `security` | repo | ✅ |
| `ops` | repo | ✅ |
| `testability` | repo | ✅ |
| `spec-vs-reality` | repo | ✅ |
| `scope` | doc | ❌ — advisory only |

`scope` is the one lens that doesn't demand a concrete failure scenario;
"this is more than you need" is a legitimate finding without one. Claims from
it are marked *(advisory)* in the report so they never carry the same weight
as a reproducible defect.

---

## 📂 What you get back

```
<run-dir>/
├── report.md          ← ranked findings, corroboration, downgrades
├── run.json           ← machine-readable: friends, statuses, downgrades
├── events.jsonl       ← append-only safe lifecycle events
├── claims.jsonl       ← append-only ledger: claims, aliases
├── artifact/          ← frozen copy of what was reviewed, hashed
└── round-1/
    ├── <friend>.prompt ← exactly what this friend was asked
    ├── <friend>.raw    ← its unmodified stdout
    ├── <friend>.err    ← its stderr (always present, even when empty)
    ├── <friend>.meta   ← argv, exit code, duration, timeout, orphan status
    └── <friend>.sandbox ← the OS policy it ran under, when one was applied
```

Runs land under `${XDG_STATE_HOME:-~/.local/state}/afriend/runs/`,
or wherever `--out` points.

Everything a friend was asked and everything it said is on disk. When a run
comes back thin, that's what you read — not a guess.

---

## ✅ What's implemented

**All four modes run.**

| Mode | What it does |
|---|---|
| `report` | The default: one critique fan-out. Every friend critiques in parallel; claims merge into one ranked report. |
| `crossexam` | Then friends judge the claims they did not write, blind, for three total rounds by default or until each settles or deadlocks. |
| `gate` | Then every non-advisory claim that did not clear needs an explicit resolution — this is the one that fails a build. |
| `loop` | Repeats for a maximum of five iterations by default, until two consecutive dry rounds surface nothing new. |

```bash
afriend run docs/design.md --mode crossexam
afriend run docs/design.md --mode gate       # exit 1 while anything blocks
afriend resolve <run-id> --list
afriend resolve <run-id> --next
afriend resolve <run-id> --claim c-0001@1 \
    --disposition fixed --evidence src/auth.py:38
```

Disagreement is the output rather than a problem: two judges who still
disagree at `--max-rounds` leave the claim `deadlocked`, and the report
quotes both sides verbatim instead of resolving it by majority.

A resolution is an **attestation**, and the tool says so. It cannot know a
defect is gone — only whether the location you named actually changed since
the run started. A fix that landed outside the reviewed artifact is fine.
`--disposition fixed` requires a verifiably changed location; unchanged or
unverifiable evidence is refused. Use `accepted-risk` when verification is
intentionally unavailable.

Deduplication is judgment the runner declines to fake. `--merge exact`
(the default) merges only identical claims and always finishes unaided;
`--merge orchestrator` stops with exit `10`, writes the claims to
`REQUEST.json`, and waits for you to say which are duplicates:

```bash
afriend run docs/design.md --merge orchestrator   # exit 10, writes REQUEST.json
# ...fill in the merges, save as RESPONSE.json...
afriend run --resume <run-id>                     # round 1 is not re-run
```

Resume verifies the original frozen artifact hash and saved Git snapshot
before dispatch; it never substitutes current files. It uses the saved
repository scope and rejects `--repo`, so a resume cannot replace the original
automatic or explicit selection. Security grants are
also never restored from `run.json`: options such as
`--allow-external-tools=PROVIDER` grants (or the global `=*` grant) must be
repeated as the same normalized set.

Tired of `--friend` flags? `afriend init` writes a roster from what is
actually installed, and `~/.config/afriend/roster.toml` is picked
up automatically. A repo-local roster never is — a cloned repo does not get
to choose who reviews it (§13).

The same halt serves unparseable output (§14.2): repair is a pure
transformation with no model call, so when it fails the runner asks you to
read the raw text rather than discarding whatever the friend found.

**There is no `--max-spend-usd`.** A dollar cap needs per-CLI cost reporting
nobody has captured, and a flag that silently never fires is worse than none
— you would set it and believe you were protected. Use `--max-calls`, which
is derived from your roster and actually enforced.

| Friend | Status |
|---|---|
| `claude` | ✅ ships |
| `codex` | ✅ ships |
| `agy` | ✅ ships |
| `opencode` | ✅ ships — no read-only mode; no separate effort override |
| `pi` | ✅ ships — write allowlist measured to hold, reads behind the OS sandbox like codex/agy; under OS confinement, its state grants include `auth.json`/`models.json` and the managed install/runtime directories, but exclude `settings.json` |
| `kimi` | ✅ ships — Kimi Code CLI; a staged reviewer profile's tool allowlist was measured to block writes, reads stay behind the OS sandbox like codex/agy/pi; `external_tools=uncontrolled` (AGENTS.md and hooks have no per-run off switch); prompt travels in argv, so very large prompts warn about E2BIG |
| `ollama` | ✅ ships — local models over HTTP, no schema/read-only to enforce; needs an explicit model |

Antigravity's controlled reviewer is staged into the run's isolated workspace;
it does not edit global Antigravity configuration. The staged agent and
`--sandbox` are defense in depth, but sandbox does not mean external tools
were denied. Antigravity remains `external_tools=uncontrolled` because its
CLI cannot prove every plugin/MCP integration disabled invocation-locally.
That is an accepted
best-effort limitation: Antigravity is policy-blocked by default, while
`--allow-external-tools=agy` records it as `explicitly-allowed`.

Antigravity is the shipped Google harness, identified as `agy` in CLI and
provider configuration.

Kimi Code is the shipped Moonshot harness, identified as `kimi`. Install the
CLI (`npm install -g @moonshot-ai/kimi-code`, Node 22.19+, or Moonshot's
`curl -fsSL https://code.kimi.com/kimi-code/install.sh | bash`), then log in
with `kimi` → `/login`, or point it at any OpenAI-compatible endpoint in
`~/.kimi-code/config.toml`:

```toml
default_model = "kimi-k3-1-pro"

[providers.verda]
type = "openai"
base_url = "https://inference.verda.com/v1"
api_key = "..."            # or: api_key_env = "VERDA_API_KEY" (then --pass-env VERDA_API_KEY)

[models."kimi-k3-1-pro"]
provider = "verda"
model = "kimi-k3-1-pro"
max_context_size = 262144
```

`--friend kimi:LENS:MODEL` takes a model **alias** from that file, not the
provider's wire id. Like Antigravity and OpenCode it is policy-blocked until
`--allow-external-tools=kimi`. A confined kimi friend never gets your
`~/.kimi-code` (or `KIMI_CODE_HOME`): afriend points `KIMI_CODE_HOME` at a
per-run home seeded with copies of `config.toml`, `local.toml`, `device_id`,
`region.json` and OAuth `credentials/`, so nothing the friend or a
repository's `.mcp.json` server writes reaches the config or tokens your next
`kimi` launch reads. That copy is deleted as soon as the friend exits, even
with `--keep`. An unconfined friend (Windows, `--allow-unsandboxed-friend`)
uses your `KIMI_CODE_HOME` directly. An OAuth token refreshed during a review stays in that
copy, so a provider that rotates refresh tokens may ask you to `/login` again;
API-key providers are unaffected. Confinement covers npm global installs; bun,
yarn and pnpm global layouts, and Node behind an asdf, mise or volta shim, are
not granted yet. afriend never runs `kimi provider list --json`, because that command
prints provider API keys in plain text.

The friend can still read the copied `config.toml` and `credentials/`, as
codex and agy can read their own credentials, and so can a repository's
`.mcp.json` server that kimi starts inside the sandbox: it could use or send
out those keys while the friend runs. Grant `--allow-external-tools=kimi`
only for repositories you trust. Copies also do not stop two OAuth-backed
kimi friends racing one rotating refresh token; an API key avoids that. And kimi has no stdin prompt
path, so the whole prompt, artifact included, is a process argument: other
local accounts can read it through `ps` or `/proc/<pid>/cmdline` while the
friend runs, unless `/proc` is mounted with `hidepid`. Every other shipped
CLI adapter reads its prompt from stdin.

Kimi Code sets no environment marker afriend can detect, so when afriend runs
inside Kimi Code, pass `--host-provider kimi`; otherwise a kimi friend is the
host reviewing its own session and is wrongly counted as independent.

### Exit codes

| Code | Meaning |
|---|---|
| `0` | the run reached terminal states with nothing blocked |
| `1` | a `gate` still has claims needing a resolution, or every dispatched friend failed |
| `2` | usage error — bad flag, unknown CLI, missing artifact |
| `3` | no usable friends found, or a judging mode could not meet its selected qualification policy; refused before a run directory |
| `10` | `--merge orchestrator` is waiting for you to adjudicate merges |
| `11` | a ceiling was hit — including natural `--max-loop-iterations` exhaustion without convergence; the run was truncated, not decided |
| `12` | `--require-friends N` was set and fewer than `N` friends answered |
| `128+N` | aborted by signal N — isolation torn down, friends killed |

A ceiling outranks everything below it, so a CI wrapper can read `11` as
"retry" and `1` as "block" without ambiguity.

---

## 📚 Documentation

| Where | What |
|---|---|
| [docs/](docs/README.md) | Documentation index |
| [review](src/afriend/assets/entrypoints/review/SKILL.md) | The primary entry: start, scope, resume and interpret a review run |
| [status](src/afriend/assets/entrypoints/status/SKILL.md) | Read-only provider and named-run status |
| [configure](src/afriend/assets/entrypoints/configure/SKILL.md) | Explicit provider-default changes |
| [resolve](src/afriend/assets/entrypoints/resolve/SKILL.md) | Named-run claim resolutions |
| [modes](src/afriend/assets/entrypoints/review/references/modes.md) | `report`, `crossexam`, `gate`, and `loop` |
| [release checks](docs/release-process.md) | Exact-commit CI, publication gates and interrupted-upload recovery |
| [architecture/](docs/architecture/README.md) | Diagrams and their sources |
| [design spec](docs/superpowers/specs/2026-08-22-adversarial-friends-design.md) | The full design, including the adversarial review that produced it |

### Using it as a skill or plugin

The skill payload ships **inside the wheel** as package data, and is mirrored
under [`plugins/`](plugins/) for loaders that can't install a Python package:

```bash
# Claude Code
/plugin marketplace add /path/to/afriend/plugins

# Kimi Code (then /reload or /new)
/plugins install /path/to/afriend/plugins/afriend
```

For setup checks and recovery from a missing marketplace file, see
[installation and plugin troubleshooting](docs/installation-troubleshooting.md).

Plugins package capabilities; the afriend plugin provides exactly
four skills: `review`, `status`, `configure`, and `resolve`. Each is selected
on its own -- direct qualified selection is `$afriend:review`,
`$afriend:status`, `$afriend:configure`, or `$afriend:resolve`. `review` is
the primary entry and owns resuming a run. The CLI never runs automatically
by itself. Generic “review this,” “poke holes,” “second opinion,” and
architectural decision requests stay ordinary Codex work.

The package must therefore be installed for the skill to work — `afriend
doctor` is the check. Conversational forms route to stable commands; they are
not executable aliases.

---

## 🛠 Development

```bash
make install    # uv sync
make test       # pytest
make quality    # every portable CI gate, wheel checks, and tests
make diagrams   # re-render docs/architecture/*.puml
```

`make quality` runs every portable CI gate, including wheel construction and
isolated installation. Linux CI additionally installs bubblewrap and requires
the real OS-confinement tests to execute; macOS cannot reproduce that Linux-
specific assertion locally. Use `make act-ci` for the closest local Linux run.

Two gates catch drift that is otherwise silent:

- **`plugin-sync`** — `src/afriend/assets/` is canonical; its
  entrypoints project directly to plugin skills and runtime assets
  (adapters, harnesses, lenses) project beneath `skills/review/`, the skill
  that dispatches reviews. Edit assets, then `make plugin-sync-copy`.
  It owns `plugins/afriend/skills/` and nothing else: the plugin manifests
  are hand-maintained.
- **`version-sync`** — `VERSION` must match the `version` field in every
  plugin manifest.

Three live evals measure what the test suite cannot. Each makes real model
calls on your own logins, so none runs in `make quality` or CI:

```bash
make eval-claude    # which skill Claude Code selects for each activation case
make eval-codex     # the same for Codex, in a container (eval-codex-build, eval-codex-login once)
make eval-friends   # whether friends find the defects a past review of the spec found
```

[plugins/afriend/evals/README.md](plugins/afriend/evals/README.md) covers the
activation evals, and [evals/friends/README.md](evals/friends/README.md) the
friend eval and how to score it.

See [AGENTS.md](AGENTS.md) for repository layout and conventions.

---

## 📄 License

MIT — see [LICENSE](LICENSE).
