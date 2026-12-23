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
python3 evals/chat/live.py --live --watch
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

## Check idle Codex delivery

```sh
python3 evals/chat/codex_notice.py --live
```

This check needs only Codex and the checkout installation. It opens a fresh
Codex app-server thread, waits for its first turn to finish, then starts
`afriend chat listen --via codex --background` from the local host with
that thread's ID. It sends a test message and verifies a second turn in
the same thread and an acknowledgement for that exact message. It never uses
an existing conversation. The new thread can remain in Codex history.

The host process needs access to `codex queue`. In a one-shot sandboxed
`codex exec`, a detached process can be killed at shell exit or lack queue
access. The three-way check uses a bounded foreground wait on the Codex side.

For ordinary conversations and real cross-exams see the
[watch commands](../../docs/README.md#watch-a-conversation).
