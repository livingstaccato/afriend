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
| `codex` | A local host starts a listener with `--via codex --background` and queues a notice for its open app-server thread. |
| `agy`, `opencode`, `kimi` | The runner opens an Agent Client Protocol (ACP) session and forwards a plain listener notice to that same session. |
| `pi` | The runner keeps a Pi RPC session open and forwards the notice to it. |

Each check creates a fresh room and waits for the receiver's first turn to
finish before sending anything. A one-shot listener must be connected at
send time. The notice carries an ID and kind. Only the inbox holds the random
code. The check requires a completed follow-up containing that code, a delivery
record and acknowledgement for the exact sender, recipient and message, and
a disconnected listener. Finishing the follow-up ends the test. Print-mode
hosts can then exit. This tests one wake-up per session.

The ACP and RPC bridges live in the test runner. They deliver notices only to
the new sessions they own. To use the same pattern in an application, keep
the session open and forward each line of `afriend chat listen` to it.
Ordinary terminals still need a connected receiver or manual inbox checks.
Ollama is a model endpoint without an interactive agent session.

When Antigravity or Kimi requests permission, the runner accepts only a
single-use option for the exact test inbox or matching acknowledgement
command. It checks full command arguments and refuses incomplete requests.
Host settings stay unchanged. Local temporary state is removed on exit.
The harness may keep its own history, including the new Codex thread.

The Codex listener needs host access to `codex queue`. In a one-shot sandboxed
`codex exec`, a detached process can be killed at shell exit or lack queue
access. The three-way check uses a bounded foreground wait on the Codex side.

For ordinary conversations and real cross-exams see the
[watch commands](../../docs/README.md#watch-a-conversation).
