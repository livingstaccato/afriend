# Modes

| Mode | Status | What it does |
|---|---|---|
| `report` | **implemented** | One round. Every friend critiques in parallel; claims are merged (exact-match only) and ranked by severity in `report.md`. |
| `crossexam` | **implemented** | `report`, then friends judge each other's claims across rounds until every claim settles, deadlocks, or a ceiling is hit. |
| `gate` | **implemented** | Cross-examination, then every surviving non-advisory claim needs an explicit resolution before the gate clears. |
| `loop` | **implemented** | Cross-examination, repeated until two consecutive rounds surface nothing new. |

The effective default profile is `quick`, which selects `report`. `balanced`
selects `crossexam`; `thorough` selects `loop`. Use `afriend run <artifact>
--profile NAME` for a per-run choice. An explicit `--mode` wins over a
profile's mode; explicit safe run flags win over profile settings. In other
words, `report` is the default effective mode for a new installation.

## Minimum roster

A `report` with one friend is allowed as a recorded downgrade in `run.json`
and `report.md`; it is one review, not a cross-examination. Every host
(Claude Code, Codex, OpenCode, oh-my-pi, Kimi Code, Antigravity, ...) is
excluded from its own roster by default. `--include-self` adds it as an
advisory friend: its row is `host-self-review (advisory)` and
`independent=false`, its findings remain visible, and its verdicts cannot
settle claims. When the host's own provider is the only one ready, `report`
runs one fresh worker of that provider instead of stopping, and records a
`host-only fallback:` downgrade naming why.

`crossexam`, `gate`, and `loop` default to two fresh workers from different
provider families. A task or review profile can explicitly choose
`--qualification-policy distinct-sessions` for two fresh workers, or
`distinct-models` for two fresh workers that requested different exact model
identifiers. The latter records model requests, not proof of the backend model
that answered. With an unsatisfied policy, judging refuses with exit 3 before
a run directory is created. The current host harness cannot satisfy admission,
`--require-friends` participation, judging quorum, gate clearance, or loop
convergence. A separately launched host-provider worker can be made a fresh
worker only with explicit `--fresh-host-worker`, and its host-family
correlation remains disclosed. On a host-only machine the refusal names
the ways out for that host: another provider, two fresh host workers under
`--qualification-policy distinct-sessions`, or `--mode report`. This preflight rule prevents an advisory or
single-reviewer judging run from leaving artifacts that look resumable or
authoritative.

## Cross-examination

This is the mode the project exists for: it automates the manual loop of
handing one reviewer's findings to another and carrying the argument back.

Round 1 is a critique round, identical to `report`. From round 2 on, every
friend receives the still-contested claims **it did not write** and returns
one verdict each — `upheld`, `refuted`, `amended`, `unproven`, or
`out-of-scope`.

```bash
afriend run docs/design.md --mode crossexam
afriend run docs/design.md --mode crossexam --max-rounds 4
```

A few properties worth knowing before you read a report:

**A claim's author never judges it.** Judges are the roster minus everything
in the claim's `origin`, and a claim that two friends both raised is judged
by neither. With a small roster this can leave a claim with no judges at
all; that shows up as `unproven`, not as a quiet pass.

**Claims reach judges blind.** A judge is not told who wrote what — not the
friend, and not the lens either, since a round-robin lens assignment
identifies the author just as surely. `--attributed` turns this off if you
want to compare.

**Disagreement is the output, not a failure.** Two judges who disagree leave
the claim `contested`, and still disagreeing at `--max-rounds` leaves it
`deadlocked`. Neither is resolved by majority or by the tool's preference:
the report quotes both sides as written and leaves the call to you.

**A judge that could not check the evidence settles nothing.** A verdict
carrying `evidence_assessment: unverifiable` is downgraded to `unproven`
before anything counts it, so a claim can never be dismissed on the strength
of nobody having looked.

**Amendments create a new claim version.** If judges unanimously amend
`c-0007@1`, the original becomes `superseded` and `c-0007@2` carries the
rewrite into the next round — judged by neither the original author nor the
amenders.

### Claim states

| State | Meaning | Terminal |
|---|---|---|
| `settled-upheld` | Judges unanimously agreed the claim stands | yes |
| `settled-refuted` | Judges unanimously refuted it | yes |
| `superseded` | Amended; a successor claim carries it on | yes |
| `contested` | Judges disagreed; rounds remain | no |
| `deadlocked` | Still contested at `--max-rounds` | yes |
| `unproven` | Below quorum, or no judge could verify it | no |
| `incomplete` | Below quorum because a required judge never reported, including a sandbox access failure | no |
| `discarded` | `unproven` twice running with an unchanged verdict set from working judges | yes |

A raw, adapter-declared sandbox denial means **not assessed — judge access failure**.
It leaves the affected claim `incomplete`, blocks a gate, and says
nothing about the claim's merit. `discarded` is only possible after working judges repeatedly had access to the evidence.

