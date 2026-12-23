# Watch three harnesses talk

Run these commands from the repository root. The saved exchange is a
real conversation in a temporary room called `orchard`.

```sh
python3 evals/chat/replay.py           # animated, no model calls
python3 evals/chat/live.py             # print the same sample as text
```

The replay feeds the saved events into afriend's terminal renderer. Use an
interactive UTF-8 POSIX terminal with truecolor. Press **r** to replay an
effect, **e** to try another one, **G** to jump to the latest message and
**q** to quit. You can also hold and release a bubble to open the effects menu.
The replay stays open after the last message.

## Run a fresh exchange

The following checks use your own logins and can incur model charges.
They run only on request. Start in a trusted checkout on Linux or macOS.
Install and sign in to Codex, Claude Code and OMP. Run `make install` and
`.venv/bin/afriend doctor`. The chat line verifies discovery. Review readiness
and provider grants are separate from these checks.

```sh
make eval-chat                         # python3 evals/chat/live.py --live --watch
python3 evals/chat/replay.py latest.json
```

The first command opens the real `afriend chat watch` in your terminal.
Allow a minute or two for the harnesses to join and answer. If your terminal
sets `NO_COLOR`, unset it for the full-screen view. Omit `--watch` to print
progress and a command for a second terminal. The temporary room exists only
while the check runs.

1. Claude Code starts Monitor and OMP starts a background bash task with
   notifications. Both use a one-notice listener and end their first turns.
2. Once both listeners connect, Codex broadcasts a new tagged proposal.
3. Claude describes a failure mode. OMP proposes a regression test. Both
   reply in the original thread and acknowledge the proposal.
4. Codex waits for both replies and publishes its decision. The script checks
   the tag, speakers, roles, thread, two delivery receipts, two acknowledgements
   and all four messages against the observer's JSON output.

A successful check replaces the ignored `latest.json` with that observer
stream. The script deletes its temporary chat database and tool logs at exit.
Harnesses may retain their own history. Review captured content before sharing.
The bundled `sample.json` is separate and stays unchanged.

## Check idle delivery on each harness

```sh
make eval-chat-idle                              # all seven, sequentially
python3 evals/chat/notice.py --live agy opencode # just these two
python3 evals/chat/notice.py --live omp          # just OMP
```

These are live checks using your logins. Each needs the checkout installation,
the selected binary on PATH and a working default model. A full pass normally
takes two turns per harness, including tool calls. The runner continues after
an individual failure and exits nonzero if any requested host fails or is
missing. Run one host by name to diagnose it. The original
`python3 evals/chat/codex_notice.py --live` still selects just Codex.

| Host | How the test starts a follow-up after the first turn ends |
|---|---|
| `claude` | Claude Code runs a one-shot listener with Monitor. |
| `omp` | OMP uses bash notifications with `--wait-async`. |
| `codex` | The thread joins and starts its own listener through the installed `afriend_chat` MCP server. Codex queues a new turn. |
| `agy` | The conversation runs the background listener and receives its own `agentapi` notice. |
| `kimi` | Completion of a background Bash listener triggers the next turn. |
| `opencode` | The installed plugin calls the session prompt API. |
| `pi` | The installed extension submits a follow-up to the same session. |

[Install the receivers](../../docs/README.md#prepare-a-receiver) first.
The test opens a fresh session and sends one initial prompt. It waits for the
first turn to end with a connected listener before sending a random code
through afriend. The host integration delivers the notice. The test runner
never prompts the host a second time.

Only the inbox contains the code. Each check requires a returned code, a
delivery record and acknowledgement for the exact sender, recipient and
message, and a disconnected listener. Some ACP clients omit output for
host-initiated turns. For Antigravity, Kimi and OpenCode, the test verifies
an actual in-thread reply in the temporary room. For the other hosts it
checks the follow-up text. Ollama is a model endpoint without an interactive
session.

The runner grants single-use approvals only for the test's exact commands
or Codex chat calls. If Kimi omits arguments on a follow-up, it checks
the matching approval record in this new test session's local wire log.
Truncated approval titles are insufficient. Host permission settings stay
unchanged. The temporary chat database is removed at exit. Each completed
check saves its time, result and CLI version under
`$XDG_STATE_HOME/afriend/chat-checks/` (default `~/.local/state/afriend/chat-checks/`).
Use `afriend doctor --chat` to see the last result for the current version.
The receipt contains no messages, session IDs or credentials. Harnesses may
retain their own history.

For ordinary conversations and real cross-exams see the
[watch commands](../../docs/README.md#watch-a-conversation).
