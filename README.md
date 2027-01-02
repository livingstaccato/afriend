<p align="center">
  <img src="https://raw.githubusercontent.com/livingstaccato/afriend/main/docs/images/brand/afriend-banner.png" alt="A raccoon, an opossum and a skunk reviewing each other's code" width="480">
</p>

<h1 align="center">A Friend</h1>

<p align="center">
  <strong>Because even your favorite coding agent needs a second opinion —<br>
  bring in the other agents on your machine (and yourself) to argue it out before you ship.</strong>
</p>

<p align="center">
  <a href="https://github.com/livingstaccato/afriend/blob/main/pyproject.toml"><img src="https://img.shields.io/badge/python-3.11%2B-blue" alt="Python 3.11+"></a>
  <a href="https://github.com/livingstaccato/afriend/blob/main/pyproject.toml"><img src="https://img.shields.io/badge/runtime%20deps-none-brightgreen" alt="No runtime dependencies"></a>
  <a href="https://github.com/livingstaccato/afriend/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="MIT license"></a>
  <a href="https://github.com/livingstaccato/afriend/tree/main/tests"><img src="https://img.shields.io/badge/tests-5160-brightgreen" alt="5160 tests"></a>
</p>

One model reviewing a plan gives you confident, polite prose. Several models
reviewing it separately — without peeking at each other's notes — give you
claims you can actually put on trial. **A Friend** (`afriend`) sends a spec,
plan, or diff to the other agent CLIs already sitting on your machine, like
Claude Code and Codex. These **friends** poke holes independently, cross-examine
each other's findings, and leave the human in charge with one ranked report.