### Ceilings

| Flag | Default |
|---|---|
| `--max-rounds` | `3` (three total rounds, including the critique round) |
| `--max-calls` | derived: `ceil(friends × max-rounds × iterations × 1.5)` |
| `--max-wall-clock` | `7200` (seconds) |
| `--max-loop-iterations` | `5` (`loop` only; a maximum of five iterations) |
| `--max-tokens` | none, unless a profile or user configuration sets one |

`--max-calls` is derived from your roster rather than fixed, so adding a
friend does not make the default configuration trip its own ceiling. Hitting
any ceiling is `budget-exhausted`: the run stops, says so in the report, and
exits `11` — it has neither converged nor cleared anything.

### Token budget

`--max-tokens N` is a dispatch cutoff, not a hard cap. A CLI reports its
usage only when it finishes, so a call in flight cannot be stopped by the
budget (`--timeout` stays the backstop for a runaway friend), and a round's
calls run concurrently: actual spend can exceed `N`. Before each round the run
adds the tokens spent so far to that round's estimate, and does not start a
round that would take it past `N`. After the last round it compares what was
actually spent with `N`, so a run whose calls together spent more than `N`
stops too, even when no further round would have run. Either way the run
stops with exit `11`, `stop_reason` and `ceiling_hit` `max-tokens`, and the
downgrade names the spend (and, before a round, the estimate). That stop is
final: `afriend run --resume`
accepts only a run halted for the orchestrator, so a run stopped by its token
budget cannot be resumed at any budget. To review further, start a new run
with a higher `--max-tokens`, or with none; the stop message, the
`run_finished` event and `afriend status` give `retry` as the next action and
say so. A run halted for the orchestrator does resume, and keeps the budget it
started with and counts the tokens the halted process already spent.

The estimate for each friend is, first that applies: for a critique round, the
history estimate the startup roster prints (the median of that friend's past
round-1 runs); that friend's own tokens per call so far in this run; this
run's tokens per call so far. With none of them — the first round of a run on
a machine with no history — the round is not refused, and `run.json` and the
report record that the check had no estimate.

The budget comes from, in order: `--max-tokens`, the profile's `max_tokens`
(`afriend profiles create NAME --max-tokens N`), then user configuration
(`afriend providers set-run-max-tokens N`). `afriend providers set-max-tokens
NAME N` also sets a per-run cutoff for provider `NAME`, one total shared by
all of its friends: once their tokens together reach `N`, no new call goes to
that provider's friends this run, and each skip is a recorded downgrade naming
the provider and its total. Calls already running finish, and a round's calls
are checked only before it starts, so actual spend can exceed `N`. A resume counts the tokens its
friends spent before it. `run.json`'s `token_budget.providers` holds each
capped provider's actual `spent` beside its `cap`, `capped`, and
`overshoot` (tokens spent past the cap, 0 when under it); report.md names any
overshoot. Both live in user configuration only, never in the
reviewed repository. `afriend doctor`, the bare `afriend` home screen,
`run.json` (`token_budget`) and `report.md` show the effective budget.

Tokens, not money: afriend has no pricing data. A friend whose CLI reports no
usage, or only part of it (kimi, some opencode runs), counts what it did
report; the spent total is then labelled as an estimate.

## Gate

`gate` is cross-examination plus one rule: every non-advisory claim that did
not clear on its own needs an explicit resolution. Only `settled-refuted`
clears unaided. `settled-upheld` does not, because the judges agreeing a
defect is real is the opposite of a pass; `discarded` does not, because two
rounds of judges unable to verify the evidence is nobody having looked.
`superseded` is exempt: its successor carries the question.

```bash
afriend run docs/design.md --mode gate
# exit 1: gate blocked -- 2 claim(s) need a resolution: c-0001@1, c-0004@1
```

Resolve each one, and the gate re-evaluates as you go:

```bash
afriend resolve <run-id> --claim c-0001@1 \
    --disposition fixed --evidence src/auth.py:38
# c-0001@1 fixed (location-changed)
# afriend: gate blocked -- 1 claim(s) still need a resolution: c-0004@1

afriend resolve <run-id> --claim c-0004@1 \
    --disposition accepted-risk --evidence docs/design.md:12
# gate clear
```

`--disposition` is `fixed`, `rejected`, or `accepted-risk`. Advisory claims
never appear here: their lens deliberately does not demand a failure
scenario, and gating on "this is more than you need" would silence it.

### What a resolution actually proves

**Less than it looks like, and the tool says so.** A resolution is an
attestation. The runner cannot know a defect is gone; it can only check
whether the location your `--evidence` names has changed since the run
started, and it reports which of three things it found:

| `verified` | Meaning |
|---|---|
| `location-changed` | The named location differs from the run's snapshot |
| `location-unchanged` | It does not |
| `unverifiable` | The runner could not reconstruct that location at all |

Three consequences worth knowing:

