# Choosing friends and lenses

Who can take part in a run, how to replace a friend that failed, and what a
lens changes.

## Choose ready friends, not merely installed CLIs

The host is the orchestrator, and every host follows one rule: it is excluded
from its own roster by default. `--include-self` adds it as a friend whose
report row is labeled `host-self-review (advisory)` with `independent=false`.
It may contribute findings and advisory verdicts, but cannot satisfy the
qualifying-worker admission rule, `--require-friends` participation, judging
quorum, gate clearance, or loop convergence. Judging modes default to two
fresh workers from different provider families. When the host's own provider
is the only one ready, `report` runs one fresh worker of that provider and
records a `host-only fallback:` downgrade; judging modes refuse and name the
ways out. A task or review profile may explicitly choose
`distinct-sessions` (two fresh workers) or `distinct-models` (two fresh
workers with different exact requested models). Neither alternative proves a
provider's backend model identity.

When a judging roster has only one qualifying worker, say so before dispatch
and offer only feasible choices, each with the flag that performs it: start
another same-provider worker (`--friend NAME:LENS` repeated, with a task-only
`--qualification-policy distinct-sessions` or `distinct-models`); start a
fresh worker from a different provider, including a fresh worker of the host's
own provider (`--friend HOST:LENS --fresh-host-worker`); enable a provider
whose persistent default is off (`--enable-provider NAME`); include the current
harness as an advisory reviewer (`--include-self`); or continue with a one-friend report
as a recorded downgrade. An option offered without its flag is not an offer
the user can act on. The current harness never qualifies. A fresh worker from
the host's provider is separate execution but must disclose host-family
correlation. A distinct-models policy accepts
only different exact requested model identifiers; a selection label such as
`fast`, `default`, or `unknown` is refused because it is not an identity, and
an accepted identifier is still not proof of the backend model that answered.

Presenting those identifiers and obtaining confirmation before dispatch is
your obligation as the host, not something the CLI enforces. `afriend run
--qualification-policy distinct-models` does not prompt, so an unattended
caller can dispatch without any confirmation ever being sought. Do not
describe that confirmation as a guarantee the tool provides.

Claude Code, Codex, OpenCode, oh-my-pi (`OMPCODE`), pi (`PI_CODING_AGENT`) and
an Antigravity agent (`ANTIGRAVITY_CONVERSATION_ID`) are auto-detected from the
environment. Kimi Code exports no marker, so afriend finds it among its parent processes when no
marker matched (Linux and macOS). Any other host, including Kimi Code on
Windows, passes `--host-provider NAME` on every `afriend run`, or its own CLI
counts as independent. `--host-provider` always wins over detection. `--include-self` and `--exclude-self` are mutually exclusive
per-run overrides. An explicit `--friend` roster remains a deliberate
selection and may name a disabled provider. A `--friend` naming the host is
dropped unless `--include-self` (advisory) or `--fresh-host-worker`
(independent) says how it takes part; when every `--friend` names the host,
`report` runs them as fresh workers with a recorded downgrade, and judging
modes refuse. Host-role marking and independent-authority rules still apply. Explicit friends preflight executable/endpoint availability, required
models, adapter policy, and external-tool authority before a run directory is
created.

Persistent provider defaults are user-owned, outside the reviewed repository:

```bash
afriend providers list
afriend providers models          # every provider that can be asked
afriend providers models omp      # one of them (add --json for machine-readable output)
```

The `configure` skill changes them, on the user's request.

Never state what models a provider offers from memory. `providers models`
asks the installed CLI and prints what it answered; a provider whose CLI has
no listing command is reported as having none rather than guessed at, and a
model name afriend invented would fail at dispatch rather than at the point
it was suggested. Use it before recommending a model, and when a friend
fails on an exhausted quota -- a different model on that provider may hold a
separate allowance.

## Recovering a failed friend

If a dispatched friend fails, inspect its saved provider diagnostic and report
what failed before suggesting a replacement. A static usage/configuration refusal
is not evidence of a broken friend: correct unsupported flags first. Remove an
unsupported global effort override when using a per-adapter preset. `doctor` readiness proves neither
authentication nor available quota. Distinguish a model-specific allowance from
an account-wide or individual spend limit: changing models is not evidence of a
separate allowance for an account-level refusal. Do not repeatedly retry that
refusal. Use the current model inventory before proposing a model-specific fix.