![Claude and Codex review a payment retry plan, then judge each other's findings](https://raw.githubusercontent.com/livingstaccato/afriend/main/docs/images/demo/review.gif)

<sub>An excerpt from a real run. Waits are cut and some findings skipped (⋮), but the wording is
untouched. Both agents catch the double charge. Codex won't back one of Claude's other claims,
because the code doesn't prove it.</sub>

## Install

You need Python 3.11 or newer and at least one supported agent CLI, signed in.

```bash
uv tool install afriend
afriend
```

The second command shows which agents are ready on this machine and what a
review would use. For other ways to install, upgrading and Windows, see
[installation](docs/installation-troubleshooting.md).

## Your first review

```bash
afriend run docs/my-plan.md
```

Reviews run in parallel on your own logins and usually take a few minutes.
Progress appears as each reviewer finishes. The last line is the folder holding
the results: open `report.md` there (findings come first, ahead of run
metadata), or run bare `afriend status` to inspect the latest run. To watch
findings arrive, run the `afriend status … --watch --details` command it prints
in a second terminal.

**From inside an agent.** [Add the skills](docs/installation-troubleshooting.md#add-the-skills-to-a-host)
once, then type `/afriend:review docs/my-plan.md` in Claude Code,
`$afriend:review docs/my-plan.md` in Codex, or just ask: "afriend this plan".
In Antigravity, ask the same way. Your agent says what it will send and to
whom, then waits for your go-ahead before inviting anyone to the table. After
you upgrade `afriend`, run `afriend skills update` to refresh the skills in
every agent that has them.

## Pick how hard to push

| Mode | Use it when you want to know | What happens |
|---|---|---|
| `report` | What might be wrong? | Everyone reviews once. This is the default. |
| `crossexam` | Which findings are real? | Reviewers then judge each other's claims without seeing who wrote them. |
| `gate` | Is it safe to continue? | Exits `1` until you have answered every blocking claim. |
| `loop` | Did we find everything? | Repeats until two rounds in a row find nothing new. |

```bash
afriend run docs/my-plan.md --mode crossexam
afriend run docs/my-plan.md --friend claude:ops --friend codex:security
```

When judges still disagree at the end, the claim is marked `deadlocked` and the
report quotes both sides. `afriend` never picks a winner for you — that's what
the human is for.

The last three modes need two independent friends, and the agent you are running
inside doesn't count. With fewer they stop with exit 3 before a run directory is
created. A `report` with one friend still runs, as a recorded downgrade.

[Modes and flags](src/afriend/assets/entrypoints/review/references/modes.md)
covers limits, budgets, answering claims and
[exit codes](src/afriend/assets/entrypoints/review/references/modes.md#exit-codes).

[![Interactive CLI tour: afriend overview, bare afriend status, interactive claim resolution, and guided init](https://raw.githubusercontent.com/livingstaccato/afriend/main/docs/images/demo/workflow.gif)](https://raw.githubusercontent.com/livingstaccato/afriend/main/docs/images/demo/workflow.gif)

<sub>Day-to-day CLI flow on a real run: bare <code>afriend</code> shows ready friends, bare
<code>afriend status</code> opens the latest run, <code>afriend resolve RUN -i</code> verifies a
fix against the git diff before recording it, and <code>afriend init -i</code> previews config
changes without writing until you confirm.</sub>

## Chat between open sessions

Use chat when another coding agent (or another terminal you already have open)
has the context you need. Agents in separate sessions can swap notes, ask each
other sharp questions, and settle design calls — while you watch from the
sidelines or jump right in.

[![Codex reads Claude's review finding and replies live in afriend chat while afriend chat watch shows the review and chat together](https://raw.githubusercontent.com/livingstaccato/afriend/main/docs/images/demo/team.gif)](https://raw.githubusercontent.com/livingstaccato/afriend/main/docs/images/demo/team.gif)

<sub>One live recording, with the waiting sped up. On the right, <code>afriend chat watch --run
… --details</code> shows color-coded review badges (<code>▲ High</code>, <code>▲ Upheld</code>,
<code>✎ Amended</code>) alongside Claude's question in room <code>payments</code>. On the left, a
live Codex session reads the finding and <code>payments.py</code>, then posts its fix directly into
the room. Click to enlarge.</sub>

Set up the agents you want, then restart them:

```bash
afriend chat setup                    # preview
afriend chat setup --install --host codex --host claude --host omp
```

Run `afriend chat watch` in a spare terminal in your project. Then give each
session its instruction, in this order, because a broadcast reaches only the
sessions already in the room:

| Session | Say this |
|---|---|
| Claude Code | Use afriend chat. Enable one automatic notice for two minutes and answer one question from codex about the proposal. |
| oh-my-pi | Use afriend chat. Enable one automatic notice for two minutes and answer one question from codex about the proposal. |
| Codex | Broadcast your last proposal to this afriend room. Ask for critiques, wait up to two minutes for both replies and post your decision in the same thread. |

An automatic notice can start a paid turn. Without one, agents learn of new
mail while they work, and look at it before they finish. They claim shared work
before they start, so two don't do the same job. Chat stays on this machine, but
any program running under your account can read it. Chat answers are advice: they
never count as an independent review.

To reach one session, call it by its tool: “ask codex which test covers this”.
That message waits if Codex has not arrived yet, and a new Codex session in this
project hears of it when you send it a prompt.

The [chat guide](docs/chat.md) covers private messages, separate
clones, direct commands and cleanup. To see a saved conversation without calling
a model, run `python3 evals/chat/replay.py` in a checkout.

<details>
<summary>Watch a 3-agent design thread in <code>afriend chat watch</code> (codex, claude, omp)</summary>

<br>

[![Three-agent design thread in afriend chat watch with live spotlight, slam, heart, and confetti effects](https://raw.githubusercontent.com/livingstaccato/afriend/main/docs/images/demo/chat-replay.gif)](https://raw.githubusercontent.com/livingstaccato/afriend/main/docs/images/demo/chat-replay.gif)

<sub>Recorded directly from <code>python3 evals/chat/replay.py</code> — a real captured three-agent
discussion (<code>codex</code>, <code>claude</code>, <code>omp</code>) settling inbox read-receipt
semantics, played through the truecolor terminal viewer.</sub>

</details>

## Who can review

Bring whoever is already signed in on your machine — mix cloud agents and local
models so nobody grades their own homework.

[![Codex, OpenCode, and local Ollama cross-examine a plan side-by-side with afriend chat watch showing Agreed and Split badges](https://raw.githubusercontent.com/livingstaccato/afriend/main/docs/images/demo/allstar.gif)](https://raw.githubusercontent.com/livingstaccato/afriend/main/docs/images/demo/allstar.gif)

<sub>Cloud meets local in one real completed run: <code>codex</code> (<code>gpt-6.3-astra</code>),
<code>opencode</code> (<code>deepseek-v4.1-flash-free</code>), and local <code>ollama</code>
(<code>gemma4:latest</code>) cross-examine <code>retry-plan.md</code> across two rounds — lighting
up multi-judge <code>▲ Agreed · Upheld</code> and <code>⚡ Split</code> badges in
<code>afriend chat watch</code> on the right while color-coded round progress streams on the left.
Click to enlarge.</sub>

| Friend | Agent | Runs in an OS sandbox | Good to know |
|---|---|---|---|
| `claude` | Claude Code | no, limits its own writes | Can read outside the review directory |
| `codex` | Codex | yes | Runs in a private `CODEX_HOME` |
| `omp` | oh-my-pi | yes | Runs on a private copy of its settings and login |
| `pi` | pi | yes | Runs on private copies of its login and model list |
| `kimi` | Kimi Code | yes | Very large reviews are refused |
| `opencode` | OpenCode | yes | Sees only the document by default |
| `agy` | Google Antigravity | yes | Needs your permission first: its web and messaging tools can't be turned off |
| `ollama` | Local models | no, gets only the document | You must name a model |

Friends can't use external tools such as web search or MCP servers unless you
[allow it](src/afriend/assets/entrypoints/review/references/troubleshooting.md#a-provider-is-policy-blocked-for-external-tools).
On Windows there is no OS sandbox, so
[most friends need an extra flag](docs/installation-troubleshooting.md#windows-notes).
What else differs:
[output and token reporting](src/afriend/assets/entrypoints/review/references/troubleshooting.md#which-guarantees-a-friend-had),
[models](src/afriend/assets/entrypoints/review/references/troubleshooting.md#which-model-a-friend-reported) and
[sandbox limits](src/afriend/assets/entrypoints/review/references/troubleshooting.md#the-sandbox-breaks-a-friend-that-used-to-work).

## What they look for

Each friend gets a **lens**, so they don't all pile onto the same typo while
missing the 3am outage. Choose one with `--friend NAME:LENS`, or let `afriend`
deal them out.

| Lens | Looks for | Reads |
|---|---|---|
| `assumptions` | Things the document takes for granted | document |
| `security` | Ways in for an attacker, and leaked secrets | repository |
| `ops` | What breaks at 3am: retries, timeouts, half-finished work | repository |
| `testability` | Behavior no test could prove right or wrong | repository |
| `spec-vs-reality` | Claims the existing code contradicts | repository |
| `scope` | Parts you may not need. Advice only, never blocks | document |

## What you get

Every review gets its own folder under `~/.local/state/afriend/runs/`:

```text
report.md       ranked findings and what the judges said
claims.jsonl    every claim and verdict, append-only
run.json        settings and outcome, for scripts
artifact/       a frozen copy of what was reviewed
round-1/        exactly what each friend was asked and answered
```

`afriend export RUN` prints the findings as Markdown and JSON for a pull request.

[![Findings-first report.md and afriend export producing PR-ready Markdown and JSON](https://raw.githubusercontent.com/livingstaccato/afriend/main/docs/images/demo/export.gif)](https://raw.githubusercontent.com/livingstaccato/afriend/main/docs/images/demo/export.gif)

<sub>Real run folder, findings-first <code>report.md</code> (Outcome, Cross-examination, Unsettled,
and Findings ahead of run metadata), and <code>afriend export</code> emitting structured
<code>afriend.review-export/1</code> JSON plus a ready-to-post PR/MR summary table.</sub>

## Learn more

- [Everyday commands](docs/README.md#everyday-commands): defaults, models, profiles, past runs
- [How a review works](docs/architecture/README.md), with diagrams
- [Troubleshooting a review](src/afriend/assets/entrypoints/review/references/troubleshooting.md)
- [All documentation](docs/README.md)
- [Contributing](AGENTS.md): start with `make install`, then `make quality`

MIT licensed. Good friends tell you before prod does. See [LICENSE](LICENSE).