* **A fix that landed somewhere else is fine.** A valid fix for a claim about
  `docs/design.md` frequently lands in `src/auth.py`. Name the location that
  actually changed; requiring the reviewed artifact to change would force
  dummy edits to clear a gate.
* **`unverifiable` can record `rejected` or `accepted-risk`.** You are told
  the runner checked nothing, so silence is never mistaken for confirmation.
* **`fixed` requires `location-changed`.** Unchanged evidence contradicts the
  attestation, and unverifiable evidence cannot support it. Name the changed
  location, or use `accepted-risk` when verification is intentionally
  unavailable.

`--evidence` must name a location. Prose alone leaves nothing to check, and
recording it would make every resolution look equally well-supported.

## Loop

`loop` repeats the whole cross-examination and stops when two consecutive dry
rounds surface nothing new *and* every non-advisory claim is terminal.

```bash
afriend run docs/design.md --mode loop --max-loop-iterations 5
```

**The runner never edits your artifact.** So a loop buys two things:
convergence detection — evidence that the roster keeps finding the same
things and nothing more, which is the difference between "one round found 3
issues" and "three rounds keep finding those same 3 issues" — and picking up
a revision if something outside the run makes one between iterations.

Each iteration owns its own block of round numbers, so `round-1/` and
`round-4/` are iteration 1 and 2 rather than one overwriting the other. The
call budget is a whole-run total, not per iteration.

## Merge adjudication

Deduplication is judgment, and the runner does not pretend to have it.

**`--merge exact` (the default)** merges two claims only when their text and
location match exactly, ignoring whitespace and case. It under-merges on
purpose: guessing at equivalence corrupts termination arithmetic, and an
unmerged duplicate costs a round while a wrong merge silently deletes a
finding. This is what lets a run always finish unaided.

**`--merge orchestrator`** hands the judgment out. The runner stops after the
critique round, writes the claims to `round-1/REQUEST.json`, and exits `10`:

```bash
afriend run docs/design.md --mode crossexam --merge orchestrator
# afriend: waiting for merge adjudication. Fill in .../round-1/REQUEST.json,
#   save it as RESPONSE.json beside it, then run:
#     afriend run --resume run-20260824T081009-8e820bb6 --out ...
```

`REQUEST.json` ships an empty `merges` array to fill in — edit it and save as
`RESPONSE.json`:

```json
{"version": 1,
 "merges": [{"canonical": "c-0001@1", "duplicate": "c-0004@1",
             "rationale": "same missing guard, different wording"}]}
```

Then resume. **The resuming command line carries no other non-authority
configuration flags** — mode, ceilings, roster and artifact all come from the
run directory, because the same response has to produce the same run:

```bash
afriend run --resume <run-id>
# If and only if the halted invocation granted external tools on its command line:
afriend run --resume <run-id> --allow-external-tools=agy
```

The saved snapshot is immutable input identity, not a hint. Resume verifies
the frozen artifact hash and, for repository runs, the saved commit, tree, and
repository-relative artifact blob; it refuses a missing or mismatched snapshot
rather than reviewing current files. Invocation-local authority is the
exception to restored configuration.
`--allow-external-tools=PROVIDER`, unsandboxed execution, extra arguments,
and passed environment variables are the exceptions. These authority grants
must be repeated exactly on the current command line. For example, repeat
`--allow-external-tools=agy` only when the halted invocation recorded that
grant; omitting it, changing the provider set, or newly adding it is refused.

Round 1 is not re-run. Its claims are read back from the ledger, so the
adjudication applies to the ids you were actually shown.

A judging round that was interrupted after some judges answered is not
re-dispatched for those judges either. Their verdicts are rebuilt from each
judge's captured raw output (`round-N/<friend>.raw`) through the same parsing,
salvage and screening a live round applies, so the resumed run records the
same downgrades a live round would have. The saved parsed batch is only
checked against that rebuild, never counted on its own word. A judge whose raw
output no longer parses, or whose saved batch disagrees with the rebuild, is
counted as a failed judge for that round, with a downgrade naming it.

A response is checked before anything is written: an unknown claim id, a
claim merged into itself, a chain (`A→B` and `B→C`), or the same duplicate
named twice are all refused. Each would corrupt the alias graph in a way you
would only notice much later, while wondering where a finding went.

Corroboration survives an adjudicated merge — the merged-away claim's origin
joins its canonical, so `*(corroborated by 2 friends)*` still appears. That
matters most here: these are merges of *differently worded* claims, which is
exactly where independent agreement is the strongest evidence.

`--merge orchestrator` works with `--mode loop` too, and it halts once per
iteration: each one asks for its own adjudication, and the resume re-enters
the iteration it stopped in carrying what earlier iterations already decided.
A five-iteration loop therefore wants five responses, which is the honest
cost of asking a human to adjudicate every merge.

## Choosing friends without repeating flags

`--friend cli:lens` on every invocation gets old. A roster file is the same
thing, checked in:

