# Architecture Diagrams

Each diagram has a `.puml` source plus committed `.png` and `.svg` renders.
The renders are committed because `README.md` embeds them by absolute
`raw.githubusercontent.com` URL — a relative path breaks on PyPI and anywhere
the README is mirrored.

| Diagram | Source | What it answers |
|---|---|---|
| [Open sessions](chat-delivery.svg) | [Source](chat-delivery.puml) | How does an idle agent get a question, and what can a watcher see? |
| [Module architecture](components.svg) | [Source](components.puml) | Which code handles chat, runs, isolation and reports? |
| [Skill selection](skill-routing.svg) | [Source](skill-routing.puml) | When should I choose chat, review, status, configure or resolve? |
| [Run flow](run-flow.svg) | [Source](run-flow.puml) | What can a reviewer read, and when will a run stop before dispatch? |
| [Claim lifecycle](claim-lifecycle.svg) | [Source](claim-lifecycle.puml) | How do two reports of the same defect keep both authors? |
| [Cross-examination](crossexam-states.svg) | [Source](crossexam-states.puml) | What happens when reviewers disagree or nobody can judge a claim? |
| [Gate workflow](gate-workflow.svg) | [Source](gate-workflow.puml) | Which findings need a decision, and how do I record it? |

## Following a review

Preflight precedes dispatch. Confirm the artifact or combined evidence,
the repository access and the reviewers. The normal run then creates the
snapshot and frozen artifacts/resume path shown in the diagram.
Resuming uses those saved files,
even if the original plan or diff has changed. Follow `events.jsonl` with
`afriend status RUN --watch` to see which reviewers are still working.

## Reading the chat diagram

A room belongs to a local OS account. Notices carry the message ID and kind.
The recipient retrieves the body and decides whether the user authorized a
reply. Reading a message, acknowledging it and agreeing to a task are separate
actions. The watcher can show selected review runs alongside chat. The run
ledger stays independent of peer advice.

## Regenerating

```bash
make diagrams
```

Use Graphviz and the PlantUML version pinned in `ci/install_plantuml.sh`. An older system package can reject valid activity diagrams. For a local installation on macOS, start with

```bash
brew install plantuml graphviz
```

## Conventions

These are the things that broke in review and are easy to reintroduce:

- **Colour an activity with a named `<style>` class — `:text; <<downgrade>>`
  — never `#RRGGBB:text;` and never `<<#RRGGBB>>`.** This rule has now been
  rewritten twice, so it is worth saying why rather than just asserting it.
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
