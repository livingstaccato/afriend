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