```toml
# ~/.config/afriend/roster.toml
[[friend]]
name = "codex-ops"
cli  = "codex"
lens = "ops"

[[friend]]
name = "claude-security"
cli    = "claude"
lens   = "security"
effort = "high"        # optional; also model, scope, timeout
```

`afriend init` writes one from what is actually installed, with the caveats
for each CLI as comments. It asks nothing and refuses to overwrite without
`--force` — it is a file you are meant to edit.

**Where a roster may come from is a security question.** A cloned
repository is hostile input, and a roster decides who reviews your code:

| Location | Picked up automatically? |
|---|---|
| `~/.config/afriend/roster.toml` | **Yes** — your own machine-wide config |
| Anywhere named with `--roster FILE` | Yes — naming it is your explicit act |
| Repo-local `.afriend/` | **Never** |

A roster supplies *values only*, for `name`, `cli`, `lens`, `model`,
`effort`, `scope` and `timeout`. There is no mechanism for a file to inject a
flag; `--unsafe-extra-args` exists only on the command line.

### Effort presets

| Preset | Behaviour |
|---|---|
| `inherit` **(default)** | Emit no model or effort flags at all |
| `thorough` **(default for `gate`)** | Maximum *available* effort per friend |
| `cheap` | Lowest available effort |

`inherit` is the default because each CLI already carries an effort its owner
chose deliberately; overriding silently produces surprise behaviour and
surprise cost.

`thorough` is uneven by construction — claude, omp and pi reach `max`, codex
`xhigh`, agy stops at `high`, kimi has no effort control at all — which is
why the report states the effort each friend actually received. Otherwise a
weak critique from a friend that topped out low reads as a signal about the
artifact when it is a signal about the flag matrix.

**Presets leave OpenCode and Ollama alone.** Their effort levels depend on the
model: OpenCode takes effort as a model variant (`provider/model#variant`) and
each model has its own list; Ollama refuses any thinking level for a model
without thinking. Give them an explicit `--effort` (OpenCode also needs an
explicit `--model`). Pi accepts any `--thinking` value with a warning, so the
report checks the level pi says it ran at: `verified`, or `mismatch: asked X,
ran at Y` when pi's model catalog clamped it (a model it lists with no
thinking runs at `off`).

Precedence, strongest last: adapter default → `--preset` → roster entry →
`--friend`. Each layer fills only what the one above left unset, so you can
keep a roster and still override a single run from the command line.

### Per-round cost controls

Critique and judging are different jobs, and one effort level for both pays
for the wrong one. Two settings split them, each declared per provider in its
adapter's `[rounds]` table and overridable per run (flag or profile field):

- **`judging_effort`** is the effort a judging round runs at. An adapter
  default applies only to a friend that inherits its effort; a level chosen by
  a roster, `--effort` or `--preset` wins. `--judging-effort LEVEL` applies to
  every judge whose provider has that level (others keep their own, with a
  note), and `--judging-effort inherit` switches an adapter default off. Only
  the dispatched flag changes: a judge's ledger identity stays the one its
  claims were written under, and its round row records the effort it ran at.
- **`critique_tool_budget`** adds one sentence to the critique prompt asking
  the friend to answer after that many tool calls. No provider CLI afriend
  drives exposes a turn or tool-call cap (pi 1.4.0 has none), so this is
  guidance, not enforcement; each round row's `turns` shows whether it held.
  Judging rounds get no budget. `--critique-tool-budget 0` switches an
  adapter default off.

**Shipped defaults.** Neither control is on by default, so reviews stay
thorough. Opt in per run (`--critique-tool-budget 8`, `--judging-effort low`)
or save either in a profile (`afriend profiles`); an adapter's `[rounds]` table
can also set a provider default.
Both were measured on 2026-12-20 with pi 1.4.0 on Verda, a two-friend pi roster
(`verda/kimi-k3-1-pro` under spec-vs-reality, `verda/glm-5-4` under security).
The adoption rule was: recall may drop by at most one of the friend eval's 21
findings, and tokens must drop by at least 20%.

The friend eval (`make eval-friends` artifact, crossexam, scored with
`--method 3`) runs in doc scope, where a friend has nothing to explore:

| arm | runs | recall of 21 (each run) | mean total tokens | glm judge output per verdict |
|---|---|---|---|---|
| defaults | 4 | 6, 6, 3, 6 | 107,900 | 1,468 |
| `--judging-effort low` | 3 | 5, 2, 2 | 102,900 | 221 |
| `--judging-effort low --critique-tool-budget 8` | 3 | 5, 5, 5 | 116,900 | 221 |

The budget acts in repo scope, so it was measured there on real diffs from
this repository, critique only (`--mode report`):