If a failed friend's status (report.md or `afriend status`) says
`network: a connection to port N was blocked by the egress policy`, its
connection fell outside the port allowlist. Never add the port yourself and
never retry with it unasked. Ask the user whether to allow port N for the
named provider: for this run only (`--allow-port N`), or kept (the
`afriend providers set-ports` command the status prints, which already keeps
the provider's configured ports). Say the
port came from the friend's own error, which the artifact can steer. Say that
either way the port opens on any address, including this machine and the local
network, and for UDP too on macOS; that `--allow-port` opens it to every
sandboxed friend in the run, not only the one that failed; and that a kept port
applies to every later run of that provider. Port 80
re-admits cloud metadata (169.254.169.254). On a yes, start a **new run** with
the same roster: a changed flag set is not a `--resume`. See
[blocked ports](troubleshooting.md#a-friend-fails-because-a-port-was-blocked).

Use an already authorized replacement; otherwise offer a named feasible worker,
its lens and requested model, explain any provider/host-family correlation, and
ask the user to choose. For example, a fresh security worker of the host's
provider uses `--friend HOST:security --host-provider HOST --fresh-host-worker`
(`claude` under Claude Code, `codex` under Codex, and so on). Preserve
the required worker count, explicitly required lenses, mode and round limit; explicitly rebuild the
entire `--friend` roster and retain `--require-friends N`. Recheck qualification
and external-tool authority. CLI/lens/requested-model/effort identities must be
unique: another fresh process with all four equal is a duplicate, not another
friend. Choose a feasible distinct identity while honoring the approved roles;
do not invent a model or let a global effort override collapse two identities.
Do not silently add workers or narrow the review.

A changed roster starts a **new run**, not `--resume`. Preserve and cross-reference
the failed run, including partial findings; do not transplant successful rows or
verdicts to make the replacement run pass. Cancel an active superseded run
gracefully when changing its roster. Account repair permits a fresh retry of the
original roster. See [runtime recovery](troubleshooting.md#a-friend-fails-after-readiness-passes).

## Choosing lenses

Each friend runs under one lens, a prose file in `lenses/` describing what to
look for and what counts as evidence. Its full text — frontmatter stripped —
is prepended to that friend's prompt, so a `security`-assigned friend is
actually asked to attack trust boundaries while an `ops`-assigned friend is
asked what happens at 3am; they are not just labeled differently after the
fact. Every friend's exact prompt is written to
`round-1/<friend>.prompt` in the run directory, so you can always check what
a given friend was actually asked. The default — no `--friend` flag at all —
is round-robin lens assignment over every discovered friend.

**`--friend cli:lens` (repeatable) does not add to or bias that default
roster — it replaces it entirely.** Any `--friend` flag switches `afriend run`
from auto-discovery to exactly the friends you listed and no others: `afriend run
spec.md --friend agy:security` runs with *one* friend, not the normal
discovered set plus a nudge toward `security`. To emphasize a lens on part
of an otherwise-normal run, list every friend you want the run to have, one
`--friend cli:lens` per friend — e.g. `--friend codex:ops --friend
agy:security --friend opencode:scope` — never a single `--friend` layered on
top of discovery. A `report` with one friend is allowed as a recorded
downgrade in `run.json` and `report.md`; present it as a single review, not a
cross-examination. `crossexam`, `gate`, and `loop` require at least two
independent non-host friends. With fewer, they refuse with exit 3 before a run
directory is created, so there is no partial judging run to interpret or
resume.

A lens name with no matching file falls back to the generic prompt alone and
is recorded as a downgrade in `run.json`, rather than failing the run or
silently pretending the friend had lens guidance.

Lenses marked `requires_failure_scenario: false` (currently only `scope`)
produce claims flagged `advisory` in `claims.jsonl` and rendered with an
`*(advisory)*` tag in `report.md` — real feedback that should never block a
decision, because "this is more than you need" is judgment rather than a
defect, and demanding a failure scenario for it would silence the lens
entirely. One thing this does *not* do yet: the claim schema still requires
every finding to include a non-empty `failure_scenario` field regardless of
lens, so a `scope`-lens friend must still supply something in that field
even though the design intends it to be optional for advisory lenses — a
known divergence, not something to paper over when you see it.
