# Architecture Diagrams

Each diagram has a `.puml` source plus committed `.png` and `.svg` renders.
The renders are committed so the links below open without a build step.

| Diagram | Source | What it answers |
|---|---|---|
| [Open sessions](chat-delivery.svg) | [Source](chat-delivery.puml) | How does a question reach a peer who may not be here yet, and what can a watcher see? |
| [Module architecture](components.svg) | [Source](components.puml) | Which code handles chat, runs, isolation and reports? |
| [Skill selection](skill-routing.svg) | [Source](skill-routing.puml) | When should I choose chat, review, status, configure or resolve? |
| [Run flow](run-flow.svg) | [Source](run-flow.puml) | What can a reviewer read, and when will a run stop before dispatch? |
| [Claim lifecycle](claim-lifecycle.svg) | [Source](claim-lifecycle.puml) | How do two reports of the same defect keep both authors? |
| [Cross-examination](crossexam-states.svg) | [Source](crossexam-states.puml) | What happens when reviewers disagree or nobody can judge a claim? |
| [Gate workflow](gate-workflow.svg) | [Source](gate-workflow.puml) | Which findings need a decision, and how do I record it? |

## How a review runs

Every friend gets its own prompt, lens, isolated directory and process group
(a Job Object on Windows).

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

## Following a review

Preflight precedes dispatch. Confirm the artifact or combined evidence,
the repository access and the reviewers. The normal run then creates the
snapshot and frozen artifacts/resume path shown in the diagram.
Resuming uses those saved files,
even if the original plan or diff has changed. Follow `events.jsonl` with
`afriend status RUN --watch` to see which reviewers are still working.

## Reading the chat diagram

A room belongs to a local OS account. A sender names a peer by selector, such
as `@codex`, and the store finds the one membership it means or keeps the
message until there is one. A session that has not joined hears once that a
message waits for its harness, and receives it by opening its inbox. Parking
grants the eventual recipient nothing.

The three ways to learn of mail differ in cost. A chat command reports unread
mail, and so does any other afriend command in a host that identifies its
conversation. Hooks add one line to a turn the user already started, and can
continue that turn once when a direct message is still unopened. Only a listener
can start a turn by itself. Its notices carry the message ID and
kind. In every case the recipient retrieves the body and decides whether the
user authorized a reply.

Reading a message, acknowledging it and agreeing to a task are separate
actions. The watcher can show selected review runs alongside chat. The run
ledger stays independent of peer advice.

## Regenerating

```bash
make diagrams
```

Use Graphviz and the PlantUML version pinned in `ci/install_plantuml.sh`. An
older system package can reject valid activity diagrams. On macOS, start with:

```bash
brew install plantuml graphviz
```

## Conventions

These are the things that broke in review and are easy to reintroduce:

- **Colour an activity with a named `<style>` class — `:text; <<downgrade>>`
  — never `#RRGGBB:text;` and never `<<#RRGGBB>>`.**
  `<<#RRGGBB>>` fails inside a nested `if` on every release from 1.2020.02
  to 1.2026.8. `#RRGGBB:text;` replaced it and fails from 1.2026.7 onward
  when the coloured activity sits directly before an `if` (group or no
  group), at a group boundary, or at the end of an `if` branch whose `else`
  is empty or absent inside a group -- reported as `Cannot find group`,
  `Cannot find if`, `Cannot find repeat` or `Syntax Error?`, often against a
  later line. A named class renders on every release that
  `ci/install_plantuml.sh` will install. Declare one property
  per line: `{ BackgroundColor #A  LineColor #B }` is read as a single
  malformed value, and the class is dropped in silence while the diagram
  still reports success. `tests/test_diagram_gate.py` enforces all of this,
  including that each declared fill actually reaches the committed render.
- **Wrap CLI flags in `""` — `""--mode""`, not `--mode`.** A line containing
  two `--` sequences is parsed as strikethrough markup, so `--mode / --preset`
  silently renders struck through. The `""` form also renders monospace.
- **Don't put `<size:...>` tags in `cloud`/`database` labels.** The closing
  `</size>` leaks into the rendered label as literal text.
- Keep diagrams accurate to the code, not to intent. Every step in
  `run-flow.puml` is traceable to `src/afriend/commands/run.py`.