| artifact | budget | input tokens (kimi + glm) | turns (kimi / glm) | timeouts | claims | wall |
|---|---|---|---|---|---|---|
| 8 KB diff, kimi only | none | 523K, 483K | 15, 11 | 0 of 2 | 1, 1 | 275 s, 172 s |
| 8 KB diff, kimi only | 8 | 59K, 42K | 4, 3 | 0 of 2 | 1, 1 (same defect) | 54 s, 84 s |
| 127 KB diff | none | 5.43M, 2.47M | 45 / 14, 18 / 13 | 1 of 4 calls | 5, 7 | 961 s, 386 s |
| 127 KB diff | 8 | 0.43M, 0.39M | 6 / 7, 4 / 4 | 0 of 4 calls | 5, 4 | 679 s, 214 s |

So the budget cut repo-scope critique tokens by about 89% and removed the
timeout, with eval recall inside the rule. It still ships off, for pi as for
every adapter: opt in with `--critique-tool-budget 8` or a profile. Its cost is
depth: on the large diff the budgeted friends raised the same themes (UDP not
filtered, the opencode port range) but fewer findings. Judging at `low` cut
glm-5-4's output per verdict by 85%, and re-judging three identical baseline
prompts at both levels gave the same verdict on 20 of 21 claims (one upheld
became amended). It ships off because whole runs saved only about 5%: pi runs
`kimi-k3-1-pro` at `off` whatever it is asked, since its catalog entry says it
does not think, so only glm's share of judging shrank. The eval's recall swing
between arms is critique variance -- judging effort does not reach the
critique round, and one `low` run lost a critique friend to an output-length
stop at the default effort. Turn `low` on per run or in a profile when your pi
models think.

### When a friend's output cannot be parsed

Repair is a pure transformation — fenced-block extraction, brace balancing,
trailing-comma stripping. **Never a model call**: re-prompting reaches a
fresh process that never produced the broken output and would silently redo
the whole critique at full cost.

So when repair fails, `--merge orchestrator` halts and asks you to read the
raw output instead of discarding it:

```bash
afriend run docs/design.md --merge orchestrator
# afriend: codex-ops produced output that could not be parsed into claims.
#   Fill in `findings` for each in .../round-1/REQUEST.json ...
```

Extracted findings go through the same schema a friend's own output does —
severity, claim, evidence, failure_scenario, suggested_fix all required. An
orchestrator is trusted to read, not to bypass the contract. The friend keeps
authorship, so it still cannot judge its own claims.

Under `--merge exact` the friend is simply marked failed, which is what keeps
the default usable with no harness attached.

## Everything else

### Provider selection and readiness

The host is the orchestrator, and every host is excluded from its own roster
by default. `--include-self` adds it, marked `host-self-review (advisory)` and
`independent=false`; `--exclude-self` keeps strict exclusion (no host-only
fallback). The two are mutually exclusive overrides.
Provider preferences live in the user's XDG configuration, never in the
reviewed repository:

```bash
afriend providers list
afriend providers enable claude
afriend providers disable opencode
afriend providers set-model ollama qwen3:8b
afriend providers clear-model ollama
afriend providers set-ports pi 8080       # extra outbound ports for one provider
afriend providers set-default-ports 3128  # ... or for every provider
afriend providers clear-ports pi
afriend providers clear-default-ports
afriend providers set-max-tokens pi 1500000  # cap pi per run, shared by its friends
afriend providers clear-max-tokens pi
afriend providers set-run-max-tokens 3000000 # every run's --max-tokens
afriend providers clear-run-max-tokens
```

Ports are the outbound TCP ports an OS-confined friend may connect to, beyond
the default 443 and 53 and its own proxy's port; see troubleshooting.md's
sandbox section for how they are enforced on Linux and macOS.

### Model selection provenance

Model selection is resolved in this exact order: invocation `--model` > explicit
`--friend`/roster > provider `set-model` > adapter default > CLI default. A
named model is requested and passed to the provider; it is not verified as the
backend model that answered. When no model is selected, no `--model` is
passed; the exact model is not verified and the record says that provider's
CLI default. For example, OpenCode's generic provider/model identifier can be
selected explicitly:

```bash
afriend run spec.md --friend opencode:security:openai/gpt-5.6-sol
```

Without an explicit model, OpenCode is recorded as `OpenCode CLI default (no --model passed; exact model not verified)`: that is a provider CLI default, not a verified backend identity.

Under the default external-tools-denied policy, Codex receives
`--ignore-user-config`, so an unset model selects its built-in default rather
than user configuration. An explicit `--allow-external-tools=codex` does not
supply `--ignore-user-config`, so afriend makes no built-in-default claim for
that invocation.

`--enable-provider NAME` and `--disable-provider NAME` override persistent
settings for one automatically discovered run. Disabled providers are not
probed. Readiness is assessed before `--max-friends`: only `ready` providers
consume capacity; `reachable-unconfigured`, `unavailable`, `disabled`,
`host-excluded`, and `policy-blocked` candidates do not. `afriend doctor`
lists every known provider with one of those readiness states, its policy
source, and remediation. It exits `0` if at least one provider is ready and
exits `3` if no provider is ready.

External tools are denied by default. The denial is distinct from local
read-only/OS confinement and covers provider-managed tools, plugins, apps,
MCP servers, and built-in browser, computer, and web-search tools. A provider
that cannot enforce denial is `policy-blocked`
unless the operator explicitly passes the repeatable, required-value
`--allow-external-tools=PROVIDER` for that run. Use
`--allow-external-tools=*` only for an explicit global grant. Unknown,
duplicate, or mixed `*` plus provider grants — and valueless grants — are invalid. No repository configuration can grant
this authority, and these grants do not change provider defaults. The user's
own configuration can hold a standing grant per provider (`afriend providers
allow-external-tools NAME`) or per custom profile (`allow_external_tools`);
each grant's source is recorded, and the host never grants on the user's
behalf.

| Flag | Effect |
|---|---|
| `--model NAME`, `--effort LEVEL` | Override every friend; outranks `--friend`, a roster and provider defaults |
| `--judging-effort LEVEL` | Effort for judging rounds only, for every friend whose provider has that level; `inherit` drops an adapter default. See [Per-round cost controls](#per-round-cost-controls) |
| `--critique-tool-budget N` | Ask critique-round friends for at most `N` tool calls (prompt guidance, not enforced); `0` drops an adapter default |
| `--lens NAME` (repeatable) | Restrict which lenses discovery assigns |
| `--max-friends N` | Cap the roster; reports what it dropped |
| `--require-friends N` | Fail the run (exit 12) if fewer than `N` friends answered; opt-in, unset by default |
| `--keep` | Leave friend worktrees under the run directory to inspect |
| `--json` | Print run.json instead of the run directory path |
| `--failure-summary terminal`, `--failure-summary report-only` | For a zero-response review, `terminal` (the default) prints the incomplete summary to stderr; `report-only` keeps it in run metadata, `report.md`, and status only |
| `--attributed` | Show judges who wrote each claim (judging is blind by default) |
| `--include-self`, `--exclude-self` | Mutually exclusive overrides for host participation; host review remains advisory and non-independent |
| `--enable-provider NAME`, `--disable-provider NAME` | Override persistent provider policy for this automatic roster only |
| `--allow-external-tools=PROVIDER` | Explicitly inherit that provider's managed tools and connectors for this run; repeat per provider, or use `=*` globally |
| `--allow-port PORT` (repeatable) | Also let OS-confined friends connect to TCP `PORT` (1–65535) on any host for this run, on top of 443, 53, each friend's proxy port, and `providers set-ports`; a resume must repeat it exactly |
| `--pass-env VAR` (repeatable) | Allow an exported `VAR` through the filtered environment to every executable friend process; HTTP friends have no child environment |
| `--no-progress` | Suppress the per-friend progress on stderr; stdout is unaffected |
| `--allow-unsandboxed-friend` | Explicit risk acceptance for an adapter that requires OS confinement: only permits fallback when OS confinement is unavailable; it does not disable an available OS sandbox. In that fallback, it retains same-user filesystem read access |
| `--unsafe-extra-args='...'` | Pass unvalidated flags; needs `--i-accept-unsandboxed` |

### Guided setup and profiles

`afriend init --guided` previews setup with no writes. It reports the
available built-in profiles, provider readiness, the advisory host role when
detected, and that external tools remain denied. Add exact selections and
`--apply` to persist only those selections plus the generated roster:

```bash
afriend init --guided --default-profile balanced --enable-provider claude
afriend init --guided --apply --default-profile balanced --enable-provider claude
```

Plain `afriend init` writes only a discovered roster. `afriend profiles list`,
`show`, `create`, `update`, `delete`, and `set-default` manage named profiles
in the user configuration. Their safe values are mode, preset, lenses,
friend/timeout ceilings, and round/iteration ceilings; profiles cannot select
providers, friends, models, credentials, forwarded environment, external
tools, unsafe arguments, or sandbox exceptions.

### Run status and claim discovery

`afriend status <run-id-or-path>` is read-only inspection. It reports mode,
scope, profile, lifecycle state, friends, rounds, claims, downgrades, and a
recommended next action. Its final triage projects canonical finding state and
safe report, ledger, and parsed-evidence paths without reading or printing
captured prompts, raw output, or stderr. `--json` returns a versioned machine view; `--watch`
follows new `events.jsonl` records until the terminal event and treats an
unterminated tail as still being written. In a terminal it also replays the
latest invocation and shows a timer. Use `--watch --details` to replay and
follow quoted claims and judges' verdicts from the ledger. This option is
incompatible with `--json`.

`afriend runs list` inventories retained run records without dispatching or
reading transcripts. `afriend runs prune --older-than DAYS` is an explicit
preview; only adding `--confirm` removes selected old terminal runs. Retention
is otherwise indefinite because run directories are audit evidence. Pruning
uses root-bounded, no-follow access and serializes cooperating afriend writers
and pruners; a detected path change safely fails and can leave a private staged
residue. It is not a security boundary against an uncooperative same-user
process mutating the run root.

`afriend plan <run-id-or-path>` writes one durable `PLAN.md` inside a complete
terminal run. It contains a deterministic checklist linked to unresolved
canonical claims and their safe evidence paths. It never dispatches friends,
edits repository code, resolves claims, or verifies fixes; the host reviews
and accepts or rejects the proposal.

`afriend resolve <run-id> --list` shows unresolved claims without writing.
`--next` shows a claim only when the highest-priority choice is unique. A
resolution still needs `--claim`, a user-supplied disposition, and evidence.

Use `afriend doctor --chat` to inspect installed receivers, active listener
counts and recent live checks without sending a message. The `--json` output
includes these details under `chat.receivers`. A peer review through chat
is advisory and does not change run state.

`afriend doctor --gc` removes run directories with
no `report.md` — every path out of a run writes one, so its absence means the
process died. A run halted for the orchestrator keeps its report and survives.
GC also unregisters, in their source repository, the git worktrees each run
recorded in its `worktrees.jsonl` — including the ones a finished `--keep`
run kept, whose isolation directory it then removes (the report stays). A
run whose worktrees git will not release is kept and listed as residue.

**`--unsafe-extra-args` is the only way arbitrary flags reach a friend**, and
it is deliberately awkward. It is command-line only (never from a roster),
requires `--i-accept-unsandboxed` plus the global `*` external-tool grant,
still refuses flags that disable approval outright, and forces `read-only:
False` in the report for every friend —
the runner cannot know what an unvalidated flag re-enabled. Use the `=` form:
`--unsafe-extra-args='--foo'`.

**There is no `--max-spend-usd`.** Bounding spend in dollars needs per-CLI
cost reporting nobody has captured, and a flag that silently never fires is
worse than none — you would set it and believe you were protected. Use
`--max-calls`, which is enforced before dispatch, or `--max-tokens`, which
stops new calls once reported spend reaches it (calls already running finish,
so spend can exceed it; see the token budget above).

### Token usage

Every friend run records the tokens its CLI reported, read from that CLI's own
output through the adapter's `[usage]` table. claude, codex, pi, opencode and
agy report usage; kimi, omp and ollama are marked unavailable, because no
captured output of theirs carries token counts. In each friend row of
`run.json`, and as `usage=` lines in its `.meta`:

- `usage`: `{input_tokens, cache_read_tokens, output_tokens, total_tokens}`.
  `input_tokens` counts every prompt token, cached or not; `cache_read_tokens`
  is the cached part of it, not an addition to it; `output_tokens` includes
  reasoning; `total_tokens` is input plus output. A CLI that reports per step
  or per turn is summed. A field the CLI did not report is `null`.
- `reasoning_tokens` (part of `output_tokens`) and `turns` (model calls) are
  added when the CLI reports them -- codex and opencode reasoning, claude
  reasoning and `num_turns`, pi reasoning and one turn per `turn_end` -- and
  are absent otherwise, never zero. They explain where the other numbers went;
  `token_usage` sums them the same way, as lower bounds.
- `usage` is `null` when nothing was reported, and `usage_unavailable` then
  says why: the adapter has no known usage source ("reports no token usage"),
  the output had no usage event ("no 'step_finish' event in this output": a
  timeout, an early failure, or a CLI that exited before its final event), or
  an event carried no counts. A reported zero stays `0`.

A finished run's `run.json` also carries `token_usage`: the same four sums
over every friend row, `by_friend` per-friend sums across rounds, `reported`
and `unreported` row counts (skipped friends are neither), and `complete`,
which is false whenever a row went unreported. report.md's **Token usage**
section lists every friend run and gives the total as "at least" whenever it
is incomplete, with columns for reasoning and turns (a dash where the CLI
reports none). Runs written before these fields existed still load in
`status`, `runs list`, `runs prune`, `--resume` and `plan`; their rows read as
"not recorded".

**Token estimate before a run.** Below the `friends ready:` roster on stderr,
`afriend run` predicts each friend's usage from your own run store (the same
`--out` root, by default `${XDG_STATE_HOME:-~/.local/state}/afriend/runs`):

```text
afriend: token estimate (informational, from past runs):
afriend:   codex-security-0: ~9,100–22,000 tokens (12 past runs)
afriend:   pi-ops-1: ~2,100–9,800 tokens (pi+glm-5.2 history only: 5 past runs; 1 with this lens/effort/scope)
afriend:   kimi-security-2: no estimate yet
afriend:   total: ~11,000–32,000 tokens for 2 of 3 friends (kimi-security-2: no estimate yet)
```

A sample is one past round-1 (critique) friend run that answered (status `ok`)
with a nonzero reported usage; a failed or timed-out run is not one, even when
it reported usage. Its
`total_tokens` divided by that run's `artifact_bytes` (recorded in run.json),
keyed by cli, model, lens, effort and scope. The estimate is a range, the first
to third quartile (p25 to p75) of the 20 most recent matching samples times
this artifact's size, rounded to two significant figures; a single figure
appears when the samples do not differ. Tokens per byte vary a great deal
between runs (turns, not size, dominate), so a point would claim precision the
history does not have. The range is the typical spread, about half of past
runs, not a bound: backtested on the author's own store it held the next run
44% of the time, where p10 to p90 held 69% at nearly three times the width. The
total is the sum of each friend's range. It needs 3 samples of the exact identity; with fewer it
falls back to 3 of the same cli and model and says so; with fewer still it
prints `no estimate yet`. The scan reads only the 50 most recent run
directories and skips anything that is not a readable, regular run.json of the
expected shape. The estimate never blocks a run and never prompts; `--no-progress`
skips it along with the rest of the progress output.

Resuming is narrower than it looks. `--resume` takes an orchestrator halt and
nothing else — a run that ended any other way starts over. That includes
every ceiling stop and a signal: each writes a terminal `run.json`, which
`--resume` refuses at any setting. For those runs the stop message, the
`run_finished` event, `afriend status` (`next_action` `retry`, with the
sentence in `next_step`) and report.md all say what works instead:

| Stop reason | Next step |
|---|---|
| `max-calls` | a new run with a higher `--max-calls` |
| `max-wall-clock` | a new run with a higher `--max-wall-clock` |
| `max-tokens` | a new run with a higher `--max-tokens`, or with none |
| `max-loop-iterations` | a new run with a higher `--max-loop-iterations` |
| `interrupted` (a signal) | the same review again with `afriend run` |

Run `afriend run --help` for the full flag list.

## Exit codes

`afriend run` and `afriend doctor` use these exit codes; not every code is reachable by
every command in this build:

| Code | Meaning | Reachable today via |
|---|---|---|
| `0` | success | a run that reached terminal states with nothing blocked; `afriend doctor [--profile NAME] [--mode MODE]` when `afriend run` with those flags here would resolve a roster |
| `1` | gate blocked, or run incomplete | every dispatched friend failed (`12` instead with `--require-friends`); a `crossexam` that left claims undecided or lost a required friend mid-round; a `crossexam` or `gate` whose critique round had an independent friend fail or no independent friend answer, even with no claims raised; or a `gate` with claims still needing a resolution |
| `2` | usage/config error | `afriend doctor` when a plain `afriend run` would refuse its roster as a usage or authority error (for example a roster naming an ungranted `uncontrolled` provider); a missing artifact, a malformed `--friend` value, an unknown `cli` in `--friend`, an invalid model in a `cli:lens:model` value, `--max-rounds 1` with a judging mode, a `--resume` naming a run that does not exist or did not halt for the orchestrator, an existing `--out` directory, or an `afriend resolve` naming no location / an unknown claim / a `fixed` without verifiably changed evidence |
| `3` | no usable friends for the requested mode | `afriend run` when discovery finds nothing usable, or when `crossexam`, `gate`, or `loop` cannot meet the selected qualification policy; `afriend doctor` when a plain `afriend run` would find no usable friend in its effective roster |
| `10` | needs orchestrator | `--merge orchestrator` halting for merge adjudication; resume with `afriend run --resume` |
| `11` | ceiling hit | a judging mode hitting `--max-calls`, `--max-rounds` budget, `--max-wall-clock`, `--max-tokens`, or `--max-loop-iterations`; final, so start a new run with a higher value of that flag rather than `--resume` |
| `12` | below quorum | `--require-friends N` set, and fewer than `N` friends, or none, produced a usable answer this run |

A ceiling outranks every outcome below it, quorum included: a truncated run
has not evaluated anything, so a CI wrapper can treat `11` as "retry" and `1`
as "block" without ambiguity. When such a run also missed its quorum, the stop
message says how many required friends answered: a higher limit alone does not
bring back a friend that failed. A run stopped by a failed login exits `1`
whatever the quorum, because logging in is the fix. Quorum in turn outranks `gate` and `crossexam`
completeness -- a run below the declared floor has not delivered the review
its exit code would otherwise claim, whatever state the few claims it did
get are in.

In `loop`, natural exhaustion of the `--max-loop-iterations` range is not a
successful completion. If convergence was not reached first, the run records
the iteration ceiling and exits `11`.

`--require-friends` is unenforced when unset, and it is unenforced -- not
guessed at -- on a `--resume` of `--merge orchestrator`: that path applies
stored merges and goes straight to judging, so the resuming process never
dispatches a fresh critique round to count. A resumed run's quorum question
was already answered before the halt.

A deadlock exits `0` under `crossexam`: it is a completed run whose answer
happens to be "the friends disagree". Under `gate` it blocks, because that is
exactly what a gate is for.

A run cancelled by `SIGINT`/`SIGTERM` exits `128 + signal number` instead of
any of the above, and `afriend` prints `aborted by signal N` to stderr, then
that the run cannot be resumed and the review should be run again.
