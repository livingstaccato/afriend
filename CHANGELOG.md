# Changelog

## 0.21.0

No breaking changes.

### Chat

- **Agents notice mail while they work.** `afriend chat setup --install` now adds
  hooks to all seven interactive hosts: Claude Code, Codex, Antigravity, Kimi, Pi,
  oh-my-pi and OpenCode. Before, only the first two had one, and it ran only when
  the user sent a prompt. An agent now sees one line between steps, and a turn
  continues once if a direct message is still unopened when it would end. Kimi
  announces mail between steps from version 2.12. On Windows, Pi and OpenCode
  are not covered.
- **A new session checks in.** When you send it a prompt, it is told once who is
  active in this repository's chat, and once of each message waiting for its
  harness. It does not join until it uses chat, and hears nothing without news.
- **Choosing between two sessions is easier.** When `@codex` fits two, the sender
  sees each one's task, claimed work and last activity. The agent asks you unless
  your request plainly fits only one.
- **Reviewers never see chat notices.** afriend marks every friend it starts, and
  the hooks stay silent there.
- **A sender learns when nobody answers**, once, after five minutes, and whether
  the message was read.
- **Hooks are silent without news** and use no tokens then. Each message is
  announced once. `send` and `reply` take `--fyi` for mail that needs no answer
  and must not interrupt. A hook takes about a third of the time it did.
- **Status updates are off unless the user asks.** `afriend chat updates --every
  MIN` reminds an agent to post one while it works.
- **Agents claim work before they start it.** `claim`, `claims` and `release`
  record who has what. Only one agent gets a piece of work, and another is told
  who has it or that it is done. `send` and `reply` take `--claim`, so “I'll take
  this” is only sent if it is true.
- **Every peer has an emoji that fits its name**, shown in front of it. Choose
  another with `join --emoji`. Faces, hands, people, hearts and flags are refused.
- Kimi, Pi, oh-my-pi and OpenCode identify their own conversation, so they need no
  join or session ID.

### Reviews

- **Pi is detected as the host**, so it no longer counts as an independent
  reviewer of its own work when `--host-provider` is left out. OpenCode is also
  detected when its server has no password.

### Skills

- **A linked `plugins` folder is safe.** When Antigravity's whole plugins folder
  was a link, for example into a checkout, `afriend skills update` took afriend
  there for a plain copy and asked Antigravity to replace it. It is now left
  alone. Each host is also checked again just before its own update.
- A half-copied Antigravity plugin shows as an unknown version and is replaced
  by the next update. Chat setup does not count it.
- An Antigravity folder with a broken `plugin.json` is not treated as afriend's.
- Skill folders are not put back through a link that now points elsewhere, and a
  looping link in one host no longer stops the update of the others.
- **Approval wording states the whole grant.** Running a friend without the
  sandbox also lifts its network limits and covers every friend that needs the
  sandbox. An allowed port opens on any address, kept or not.

## 0.20.2

No breaking changes.

### Skills

- **An interrupted `afriend skills update` is repaired only where it began.**
  The record is kept per host and home folder. Before, an update from another
  home that shares the data root could clear it, or install afriend there.
- **Antigravity's plugin folder is replaced only when it is afriend's.** A
  repair no longer overwrites a folder it cannot identify, and a link or
  checkout of another plugin no longer counts as an afriend install.
- The notice about outdated skills says to move an Antigravity link or checkout
  away first, since the update skips it.
- The review skill says an approved port is open on any address, including this
  machine and the local network.

## 0.20.1

No breaking changes.

### Skills

- **Antigravity is a supported host for the skills.** `agy plugin install`
  takes the bundle that `afriend skills update` writes, and later updates
  refresh it. A plugin folder that is a link, a checkout or another plugin is
  never replaced. Before, the update skipped Antigravity without saying so.
- **The review skill fits in Antigravity.** Antigravity loads the first 24,000
  bytes of a skill and the review skill was longer, so its last sections were
  lost. Detail on rosters, running and reading results is now in reference
  files. The safety rules stay in the skill.
- **Corrected review guidance.** pi and other undetected hosts are told to pass
  `--host-provider`. Approving a blocked port or an unsandboxed `agy` friend
  now states everything it allows.

## 0.20.0

**Breaking: chat starts a new store.** Chat refuses a store written by an
earlier version and leaves it alone. Update every installed copy, then delete
the `afriend/chat` directory in your state home (by default
`~/.local/state/afriend/chat`) to start over. That removes its messages.

### Chat

- **Address a peer by what you call it.** `--to @codex` reaches the peer
  running in Codex. Selectors also take a name, `@role:NAME`, `@task:WORDS` or
  a `p_` ID. One that two peers answer to fails and lists them.
- **Send before the recipient exists.** A message nobody answers to yet is
  parked and reaches the first single peer who does. `retract` withdraws it.
- **No join step in Claude Code, Codex and Antigravity.** The first operation
  joins with the detected harness, and `--session` is not needed.
- **Unread mail is always reported.** Every response includes `ambient`, with
  the unread count, its age and newly joined peers. Other commands, such as
  `run` and `status`, say it in one line on standard error. `chat setup --install` adds a hook to
  Claude Code and Codex that shows it at the start of your next turn.
- **See when a peer is not reading.** `send`, `reply`, `peers` and `who` show
  the recipient's unread count, the oldest message's age and when they last read.
- **Names stay with their conversation.** One that rejoins a room gets the same
  word. Your own words go in `chat-names` in afriend's user configuration.
- `peers SELECTOR --wait SECONDS` and `join --expect SELECTOR` return when the
  peer arrives. `who` lists everyone in the room.
- The harness is detected. Declaring a different one is flagged to peers.

## 0.19.1

No breaking changes. A patch release for the optional telemetry.

### Telemetry

- A friend call that failed is now marked as an error on its trace span, so
  trace backends can filter and alert on failed calls. Before, a failed call
  was stored with the same status as one that answered. The status message
  names the friend and the kind of failure; the friend's own output is never
  copied into it.
- A friend that exited with an error is now reported as `process_error`.
  Before, it was reported as `unusable_output`, the label for a friend that
  exited cleanly and produced nothing usable.

## 0.19.0

No breaking changes. This release adds hierarchical traces and richer run
signals to the optional telemetry, and fixes two places where a run said
nothing about something it had done.

### Telemetry

Requires the optional `afriend[telemetry]` extra; the base install stays
zero-dependency.

- **Nested traces.** Spans now form one tree per review: `afriend.run`, with
  each `afriend.round` under it and each `afriend.friend.dispatch` under its
  round. A friend dispatched from a worker thread used to start a new root
  trace; its span is now a child of the round it ran in.
- **Probe timings.** `afriend doctor --probe` reports how long each probed
  friend took, and tags its run `kind=probe` so a probe never counts as a
  review in `afriend.runs.total`.
- **Richer friend signals.** Each dispatch reports the prompt size, how long
  worktree, document-copy and sandbox setup took, a bounded failure category,
  whether the friend ran OS-confined, and token usage with an explicit
  `usage_unavailable` when a CLI reported none. Friends refused before any
  process launched are counted separately.
- **Round and run summaries.** Each round reports the claims it added by
  severity and the cross-examination state counts; each finished run reports
  its gate decision, whether it hit the round ceiling, and how many claims
  remain unresolved.
- **`afriend resolve` and `afriend export`** now record their activity:
  resolutions by disposition and whether the location could be verified,
  exports by destination and size.

### Fixes

- **A named friend that was left out is now announced.** When `--friend` names
  the agent running afriend and other friends as well, that friend is dropped
  unless `--include-self` is given. The run used to say nothing about it, so a
  review could run with fewer friends than were asked for. It now records
  which friend was left out and how to add it back.
- **`agy` on macOS explains how to sign in.** afriend gives a confined friend
  a private home, and on macOS agy keeps its login in the Keychain and writes
  no token file for that home to copy, so it failed to authenticate whether or
  not it was sandboxed. The remediation and the troubleshooting page now say
  to sign in with `AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1 agy login`, which stores
  the login in a token file, and that `--allow-unsandboxed-friend` does not
  help on a host that has `sandbox-exec`. Signing in this way leaves the
  Keychain login in place.

## 0.18.1

Bug-fix and telemetry patch release.

### Fixes

**Fixed a round-pool livelock on cancellation.** When a friend aborted or was
interrupted while another friend was still queued in `_run_pool`, CPython's
`ThreadPoolExecutor.shutdown(wait=False, cancel_futures=True)` left drained
futures in `CANCELLED` (not `CANCELLED_AND_NOTIFIED`), which
`concurrent.futures.wait()` never marks done, causing the wait loop to spin
indefinitely. `_run_pool` now filters out `f.done()` futures before waiting.

**Fixed a Windows concurrent directory-creation race.** On Windows,
`secure_init_root()` and `_win_walk(..., create=True)` did not catch
`FileExistsError` around `mkdir`, so two simultaneous `afriend chat join`
processes could fail with a non-retryable `storage` error on first run. Both
now handle concurrent `FileExistsError` while still verifying the result is a
real, non-reparse directory.

### Telemetry

- Collapsed `telemetry-otel` into the single optional extra
  `afriend[telemetry]` (`provide-telemetry[otel]>=0.12.0`); base `afriend`
  remains zero-dependency.
- Hardened `afriend.telemetry`: serialized instrument cache access, stopped
  mutating `os.environ` in `init_from_env()`, guarded `trace_span` enter/exit
  against backend errors, and bounded free-form `lens` label cardinality.
- Surfaced telemetry installation and activation state in `afriend doctor`
  (human summary line and `telemetry` key in `--json`).
- Automatically bridged `OPENOBSERVE_URL` (+ optional `OPENOBSERVE_USER` /
  `OPENOBSERVE_PASSWORD` / `OPENOBSERVE_ORG` / `OPENOBSERVE_STREAM`) to OTLP
  defaults when `OTEL_EXPORTER_OTLP_ENDPOINT` is unset.

## 0.18.0

No breaking changes. This release focuses on terminal UX, interactive setup
and claim resolution, findings-first review reports, `agy` macOS Seatbelt
compatibility, and optional `provide-telemetry` instrumentation.

### New

**Interactive setup and claim resolution.** `afriend init -i` walks through
enabling providers, choosing defaults, and reviewing the generated `.afriend/`
files on an interactive terminal before writing anything. `afriend resolve RUN -i`
lets you step through open claims, pick dispositions, and attach evidence
without hand-typing every flag.

**Color and spacing on interactive terminals.** `afriend`, `afriend run`,
`afriend status`, `afriend init -i`, and `afriend resolve -i` now use a shared
TTY palette and cleaner spacing between header, progress, and findings. Pipes,
`--json`, `NO_COLOR`, and `TERM=dumb` stay plain text.

**Optional `provide-telemetry` instrumentation.** Base `afriend` stays
stdlib-only with zero runtime dependencies. Installing `afriend[telemetry]` or
`afriend[telemetry-otel]` and opting in via `AFRIEND_TELEMETRY=1`,
`PROVIDE_TELEMETRY_*`, `PROVIDE_OTLP_*`, or `OTEL_EXPORTER_OTLP_*` emits
structured events, spans, and metrics for runs, rounds, friend dispatches
(runtime, response size, confinement, retries, token usage), and local chat
operations.

**Easier day-to-day CLI navigation.** Bare `afriend status` now finds the
latest run in the current repository when you omit a run ID. `afriend` home
shows `chat` alongside review commands, `run --help` and `chat --help` group
related options, and `afriend resume` / `afriend review` print direct hints
for the matching command or skill.

### Reviews

**Findings come first in `report.md`.** Rendered review reports now open with
the verdict and top findings before detailed provenance and run metadata, so
you see what matters first without scrolling past boilerplate.

**`agy` 1.6.4 works under macOS Seatbelt.** Recent `agy` releases bind an
ephemeral loopback port (`127.0.0.1:0` / `[::1]:0`) for their internal CLI
daemon during startup. The `agy` adapter now opts into
`ephemeral_loopback_listen = true`, allowing loopback bind/listen on port 0
inside `sandbox-exec` while continuing to deny arbitrary outbound traffic.

**Tighter skill routing.** Clarified trigger phrasing for `review`, `status`,
and `configure` skills and updated Codex skill-selection evals to score
committed handoffs cleanly.

### Chat

**Richer `afriend chat watch` display.** Live watch output now highlights
severity, verdict, and alignment badges alongside activity animations so
multi-agent rooms are easier to scan while messages stream in.

### Docs & tooling

- Refreshed the README as **A Friend** with six live terminal recordings
  covering single-artifact review, multi-friend workflow, chat rooms, replay,
  multi-provider runs, and PR export.
- Documented optional telemetry installation and environment variables in
  `docs/installation-troubleshooting.md`.
- Upgraded locked development tooling (`ruff`, `mypy`, `pytest`).

## 0.17.0

Breaking: chat JSON shows public IDs in place of session IDs, the chat store
is upgraded and older versions cannot open it, `chat join --key` refuses short
keys, and `--require-friends` exits `12` when nobody answers. The JSON still
says `afriend.chat/1`, so check scripts that read it.

### Breaking changes

**A chat member can no longer act as another member with the ID it was
shown.** One session ID served as both a member's address and its only proof
of identity, and `peers` and every message showed it. Anyone in a room could
read another member's inbox, reply as it or close its membership. Peers now
have a public `p_` ID for `--to`, `--from` and `--peer`. The `s_` session ID
goes only to the conversation that joined, and is refused as an address.
Processes under the same account can still read the local store directly.

- **JSON output:** `peers` lists `id` instead of `session`, and `sender`,
  `recipient`, `recipients`, `reviewer` and `pending_ids` hold public IDs.
  Your own `join` and `checkin` return both.
- **Store:** it is upgraded on first use. Open conversations keep their
  session IDs, and stored messages show public ones. An older afriend cannot
  open an upgraded store, so update every installation and reload open hosts.
- Session IDs that peers saw before the upgrade still work. Leave and join
  again to replace yours.

**A chat join key must be hard to guess.** Repeating a join with the same key
and arguments returns the member's session ID, so a lost reply can be
recovered. The documented example used `author-1`, which any peer could
repeat to read that member's mail. `chat join --key` now refuses keys under 16
characters with `weak_key` and suggests a random one. Scripts that join with a
short key must change it. Retry keys for messages, tasks and reviews are
unaffected.

**`--require-friends N` exits `12` when nobody answers.** That run exited
`1`, although the help promises `12` for fewer than N answers. Without the
flag it still exits `1`. A run that hits a limit still exits `11`, but its
message now also says when too few required friends answered.

### New

**Find out whether a friend really runs.** `afriend doctor --probe` sends one
small test review through every friend a run would dispatch, confined as a
run confines it, and says which answered and why the others did not. Plain
`afriend doctor` reports readiness, which is only a lookup: five providers
once read `ready` and all five failed when launched. The probe makes real
model calls on your own logins, so it is opt-in. Pass `--pass-env VAR` for a
key your provider reads from the environment.

**OMP profiles are followed.** With `OMP_PROFILE`, `PI_PROFILE` or
`PI_CONFIG_DIR` set, `chat setup` and `skills update` used a directory OMP
was not reading, and an OMP friend ran on the default profile's login and
settings. All three now use the active profile, so a review uses that
profile's account. A confined friend still gets a private copy only.

### Reviews

**A friend no longer reads your home directory.** Confined Codex and Kimi
Code run in a private, empty home. Both look in `~/.agents/skills` as they
start: Codex lost its whole review when a link there pointed elsewhere, and
Kimi Code 2.11 never reached its model. Your own skills are no longer loaded
into a reviewer that is meant to be independent. Pi 1.11 locks its state
directory, which a read-only grant cannot allow, so a confined Pi now gets
private copies of `auth.json` and `models.json` instead.

**Confined friends on macOS can find their provider.** A friend under
`sandbox-exec` could not resolve any hostname: macOS answers name lookups
through the system resolver's socket, which the profile did not allow, so
every OS-confined friend failed with `getaddrinfo ENOTFOUND`. The profile now
allows that socket. It adds no reach beyond the DNS port already allowed.

**A CLI installed as a `.bin` shim script can read itself.** mise's npm
backend and pnpm write `node_modules/.bin/<cli>` as a script rather than a
link, so the package it launches was never granted and Codex died at once
with "Cannot read package config". Such a CLI now gets the one `node_modules`
directory its shim launches from.

**A confined OMP friend uses the login OMP uses.** Once
`$XDG_DATA_HOME/omp` exists, OMP keeps its login database there, but the
friend was given the one in `~/.omp/agent`. It then failed with
`No API key found`, or ran on an old login left behind there. Settings still
come from the agent directory.

**A CLI that starts slowly is no longer refused.** Before using Claude,
Codex, OMP or Pi, afriend runs its `--help` to check that external tools can
be turned off. It gave up after 2 seconds, which OMP often misses on a busy
machine, and reported `capability probe timed out`. The limit is now 15
seconds. Only a CLI that hangs takes longer to report.

**Claude is no longer refused at random on macOS.** The same check sometimes
reported `left a descendant running` because a helper Claude had started was
still exiting. afriend now waits up to 3 seconds for it to go, and still
refuses if something stays. The cleanup after a friend run had the same
fault, which could mark a clean run `[orphans suspected]`; it now waits up to
5 seconds.

**An HTTP friend's answer is no longer lost on a busy machine.** If the
helper process delivered its answer and exited at the wrong moment, the
friend was reported as `endpoint unreachable` and its answer was dropped.

### Chat

**A host no longer gets the same notice twice.** Each repeat could start a
second paid turn. There were two causes:

- Codex, Pi, OpenCode or Antigravity took longer than 8 seconds to confirm a
  notice, and the next `chat listen` sent it again. The listener now stops
  with `delivery_unconfirmed` and leaves the mail unread.
- A listener that stalled past its 20-second lease could send an item its
  replacement had already sent. A listener now takes the item when it picks
  it. If it crashes before sending, the mail stays unread without a notice.

A notice the host refuses is still sent by the next listen, and the Pi and
OpenCode extensions now report a refusal instead of killing the listener. Run
`afriend chat setup --install` to update them.

**`chat setup` writes where each host looks.** It could report `installed`
after writing to a folder the host was not reading:

- With `CODEX_HOME`, `CLAUDE_CONFIG_DIR`, `KIMI_CODE_HOME`,
  `PI_CODING_AGENT_DIR` or `XDG_CONFIG_HOME` set to a relative path, setup now
  reads it from the directory you run it in, as the hosts do. Files it put in
  the default folder before stay there: run `chat setup --uninstall` with the
  variable unset to remove them. Codex's misplaced entry is in `config.toml`
  under the same relative path below your home directory, and has to be
  deleted there.
- `PI_CODING_AGENT_DIR` is now followed for the OMP skill too.
- A configuration directory reached through a symlink, such as a `~/.pi` that
  a dotfile manager created, made every file for that host `unavailable`. It
  is now resolved once, and Codex's `config.toml` may itself be a link. A link
  below the directory is still never written through.

**`chat setup --uninstall` works without the `codex` command.** It exited `1`
whenever `codex` was missing, even with nothing to remove. It now reads
Codex's configuration. When an `afriend-chat` entry remains, it reports
`left behind` with the file and the command to run, and exits `1`. Uninstall
also removes the empty directory each receiver file sat in, which a later
install could mistake for a separately installed skill.

**`doctor --chat` lists every chat host on `PATH`.** It left out a host that
reviews may not use, such as Antigravity without an external-tools grant or a
disabled provider, although chat works with it. Plain `afriend doctor` still
does not look for those, and now says `hosts found` instead of `hosts on PATH`.

**`chat wait --from NAME` refuses a name two peers share.** A second peer
joining under a trusted name could answer a wait meant for the first. `wait`
now stops with an `ambiguous` error, as `listen --from` and `send --to`
already did. Use the peer's `p_` ID to select one.

**Chat works through directories that are links.** Every chat command failed
with a `storage` error when `XDG_STATE_HOME` or the home directory was reached
through a symlink, which on macOS includes `/tmp`. The state directory is now
resolved once, and a link below it is still refused. `chat send --file` failed
for the same reason with `unreadable_file`. It now follows a link only where
every directory above it belongs to root and is writable by nobody else.

**The Codex chat tool states the time limit each action accepts.** Its one
`timeout` input advertised 0-3600 seconds for every action, while `wait`
takes 0-120 and `listen` takes 1-3600, so a model following the schema was
refused. The schema's limits now come from the same values the commands
check. `deadline` gains its 30-day maximum.

**Waiting is cheaper and cleans up better.** `chat wait --thread` re-read
every reply on each poll, and now reads only each responder's first reply. A
wait that ended while the store was busy left the peer showing as listening
for up to two seconds. It now retries for up to a second.

### Documentation

**Each topic is explained in one place.** The README is about half as long
and links to the reference for each subject. The rewrite also corrected
statements about `afriend doctor` exit codes, token usage, profiles, exit code
`11` and why Antigravity needs a grant.

## 0.16.0

**Chat with agents you already have open.** Send a question to one agent,
ask several peers for separate critiques, or broadcast to a room. Replies
stay in the thread. Task handoffs require acceptance, and peer feedback
cannot satisfy an independent review gate. Rooms are local to one OS account.

**See the conversation and the review together.** Run `afriend chat watch`
for room broadcasts or add `--session ID` for your own messages. Add
`--run RUN --details` to follow an independent cross-examination in the
same terminal. Use `--no-motion` or `--plain` for a quieter view.

**Choose when an agent can wake up.** Preview `afriend chat setup`, install
with `--install`, then reload the host. Codex, Claude Code, OMP, Antigravity,
OpenCode, Kimi and Pi support bounded notices. Pi and OpenCode need POSIX.
Delivery starts manual. A notice can trigger a paid turn. Check receivers
with `afriend doctor --chat` and use `--repair` or `--uninstall` on chat setup
to maintain them.

**CI checks both Mac architectures.** GitHub sometimes runs out of macOS
runners. CI now tries both Apple silicon and Intel and retries jobs that
never started, up to four attempts. A release needs a passing Seatbelt test
on at least one pool. A failure on either pool still blocks publication if
the job started. See [the runner availability issue](https://github.com/actions/runner-images/issues/15291).

**CI uses named runner images.** Linux uses `ubuntu-26.04`, macOS uses
`macos-26` and `macos-26-intel`, and Windows uses `windows-2025`. This
keeps the test platform stable when GitHub changes its default images.

## 0.15.0

**A pi context-window overflow is named as one, and not re-sent (#11).** A
prompt larger than the model's context ends pi's turns on `length` and a
failed context recovery, which afriend reported as a stream with no answer.
pi's adapter now declares that recovery failure a `context-overflow` error, so
the friend fails with `prompt exceeded the model's context window (input N
tokens)` and pi's own sentence as the provider error, and is not sent the
larger judging prompt in later rounds. A `length` turn is still never accepted
as an answer.

**A kimi prompt too large to launch is refused, not sent (#12).** kimi takes
its prompt as one argv element, which over Linux's 131072-byte per-argument
cap fails with E2BIG before kimi starts, and the run only warned and
dispatched it again every round. The run preflight now refuses such a friend
before the run directory exists, naming the size, the cap and the way out; the
rest of the roster still runs unless that leaves nobody or fewer than
`--require-friends`. A launch that fails with E2BIG anyway disables the friend
after that round instead of sending it the larger judging prompt.

**A leaked OpenCode server is reported as a suspected orphan.** Stopping
the server joined its output threads but never checked them, so a `setsid()`
descendant still holding its pipes went unreported, and the stream close that
followed could hang the run until that descendant exited. Its output is now
drained like a friend's, and a pump still blocked after the sweep sets
`orphans_suspected`. A server that fails to start now carries its teardown's
verdict into the friend's result, and a leaked one is not retried on a fresh
port or blamed on another process taking the port.

**`afriend skills update --migrate` no longer removes a shared marketplace.**
Migrating Claude Code ran `claude plugin marketplace remove`, which uninstalls
every plugin from that marketplace, at every scope, and deletes their data;
Codex likewise removed any marketplace that listed afriend. A marketplace
serving any other plugin is now never removed or repointed (the host is
skipped with the reason); a same-named checkout marketplace is repointed in
place, keeping project installs; anything else is replaced install-first.
Done steps are undone when a later one fails, a host left without afriend by
a cut-off update is reinstalled by the next one, updates hold one lock, a
timed-out host CLI is stopped with everything it started, and a failed host
is probed again. Copied skill folders record their version, and doctor
reports a copy of unknown version instead of none. Windows: skill-folder
links are repointed with the same move-aside swap as `current`, and a failed
`current` swap puts the old copy back instead of deleting it.

**Reports name the model each friend's CLI said it ran.** The friends table
showed `Codex CLI default (no --model passed; exact model not verified)` even
when the CLI's own output named its model. Each friend row in `run.json` now
records `reported_model` (the names, where they were read, and whether one call
named several), declared per adapter in a `[reported_model]` table: claude's
`modelUsage`, omp's and pi's `turn_end`, kimi's session log, ollama's response,
and codex's session rollout, read before its per-run `CODEX_HOME` is removed;
opencode and agy print none. The friends table shows requested and reported
side by side and flags a real difference; findings, verdicts, `afriend export`
and `afriend status` attribute friends with it, e.g. `omp/security
(gemini-4-neon)`. The name is the CLI's claim, not proof of the backend model,
and qualification still compares requested identifiers. Older runs show `not
recorded`.

**A run stopped by a ceiling or a signal no longer says to resume it.**
`--max-calls`, `--max-wall-clock`, `--max-loop-iterations` and signal stops
gave `resume` as the next action, but each writes a terminal run that
`afriend run --resume` refuses. Like `--max-tokens`, they now give `retry`, and
the stop message, `afriend status` (`next_step`) and report.md say what works
instead: a new run with a higher value of the flag that stopped it, naming the
value, or after a signal the same review again.

**A confined OpenCode friend no longer gets the 32768–60999 port range.**
`opencode run --standalone` started its own server on a random loopback port,
so on Linux its adapter admitted the kernel's whole ephemeral range, and
Landlock cannot tie a range to loopback: every loopback and LAN service in it
was reachable, and each run recorded a `network:` downgrade saying so. afriend
now starts that server itself (`opencode serve --stdio --hostname 127.0.0.1
--port N`, the launch `--standalone` makes) on a free loopback port it chooses,
runs `opencode run --server http://127.0.0.1:N` against it, and admits only
port N. The server runs under the friend's own sandbox and environment, since
it is what runs the model's tools, with a fresh random `OPENCODE_PASSWORD`, and
is stopped when the friend ends, times out or is aborted (stdin closed, then its
process group or Job Object swept). If another process takes the chosen port
before the server binds it, a fresh port is tried, three in all, with the
sandbox rebuilt for each so only the bound port is admitted. The downgrade note and the adapter's
`sandbox.loopback_ephemeral_ports` key are gone, `allowed_port_ranges` is now
empty for OpenCode rows, and on macOS the Seatbelt profile re-allows port N on
localhost and lets the server bind and accept there (now run for real on
macOS CI, below). OpenCode's output schema stays `prompt-only`: the server's HTTP API has
no output-format field on any prompt or generate route, which the adapter now
records (#16).

**The macOS Seatbelt profile now runs for real in CI.** Until now only the
profile's text was tested; nothing had run it on a Mac. The macOS CI job now
runs a small probe under `sandbox-exec` with the exact profile afriend
generates and requires every case to pass, not skip: a config mask denies
reads and writes while the file afriend staged under it stays readable;
loopback TCP is denied except on a port re-allowed there (`--allow-port`,
`providers set-ports`, a loopback proxy in the friend's environment), and a
port allowed on any host stays closed on localhost; OpenCode's afriend-started
server binds and accepts on its chosen port, and on no other, and the friend
reaches it; and a UDP datagram to a loopback port nobody allowed is not
delivered, while one to a re-allowed port is (#18).

**Resume rebuilds a recovered judging round from the judges' raw output.**
When `afriend run --resume` recovers an interrupted judging round, it now
re-reads each judge's captured `.raw` output through the same parsing, salvage
and screening a live round uses, instead of counting the saved parsed batch.
The digest checks still run first. A saved batch that disagrees with the
rebuild is refused, and raw output that no longer parses is treated the same
way: that judge counts as failed for the round, with a downgrade naming it.
A recovered judge whose answer needed salvage now records the same salvage
downgrade the live round did. A batch beside a failed judge is still refused
outright (#17).
**A confined friend on Linux can no longer send UDP or other non-TCP traffic
(#19).** Landlock rules TCP connect only, so a datagram from a bwrap-confined
friend reached host loopback services and any host on any port -- and so did
an SCTP stream, which a probe connected to 127.0.0.1 past the TCP filter.
The Landlock launcher now also installs a seccomp-BPF filter, built in pure
Python, on x86_64 and aarch64: `socket()` for UDP, raw, ICMP, SCTP and every
family other than TCP, UNIX and netlink fails with `EACCES`, io_uring (which
can create sockets the filter cannot see) is refused, and so is every
syscall of a foreign ABI (i386, x32). DNS keeps working because the launcher
sets `RES_OPTIONS=use-vc`, which sends glibc's queries -- and node's, bun's
and a cgo Go binary's -- over TCP to the already allowed port 53; measured
inside the real sandbox with `getent`, Python, node, bun and Go, and with a
pi review. Codex is a static musl binary whose resolver can only use UDP
(under the full filter it loops on "waiting for network"), so it runs in its
own network namespace instead (`bwrap --unshare-net`) with the full filter
on: a helper inside opens a listening socket on the namespace's loopback and
hands it out, and the launcher serves HTTP CONNECT on it to codex's allowed
ports only, resolving names on the host. Nothing else codex sends -- UDP,
direct TCP, host abstract sockets -- leaves the namespace; measured with a
codex review, which answered through the proxy. The proxy refuses targets
that resolve to loopback, link-local (cloud metadata), unspecified or
multicast addresses, connecting only to the address it checked; LAN and
private addresses on allowed ports stay reachable. It serves at most 64
connections at once and gives a client 10 seconds to send its request.
UDP is never kept for codex: without a system `python3` for the helper, or
with a proxy in codex's own environment, codex runs under the full filter
if that proxy is named by IP address or `localhost` (it then looks up no
name itself) and is refused before it starts otherwise. Adapter keys:
`[sandbox] udp_resolver` and `honors_https_proxy`. Each bwrap friend's
`non_tcp_egress` in run.json (`seccomp`, `netns-proxy` or `unfiltered`)
records what applied,
report.md's egress line states it in words in place of the old "UDP and other
non-TCP traffic is not filtered", and `afriend doctor` prints `non_tcp=...`.
A kernel without seccomp filters, another CPU, or a run recorded before this
change keeps the old line.
**A friend that stops itself at its own deadline is reported as a timeout.**
omp and agy get afriend's `--timeout` on their own deadline flag
(`--max-time`, `--print-timeout`). When omp's fired it aborted its last turn
with "Deadline exceeded" and exited 1 with an empty stderr, and the report
said only `failed: exit 1`. A failure at or past that deadline that carries
the CLI's own deadline message (adapter key `internal_timeout_error`; omp's
"Deadline exceeded") now reads `timeout: the CLI stopped itself at its own
--max-time 900s deadline (exit 1)`, says that rerunning unchanged will likely
time out again, and omp's row also carries `provider: Deadline exceeded`. A
late failure without that message, such as a crash, keeps its own reason with
the elapsed time added; agy declares no message yet (#21).

**A confined agy signs in again on Linux.** The sandbox has no D-Bus session
bus, so agy cannot reach the desktop keyring and falls back to its token file,
`~/.gemini/antigravity-cli/antigravity-oauth-token`. afriend seeded only
`antigravity-oauth-token-unified`, so a confined agy failed with
`authentication required` while `agy` worked in the operator's shell. That
file is now seeded, with `-unified` copied under its name when it is the only
one present. The session bus is still not passed in: any client on it can read
every unlocked keyring secret and start processes outside the sandbox (#21).

**The Claude skill-selection eval grades `/afriend:` selectors.** Claude
Code expands a typed slash selector itself, so it is never a Skill tool call,
and the first live run of the slash cases scored all seven 0.00 while each had
loaded and followed the right skill. That failure also stopped
`make eval-claude` before its checker ran. Selector cases now use an `llm`
grader, and `scripts/check_eval_skill_selection.py` reads the selection from
the kept session transcript, counting it only when the command and the
skill's own load agree. Live on Claude Code 2.1.353: 18 of 18 cases scored
1.00 and all 13 positive cases selected the expected skill in all 26 runs
(#21).

**The Twine publication test no longer times out on a cold uv cache.** It
ran `uvx --from twine==7.0.0` inside each 60 s upload, and the suite points
XDG_CACHE_HOME at a fresh directory per test, so a machine without
UV_CACHE_DIR set downloaded Twine again inside every upload. Twine is now
installed once per session from the real cache and each timed upload talks
only to the loopback index (#21).
**A run can be capped in tokens (#22).** `afriend run --max-tokens N` joins
`--max-calls` and `--max-wall-clock`: before each round the run adds the tokens
spent so far to that round's estimate (the startup history estimate for a
critique round, otherwise this run's own tokens per call), and a round that
would cross `N` is not started -- the run stops with exit 11 and `max-tokens`
as its stop reason -- and a run whose calls together spent more than `N` stops
the same way after its last round, so it never ends exit 0 over its budget.
It is a dispatch cutoff, not a hard cap: calls already running finish, so
actual spend can exceed `N`, and `token_budget.overshoot` says by how much. That stop cannot be resumed, so its next action is
`retry`: start a new run with a higher `--max-tokens`, or with none, as the
stop message, `afriend status` and the report say. A run halted for the
orchestrator resumes with both the budget and what was already spent. With no estimate yet (a first run with no history) the round runs and
the report says it was unchecked. `max_tokens` can be saved in a profile, and
`afriend providers set-run-max-tokens N` sets every run's default (flag beats
profile beats user default). `afriend providers set-max-tokens pi 1500000`
sets a per-run cutoff of 1.5M tokens for pi, one total shared by all pi
friends: once they have used it together, no new pi call starts, recorded as a
downgrade naming the provider and its total, and a resume counts what they
spent before it, recovered judges included. Calls already running finish, so
a provider can end past its cutoff; run.json and the report show its actual
spend beside the cap and the overshoot. Both caps live in user configuration only.
`afriend doctor`, the home screen, `run.json` (`token_budget`) and `report.md`
show the effective budget. A call in flight cannot be stopped, since CLIs
report usage when they finish; tokens, not money; and a friend with no or
partial usage counts what it reported, labelled as an estimate.

**Critique friends can be asked for at most N tool calls, and judging can run
at its own effort (#20).** Two per-round controls, each declared per provider
in its adapter's `[rounds]` table and overridable per run or profile:
`critique_tool_budget` (`--critique-tool-budget N`, `0` for none) adds one
sentence to the critique prompt asking the friend to answer after `N` tool
calls -- guidance, since pi has no turn cap -- and `judging_effort`
(`--judging-effort LEVEL`, `inherit` for none) sets the effort of judging
rounds only, without changing a judge's ledger identity. Measured on pi 1.4.0
with kimi-k3-1-pro and glm-5-4: in repo scope the budget cut critique tokens by
about 89% (a 127 KB diff fell from 5.43M and 2.47M tokens to 0.43M and 0.39M,
and the 45-turn timeout went away) while friend-eval recall stayed at 5 of 21
against a 5.25 baseline mean. Neither is on by default, so reviews stay
thorough: the eval gives a friend nothing to explore, and on the large diff the
budgeted friends raised fewer findings (5 and 4 against 5 and 7).
`--judging-effort low` cut glm's judging output per verdict by 85% with 20 of
21 paired verdicts unchanged, but whole runs saved only about 5% because pi
runs kimi-k3-1-pro at `off` regardless, so no adapter sets it by default. The
full tables are in `references/modes.md` under "Per-round cost controls".

| eval arm (doc scope, crossexam) | runs | recall of 21 | mean tokens | glm judge output per verdict |
|---|---|---|---|---|
| defaults | 4 | 6, 6, 3, 6 | 107,900 | 1,468 |
| `--judging-effort low` | 3 | 5, 2, 2 | 102,900 | 221 |
| `--judging-effort low --critique-tool-budget 8` | 3 | 5, 5, 5 | 116,900 | 221 |
**`afriend skills` keeps host harnesses on the CLI's version of its skills
(#23).** Upgrading the CLI used to leave each host loading whatever skills it
was pointed at, often a git checkout, so the two drifted. `afriend skills`
lists Claude Code, Codex, Kimi Code, OpenCode, pi and omp: whether afriend is
installed, its version, where it loads from and whether that matches the CLI.
`afriend skills update` refreshes only hosts that already have afriend, from
the installed CLI's own copy: the wheel now ships the host manifests, and the
payload is written to `$XDG_DATA_HOME/afriend/plugins/versions/...` with a
`current` pointer switched only once a version is whole. Each host is
refreshed with its own mechanism (`claude plugin` and `codex plugin`
commands; Kimi Code's managed copy; the skill folders of the others). A host
loading from a checkout or another source is left alone, with the reason,
until `--migrate`; `--dry-run` prints every command and file change and runs
none; every host's outcome, failures included, is reported, also as
`--json`. `afriend doctor` and bare `afriend` add one line when an installed
host is behind (`AFRIEND_SKILLS_CHECK=0` skips that check). Host manifests are
now edited in `src/afriend/assets/manifests/` and projected to `plugins/` by
`make plugin-sync-copy`.

## 0.14.0

**Bare `afriend` shows a home screen instead of a usage line.** It lists each
friend on this machine with a short label (`ready`, `needs model`, `blocked`,
`host`, `off`, `missing`), its schema, read-only and model for the ready ones
and the fix for the rest, then what a plain `afriend run FILE` would dispatch
(or why it would refuse) and the main commands. It reads the same probe as
`afriend doctor`, calls no model and always exits 0, even when the
configuration does not load (it shows the problem instead); `afriend --json`
prints the same as JSON, and `afriend -h` now describes every subcommand. On
a machine where only the host is usable it names the fresh host worker a run
would use. `afriend doctor` still prints its readiness table when the default
review profile does not resolve (for instance, one granting a removed
provider), and reports that refusal as the run check.

**`afriend status` suggests `resume` only for a run that can resume.** A run
whose writer died mid-round leaves no checkpoint `afriend run --resume`
accepts, so its next action is now `retry` (run the review again) rather than
a resume that would be refused.

**The egress hint names the configured endpoint's port when the error does
not.** codex, opencode and kimi report a refused connection without a port
(measured under the real Landlock launcher: opencode 2.5.1's `EACCES: Was
there a typo in the url or port?`, kimi 2.5.0's `APIConnectionError`), so a
confined friend pointed at a self-hosted endpoint failed with no hint. afriend
now reads the endpoint the friend's own configuration names for its model and,
when that port is outside the allowlist, records it (`blocked_ports_source:
"config"`) and says so in the hint. Advice only, as before: nothing is
widened.

**A cut ollama prompt is a run downgrade.** ollama silently truncates a prompt
longer than the model's context window to about half of it, and only its
server log says so; the friend then reviewed part of the artifact and the run
read like any other. Measured with ollama 0.32.14: a 4719-token prompt came
back with `prompt_eval_count` 2050. afriend now records a downgrade naming the
friend when the count is too small for the prompt (more than six characters a
token), in critique and judging rounds, with the fix (`num_ctx` or
`OLLAMA_CONTEXT_LENGTH`). It is a heuristic calibrated on English and can miss
a cut: densely tokenized text (CJK prose, symbol-heavy code) cut in half can
still read under six characters a token, so the absence of a downgrade is not
proof the whole prompt was read.

**kimi's token usage counts only per-turn records.** The `[usage]` table can
now name a `scope_field` and `scope`; kimi's reads `usageScope = "turn"`, so a
session or cumulative `usage.record` a later kimi writes beside the per-turn
ones is skipped instead of double-counted. A record without `usageScope` is
still read.

**An end-to-end test proves a hostile repository's configuration stays out.**
`afriend run --repo` against a repository committing `opencode.json`,
`.opencode/opencode.json`, `.mcp.json` and `.kimi-code/mcp.json`, beside
user-level MCP servers, a plugin, a kimi hook and `OPENCODE_CONFIG` /
`OPENCODE_CONFIG_CONTENT` layers: offline doubles of both CLIs, applying the
measured discovery rules to the environment afriend hands them, report that
nothing loads -- unconfined, and confined under bubblewrap. Granted, the same
doubles report every source, so the test would notice a regression. (opencode
has no read-only mode and is always held to doc scope, so the repository's
files never reach its working directory in the first place.)

**`afriend doctor --profile NAME --mode MODE`.** Doctor answered only for a
plain run -- the default profile and its mode -- so its exit could differ from
the run the user meant: a "trusted" profile granting agy, or a judging mode on
a machine where only the host is ready. Both flags now feed the same roster
resolution `run` uses; the exit code, the `run:` line (which names the exact
command it answers for) and the table's grant column follow that run. An
unknown profile is the usage error (exit 2) run would give.

**Kimi Code is detected as the host from the process chain.** It exports no
environment marker, so afriend run from a Kimi Code agent used to treat kimi
as an independent friend unless `--host-provider kimi` was passed. When no
marker matches, afriend now walks its parent processes (`/proc` on Linux,
`ps` on macOS; skipped on Windows) for a process named `kimi-code` -- the
title Kimi Code gives itself -- or one running its npm package. Verified with
kimi 2.5.0's own Bash tool driven by a local stub endpoint: the chain showed
`kimi-code` as the parent and the host came out as `kimi`. An explicit
`--host-provider` is never overridden, and only providers without a marker
are looked for.

**A repository can no longer start MCP servers in a confined agy.** agy
starts servers from the reviewed repository's `.agents/` and `.agent/`
directories. The OS sandbox now masks `.agents/`, `.agent/`, `_agents/` and
`_agent/` in the friend's workspace (an empty read-only tmpfs under bwrap, a
read deny under sandbox-exec), binding afriend's staged reviewer agent back
in, whether or not agy holds a grant. Measured with canaries in two one-word
live turns: unmasked, both repository servers started; masked, neither did.
agy still needs an external-tools grant: its own built-in messaging,
scheduling, web, browser and image tools cannot be turned off.

**A resume uses exactly the grants its run recorded.** It used to repeat the
run-flag grants, re-read the user configuration (so a grant made after the run
started applied to it) and drop a profile's grants (so a run granted agy by
its profile could not be resumed). Now every recorded grant is restored,
whatever its source, and nothing else: run-flag grants must still be repeated,
and a recorded user-configuration or profile grant is kept only while that
source still holds it -- run.json is the record, never the authority. The
resume prints the grants it restored. This also fixes the resumed dispatch
losing the user's and the run's `--allow-port` egress ports, which the
re-validated policy used to replace.

**Kimi Code: a repository's AGENTS.md and skills do not reach the model.**
Measured on kimi 2.5.0 against a local stub endpoint that recorded each
request: canary text in the repository's `AGENTS.md`, `.kimi-code/AGENTS.md`,
nested `AGENTS.md`, `.agents/skills/` and `~/.agents/` appeared in the default
agent's request and in none of the staged reviewer's, before or after a tool
call. kimi fills `${agents_md}` and `${skills}` only where an agent file names
them; a test now pins that the reviewer names no placeholder and no Skill tool.

**OpenCode's system-wide configuration is masked, or refused.** OpenCode
always loads `/etc/opencode` (macOS `/Library/Application Support/opencode`,
Windows `C:\ProgramData\opencode`), and the private configuration did not
replace it: a canary MCP server placed there still started. A confined,
denied OpenCode friend now gets that directory covered by an empty tmpfs
(bwrap) or a read deny (sandbox-exec) -- the canary no longer starts. With no
OS sandbox, a non-empty directory there makes OpenCode need a grant again, and
the refusal names the directory; a symbolic link there is refused even
confined. `SandboxPolicy.mask_paths` is the new, general mechanism.

**OpenCode and Kimi Code no longer need an external-tools grant.** Both used
to be `external_tools = "uncontrolled"`, so every run naming them needed
`--allow-external-tools`: the artifact under review is untrusted text and could
steer the friend into the user's MCP servers with the user's credentials. A new
adapter value, `isolated-config`, marks a provider afriend denies by launching
it on a private configuration, confined or not. OpenCode runs on a private
`OPENCODE_CONFIG_DIR` seeded with only the provider, model and auth keys of the
user's config (`{file:}` references inlined), with
`OPENCODE_DISABLE_PROJECT_CONFIG=1` and `OPENCODE_DISABLE_CLAUDE_CODE=1`, and
without `OPENCODE_CONFIG` / `OPENCODE_CONFIG_CONTENT`. Kimi Code's private
`KIMI_CODE_HOME` copy now drops `[[hooks]]`, and the friend runs with
`KIMI_CODE_TRUST_WORKSPACE=0`, so a repository's `.mcp.json` and
`.kimi-code/mcp.json` servers are skipped. Both were measured with canary MCP
servers, plugins and hooks in user and repository configuration (OpenCode
2.5.1, Kimi Code 2.5.0): none started. Antigravity stays `uncontrolled`: agy
1.6.1 starts MCP servers from `~/.gemini` and from the reviewed repository's
`.agents/` / `.agent/`, and no flag or `--settings` key turns them or its
built-in web, browser and messaging tools off.

**Standing external-tool grants.** `afriend providers allow-external-tools
NAME` / `deny-external-tools NAME` record a per-provider grant in the user's
provider configuration, and a custom review profile takes
`allow_external_tools = ["NAME"]` (`afriend profiles create|update
--allow-external-tools NAME`, `--no-external-tools`), so a "trusted" profile can
grant what the default does not. Neither is read from the reviewed repository,
`*` stays a run flag, and `--allow-external-tools` still applies per run; grants
are unioned and each records its source. `afriend doctor` and `afriend providers
list` show the effective grant and its source; run.json adds
`external_tool_grant_sources` and report.md names the source beside each
allowed provider. A resumed run checks its run-flag grants as before. The
review skill says the host never grants external tools on the user's behalf.

**`afriend doctor` exits with the code a plain `afriend run` would.** It
counted every ready provider as usable, so a roster file naming only
unavailable providers, beside some other ready provider, got exit 0 from
doctor and exit 3 from run. Doctor now resolves the roster run would use --
roster file, default profile, provider defaults, host exclusion and host-only
fallback, standing grants -- and exits with run's code: `0`, `3`, or `2` for a
usage or authority refusal. A `run:` line (`run_check` in `--json`) names the
friends or the refusal; the per-provider table is unchanged.

**An Antigravity agent is detected as the host.** agy's agent exports
`ANTIGRAVITY_CONVERSATION_ID` and `ANTIGRAVITY_TRAJECTORY_ID` into the commands
it runs, so `afriend run` from an agy agent excludes agy without
`--host-provider`. Kimi Code exports no variable of its own (see the
process-chain detection above).

**Every host harness is treated the same, and a host-only machine still gets
a review.** Codex used to be the one host included in its own roster by
default (as an advisory friend); every other host was left out. Now one rule
applies under Claude Code, Codex, OpenCode, oh-my-pi, Kimi Code, Antigravity
and the rest: the host is excluded by default, `--include-self` adds it as an
advisory friend, and `--exclude-self` keeps strict exclusion. When the host's
own provider is the only one ready (or every `--friend` names it), `--mode
report` no longer stops with "no usable friends": it runs a fresh worker of
that provider -- the existing `--fresh-host-worker` semantics, a separate
execution with its shared provider family disclosed -- and records a
`host-only fallback:` downgrade in run.json and report.md. `crossexam`, `gate`
and `loop` still refuse with exit 3 before a run directory exists, and the
refusal now names the ways out for that host: another provider, two fresh host
workers under `--qualification-policy distinct-sessions`, or `--mode report`.
`afriend doctor` reports `host_only_fallback` and exits 0 on such a machine
-- unless the user-level roster file names no host entry, since a configured
roster is a deliberate selection that `run` keeps; doctor then reports
`host_only_fallback_blocked` with the reason and exits 3. When a roster file or
`--friend` list has nothing ready but the host's provider is, the refusal now
names `--friend HOST:LENS --fresh-host-worker` (or the `distinct-sessions` pair
for judging modes) and the roster to fix.
`afriend init` writes the host's provider instead of claiming no CLI is on
PATH, and the guided setup preview describes the host the same way for every
harness. Runs recorded before `effective_include_self` existed still resume
under the old Codex default. The skills, references, README and plugin
manifests now describe the host neutrally rather than as Codex, and name each
skill in both hosts' forms -- `/afriend:review` in Claude Code, `$afriend:review`
in Codex.

**Findings can be posted to a pull or merge request.** New read-only `afriend
export <run-id-or-path>` prints a finished run (any mode) as
`afriend.review-export/1` JSON: one entry per final claim with the friends who
raised it, its state, the parsed `path`/`line`, a `placement` hint, and a
`body_markdown` that is the same for every friend; plus a `summary_markdown` for
the whole review. Text the friends wrote is escaped so it cannot mention users,
link issues, inject HTML or images, and each part fits a GitHub comment. New runs
record the `base_commit` and `base_dirty` the snapshot was taken on, so a host can
check that a finding's lines still match the PR/MR head. afriend itself stays
unaware of GitHub and GitLab: the review skills teach the host agent that posting
is an offer, made once and only in a PR/MR context (the user's own open PR/MR for
the reviewed branch included), naming the PR/MR and how many comments go where,
and acted on only after an explicit yes. See
`references/code-review-export.md`.

**Every friend run records the tokens it used (#6).** A new `[usage]` table in
each adapter says where that CLI's own output reports token counts, and the
runner sums every matching event: claude's result object, codex's
`turn.completed`, pi's and omp's `turn_end`, opencode's `step_finish`
`part.tokens`, agy's `result.usage`, ollama's `prompt_eval_count` and
`eval_count`, and the `usage.record` events in the session log kimi's stdout
names, each read off a captured fixture. Each friend row in run.json and its `.meta` gets
`usage` (`input_tokens`, `cache_read_tokens` as a subset of input,
`output_tokens`, `total_tokens`) or `null` with `usage_unavailable`; a reported
zero stays zero. A finished run's `token_usage` holds overall and per-friend
sums and says whether they are complete, and report.md gains a Token usage
section. The fields are optional, so runs written before them still load.

**The startup roster now predicts each friend's token usage (#7).** Below
`friends ready:`, `afriend run` prints an informational estimate per friend and
a total, built from the usage of round-1 runs that answered in your own run
store (a failed, timed-out or zero-token run is not a sample): the median
tokens-per-artifact-byte of the most recent matching runs, keyed by cli, model,
lens, effort and scope, times this artifact's size. It needs three past runs of
that exact friend, falls back to three of the same cli and model and says so,
and otherwise prints "no estimate yet". The scan reads at most the 50 most
recent runs, skips anything unreadable, foreign or implausible (a hand-edited
token count too large to divide), never blocks and never prompts. run.json now records `artifact_bytes` for the estimate to divide by.

**Token usage now records reasoning tokens and turns (#8).** Where the CLI
reports them: codex `reasoning_output_tokens`, pi `message.usage.reasoning` and
one turn per `turn_end`, claude `usage.output_tokens_details.thinking_tokens` and
`num_turns`, agy `thinking_tokens` and `num_turns`, opencode
`part.tokens.reasoning`. Both are additive keys on the
usage record, absent rather than zero when not reported, so runs written before
them still load everywhere. report.md's Token usage table gains the two columns.

**A missing usage event is now named (#8).** When a CLI that reports usage never
printed the event carrying it, the friend row's `usage_unavailable` says "no
'step_finish' event in this output" (or `turn.completed`, `turn_end`), not the
generic "no token usage reported". This is the common case for opencode: in the
author's store 75 of 88 opencode runs had no `step_finish`. All 75 predate
opencode 2.5.1; the CLI exited 0 right after its answer, and afriend, which has
no early stop for opencode, did not cut the stream. The 10 runs on 2.5.1 all
have it.

**Token estimates are ranges (#8).** The startup roster prints the first to
third quartile of the matching past runs, for example `~2,100–9,800 tokens
(12 past runs)`, instead of the median alone; one figure shows when the samples
agree. Tokens per artifact byte vary by 18 to 23x between runs, so a point
estimate claimed precision it did not have. Quartiles rather than p10 to p90:
replayed against the author's store (752 predictions), they held the actual
figure 44% of the time at a median spread of 2.9x, where p10 to p90 held it 69%
at 8.0x. The total is the sum of each friend's range. The minimum of three
samples and the cli+model fallback are unchanged.

**A judge's verdicts in the wrong container are re-read instead of discarded
(#8).** In a store of 408 runs, the main judging contract failure was "no
'verdicts' array", mostly pi and kimi on Verda. The judge prompt now ends by
restating that the reply is one `{"verdicts":[...]}` object. When a round still
fails, a deterministic step re-reads the same answer, with no model call, and
accepts only a lone JSON document (the whole answer or its single fenced
block) that is a non-empty list of verdict objects, `{"verdict": [...]}` with no
other key, or one verdict object. The objects are not edited, the unchanged
verdict validation decides, and nothing is filled in. A salvaged round records
a downgrade in run.json and report.md naming the judge and the shape.

**Each friend's output guarantees are stated, and closed where the CLI
allows.** `afriend doctor` prints `schema=`, `effort=` and `usage=` per
provider, every friend row in run.json records `guarantees`, and report.md
gains an Output guarantees table: whether the answer's JSON schema was
`enforced` by the CLI or only in the prompt (`prompt-only`), and whether a
requested effort went to a `native` control, was `verified` against the level
the CLI reported, or was a `mismatch`. Measured against the installed CLIs and
closed where they allow it:

- ollama now receives the round's JSON schema as the request's `format` and an
  explicit effort as `think` (`off`, `low`, `medium`, `high`, `max`); it
  refuses a level it does not know and any thinking level for a model without
  thinking.
- pi's `--thinking` accepts any value with a warning, so its effort is now
  `reported`: afriend reads the level from `message.thinkingLevel` and records
  a mismatch. A live run asking pi on `verda/kimi-k3-1-pro` for `high` ran at
  `off`, because pi's catalog lists that model without thinking.
- opencode's effort is its model variant: `--model provider/model --effort
  high` sends `provider/model#high`. It needs an explicit model, and opencode
  refuses a variant the model lacks before any model call.
- Not possible with the installed versions, and recorded in each adapter: an
  output schema for pi 1.4.0, kimi 2.5.0 and `opencode run` 2.5.1 (opencode's
  server API has one, but `run` does not expose it), and an effort control for
  kimi 2.5.0.

`cheap` and `thorough` presets now leave opencode and ollama alone, because
their levels depend on the model; give them an explicit effort.

**A friend that gave no answer is reported as that.** A failure now reads
`no answer: ...` when the output held no answer at all, with the reason where
the CLI states one: `its last turn stopped on 'length' (the model hit its
output or context-length limit)`, `the friend printed nothing`, or ollama's
empty response with its `done_reason`. These used to be reported as whatever
the CLI's own wrapper lacked, such as "payload has no 'verdicts' array"; in
the author's store 15 of 22 such failures were pi judges with no answer.

**A judging batch saved beside a failed judge is refused on resume.** A
crossexam saves a verdict batch only for a judge that answered, but recovery
accepted one sitting beside a failed judge's row, so a file placed there
became verdicts. Recovery now refuses it, on both the normal and the
interrupted-commit path. The batch digests corroborate a batch against crashes
and stray edits; they do not authenticate it. Rebuilding verdicts from the
judge's raw output is tracked in #17.

**Confined friends can no longer reach cloud metadata, host loopback services
or the X server.** Network egress of an OS-confined friend is now a TCP port
allowlist: 443 and 53, plus the port of any proxy in the friend's own
environment, plus ports the operator configures. On Linux, where bwrap shares
the host network, a Landlock ruleset applied before bwrap enforces it (ABI 4+)
and, from ABI 6, also scopes abstract UNIX sockets and signals -- measured: the
X server's abstract `@/tmp/.X11-unix/X0` socket, which a probe inside the old
policy connected to, now gets EPERM, and `169.254.169.254:80` and
`127.0.0.1:22` get EACCES. A kernel without Landlock still runs the friend and
records a `network:` downgrade naming what stays reachable. On macOS the
Seatbelt profile's blanket `(remote ip "*:*")` is replaced by per-port allows
before the existing localhost deny; a port the operator allows is re-allowed
on localhost too, so `--allow-port 11434` reaches a local ollama. Landlock
filters TCP only: on Linux, UDP and other non-TCP traffic is not checked, and
each friend's egress line in report.md says so. OpenCode's adapter admits the
kernel's ephemeral port range on Linux, because `run --standalone` talks to
its own random-port loopback server (opencode 2.5.1 starts it with `--port 0`
and offers no way to fix the port); Landlock cannot tie that range to
loopback, so an OpenCode friend reaches any host's services in it, and the
run records that as a `network:` downgrade. New: `afriend providers set-ports NAME PORTS` /
`clear-ports`, `set-default-ports` / `clear-default-ports`, and `afriend run
--allow-port PORT`; each friend's `network_egress`, `allowed_ports` and
`allowed_port_ranges` are recorded in run.json and report.md (which names
the round a friend's allowlist changed in, when a resume ran it under other
ports), and `afriend doctor` prints the host's egress mechanism. The troubleshooting reference no
longer claims cloud credentials were removed: key *files* were, metadata
credentials were not until now, and any host on an allowed port -- the model
provider included -- is still reachable.

**A friend that failed on a blocked port now says which port and how to allow
it.** When an OS-confined friend fails and its own error names a TCP connect
refused by permission on a port outside its allowlist (Node's `connect EACCES
host:8080`, reqwest's `tcp connect error: Permission denied (os error 13)`
with its URL, urllib3/requests, aiohttp, `curl -v`, and the macOS `EPERM`
spellings), the friend's run.json row gains `blocked_ports`, and its status in
report.md and `afriend status` adds `network: a connection to port 8080 was
blocked by the egress policy; allow it with --allow-port 8080 (this run) or
afriend providers set-ports <provider> 8080 (kept)`, with a cloud-metadata
warning for port 80. Because `set-ports` replaces a provider's list, the kept
command also names the ports that provider already had configured (recorded
as `provider_ports`), so following it drops nothing. Only the digits come from the friend's output; a port
that was already allowed is never suggested. Nothing is allowed automatically:
the review skill now tells the host agent to ask the user, name the port and
provider, and start a new run on a yes. Clients that print no port (Python's
bare `socket`, httpx, codex, opencode, quiet curl) give no hint. Runs without
the field load as before.

**Kimi Code joins the friend roster.** The new `kimi` adapter drives Kimi Code
CLI 2.5.0 (`@moonshot-ai/kimi-code`) in prompt mode and reads its
`stream-json` output. A digest-pinned reviewer profile is staged into the
friend's workspace and passed with `--agent-file`; its `Read`/`Grep`/`Glob`
allowlist was measured to block writes but not reads, so kimi runs under OS
confinement with a read-only working directory and a per-run `KIMI_CODE_HOME`
seeded from the operator's `config.toml`, so nothing it writes reaches the
config kimi's next launch reads. Its external tools are denied by that private
configuration, so it needs no grant (see above). Auth failures are classified from the
CLI's own stderr. kimi has no stdin prompt path, so its prompt travels in argv
and large prompts carry the E2BIG warning (and, on Windows, a warning at the
32,767-character command line cap); it has no effort flag, and afriend
deliberately never runs `kimi provider list --json`, which prints API keys.
Verified live against Verda's OpenAI-compatible endpoint with `kimi-k3` and
`kimi-k3-1-pro`, in report and crossexam modes.

**npm global installs whose `bin/` links into the package now run confined.**
The sandbox grants the npm package root an executable script resolves inside
(the innermost `node_modules/[@scope/]<package>` with a `package.json`), so a
CLI's own dependencies are readable without widening the grant past that one
package. Layouts that hoist dependencies beside the package (bun or yarn
global, pnpm's store, a local `npm i`) are not covered yet.

**Packaging.** Both alias distributions ship the LICENSE, the package
declares Windows support, and the package and plugin metadata name Tim
Perkins as author and copyright holder.

**Internal planning docs and the design spec removed.** The implementation
plans, review records, verification reports, feature design specs and the
original design spec were working notes, not user documentation, and are no
longer in the tree. Code comments and test docstrings no longer cite its
section numbers. The friend eval keeps the one revision it needs as
`evals/friends/spec-v2.md`, checked against its recorded digest, and no longer
reads git history.

**The evals live in one place, and none ships in the plugin.** The
skill-selection cases, `expectations.json`, the Codex image and the boundary
catalogue moved from `plugins/afriend/evals/` and the top of `evals/` to
`evals/skill-selection/`, beside the friend eval in `evals/friends/`. A
marketplace install copies `plugins/afriend` whole, so it no longer carries
eval cases. `claude plugin eval` reads cases from below the plugin it loads, so
`make eval-claude` now runs `scripts/run_claude_skill_eval.py`, which stages a
copy of the plugin with the cases beside it under the gitignored
`evals/skill-selection/results/`, and the checker reads
`evals/skill-selection/results/claude`.

**Git setup shares one deadline; teardown keeps its own.** The snapshot's git
calls (rev-parse, config, read-tree, `add -A`, write-tree, commit-tree) each
got the whole timeout afresh, and a round's `worktree add`s did too, so a
wedged filesystem could hold setup for several times the ceiling; the
snapshot also never consulted the abort event, so SIGTERM during `git add -A`
was ignored. Each sequence now shares one deadline (at most 600 s, and for a
round's worktrees at most its largest friend timeout) and stops on abort.
`git worktree remove` no longer inherits that budget: it was cut to the
round's remaining wall clock, which could be seconds, and a removal killed
midway left a half-deleted worktree still registered. Each removal now gets
git's full 120 s.

**`afriend doctor --gc` unregisters only afriend's own worktrees.** It ran a
repo-wide `git worktree prune` for every run with a worktree ledger, which
also dropped the operator's own stale registrations (a worktree on an
unmounted drive, say). It now removes only the paths its ledger recorded.

**A run with `--allow-external-tools '*'` and a standing grant can resume.**
run.json recorded `["*", "kimi"]`, which resume refuses ("global '*' grant
must be used alone"). `*` is now recorded alone, and a run recorded the old
way resumes as `*`.

**Review context never runs a configured filter driver.** `--worktree-diff`
ran `git diff HEAD` and `git diff --no-index` over the working tree, and git
cleans working-tree files through whatever filter the checkout's
`.gitattributes` names; only the lfs driver was blanked, so any other driver
the operator's config (or the checkout's own `.git/config`) defined ran as the
operator, unsandboxed. Every review-context diff now blanks every configured
driver, as the snapshot already did.

**OpenCode configuration keeps its strings intact when seeded.** The
trailing-comma pass of the JSONC reader ran over the whole text, so a string
holding `,}` or `, ]` -- an API key, say -- reached the friend's private
configuration with the comma removed. It now skips strings.

**kimi's session log is read without following a symlink and within one
budget.** The friend can write its own kimi home, and the `sessions`
directory itself was listed by path, so a symlink there led the host-side
reader into another session tree; each `wire.jsonl` was capped at 64 MiB, but
nothing capped their sum across agents and workdirs. Every directory is now
reached without following a symlink, and all the logs share one 64 MiB budget.

**A session-log CLI's tokens are read from its log alone.** Usage was read
from stdout and the session log together whatever the adapter declared, so a
kimi that also printed its `usage.record` events would have had every count
doubled. An adapter with `source = "session-log"` is now read from the log
only.

## 0.13.0

**Pi joins the friend roster.** The new `pi` adapter sends review prompts over
stdin, reads its JSON event stream, supports thinking levels, and lists models
with their provider-qualified identities. It disables extensions, MCP servers,
skills, prompt templates, themes, and context files, and opts into OS confinement
because Pi's read-only tools do not restrict filesystem reads. Reviews do not
persist Pi sessions or refresh its model catalog. Environment-based credentials
require an explicit `--pass-env`.

**Pi failures and retries are handled explicitly.** A provider error can arrive
inside a successful process exit; authentication errors are classified from the
stream. Aborted and truncated turns are excluded from findings. Completion waits
for `agent_settled`, allowing automatic retries to finish, and model discovery
rejects the successful no-models prose response instead of inventing a model ID.
Answer extraction handles any number of thinking and text blocks, and confined
runs follow `PI_CODING_AGENT_DIR` with exact credential/config file grants.

**OpenCode 2.1.4 reviews work with its current protocol and permissions.** The
adapter uses standalone runs, accepts text-event answers, grants only its log
directory for writes, and preserves provider configuration when confinement
redirects XDG state. Missing writable directories are created before Linux
sandbox binding, and an explicit `OPENCODE_CONFIG_DIR` remains authoritative.

**Offline Pi end-to-end coverage exercises the real afriend CLI and adapter**
across report, crossexam, gate, and loop modes, including retry, authentication
failure, abort, timeout, cancellation, large prompts, isolation, and resume.
These tests use a strict process double and POSIX executable shims; they do not
claim live-provider or Windows Pi validation. Provider model listings now query
all selected adapters concurrently.

**Windows CI installs real reviewer CLIs for startup checks.** Claude, Codex,
OpenCode, and Pi follow their latest npm release by default, with optional
per-provider version overrides. Native executable startup, advertised adapter
options, and diagnostic rejection paths are checked without model credentials;
installed versions and process evidence are retained as CI artifacts.
The gate exposed a Windows npm-shim quoting bug: recognized native Claude and
OpenCode targets now launch directly, preserving inline JSON arguments.


**Release gates now verify evidence and recover interrupted uploads.** Production
release builds and each approved publication job require successful main CI for
the exact tagged commit, including the full mutation probe. Named real
containment cases must pass every pytest phase; startup rejection requires the
provider-specific parser diagnostic. Canonical and alias uploads have separate
jobs, and retries verify existing SHA256 hashes against the original run
artifacts before staging only missing files. TestPyPI uses the same recovery
check. Real Twine loopback tests cover interrupted uploads and hash mismatches.


**The review skill now gives an explicit failed-friend recovery procedure.**
It distinguishes model quota from account spend limits, offers a concrete
replacement without silently narrowing the roster, preserves the required
count/lenses/rounds and prior failure evidence, and starts a new run when the
roster changes. Existing replacement authorization is reused; external-tool
grants are checked separately.


**Windows npm interpreter lookup is protected as well as launcher lookup.**
Filtered review/inventory environments and inherited capability-probe
processes now force `NoDefaultCurrentDirectoryInExePath=1`, preventing a
trusted Node shim from implicitly selecting a checkout's `node.exe`.
Explicit PATH choices, custom wrappers and sibling Node selection remain intact.
Native Windows tests include an unsafe control and protected subprocess checks.

**Startup rejection accepts only a complete measured diagnostic envelope.**
Unknown output before or after that diagnostic fails, including previously
unrecognized runtime crashes. OpenCode may prepend only the exact help output
already captured by the same run. Release CI job names are explicit and a
configuration-derived test catches drift in required job/step names.


**Unsupported effort is rejected before any review worker starts.** The final
roster is validated during setup for explicit friends, roster files, discovery
and frozen resumes, so a static option error cannot arrive after other friends
have begun model calls. CI also fetches full history and requires both historical
artifact-provenance cases to pass without skips before release admission.


**Final answer precedence follows event order.** JSON fences in an earlier
progress answer can no longer override a later bare answer, including replacing
real findings with a stale clean result. Malformed wrapped answers retain their
specific schema diagnosis when raw fallback cannot recover a better response.

**Provider integration failures are explicit.** OpenCode no longer receives its
removed `--variant` option: the adapter declares no separate effort support,
keeps preset runs dispatchable, and leaves its configured model/variant intact.
Claude's captured individual spend-limit error is diagnosed as quota exhaustion
with actionable remediation instead of being retried as an unknown failure.

**Inventory and confinement preserve executable selection.** Model-listing
subprocesses now use the same safe resolver as dispatch, closing Windows'
implicit checkout-executable lookup. Pi pins its managed Node runtime before
XDG state redirection and grants only the required runtime read-only. This
applies only to the managed launcher; an npm/manual Pi keeps its PATH-selected
Node even when a separate managed installation exists. Skipped
friends no longer add false filesystem-exposure warnings to reports.

## 0.12.0

**`afriend` now runs on Windows**, dispatching `claude`, `codex`, and `agy`
(`opencode` and `ollama` are not yet ported). Windows has no `os.killpg`, no
`dir_fd`, no `select()` on pipes, and `CreateProcess` does not retry
`PATHEXT` the way a shell does, so this is a real port rather than a
compatibility shim, built entirely on the standard library to keep the
project's zero-runtime-dependency claim.

**Process-tree containment uses Job Objects, via raw `ctypes` into
`kernel32.dll`** (`wingroup.py`), not `pywin32`. A friend is created
suspended (`CREATE_SUSPENDED`) and assigned to its Job Object before it is
resumed, so a descendant it spawns immediately on start cannot end up
outside the job the way it could if assignment happened after an ordinary
resume — Job Objects otherwise pull in only a process's *future*
descendants. `TerminateJobObject` has no graceful mode, so there is no
SIGTERM-then-SIGKILL escalation on Windows; termination is one call, whose
completion the runner now polls for (initiating termination is not the same
as every member having finished rundown) rather than checking once
immediately. A bounded `taskkill`-tree fallback covers the case where Job
Object setup itself fails.

**Every bare executable name this project spawns is now resolved through a
CWD-safe wrapper** (`execresolve.py`), not handed to `Popen`/`subprocess`
directly. `shutil.which()` — and Windows' own `CreateProcess` bare-name
search — checks the *current directory* before `PATH`, which a hostile
repository checkout could exploit by shipping its own `git.exe` or a
same-named agent CLI at its root. `execresolve.safe_which()` keeps
`shutil.which`'s resolution but refuses a match outside an actual `PATH`
entry; every adapter-binary lookup (`run`, `doctor`, `init`, `providers`)
and every bare `git`/`taskkill` invocation goes through it or the
equivalent `git_executable()`/`taskkill_executable()` helpers.

**Filesystem primitives (`secureio.py`) branch internally** between a POSIX
`dir_fd`-chained walk and a Windows name-based walk that re-validates each
path component and refuses an existing symlink or NTFS junction/mount
point — a narrower TOCTOU guarantee than `dir_fd` gives, documented rather
than silent. `filelock.py` wraps `fcntl.flock` (POSIX) and `msvcrt.locking`
(Windows) behind one API; `procio.py`'s pump threads are non-blocking and
`selectors`-polled on POSIX, plain blocking reads on Windows, relying on
Job Object termination to unblock a stuck read the way group termination
does on POSIX.

**Known limitations, not yet closed:**
- Run-owned artifacts (prompts, raw model output, claims) have no
  Windows-native privacy control. POSIX forces `0700`/`0600`; Windows has
  no equivalent mode bits, and a first attempt at an owner-only ACL via
  `icacls` surfaced real permission errors on resume and was backed out
  rather than shipped half-verified. A run's files are only as private as
  the parent directory's own inherited permissions.
- `afriend runs prune` remains POSIX-only — its deletion machinery uses
  `dir_fd` directly. Every other command works normally.
- No OS-level sandbox equivalent to `bwrap`/`sandbox-exec` exists on
  Windows; `codex` and `agy` need `--allow-unsandboxed-friend` there, the
  same fallback a `bwrap`-less Linux host already uses. `afriend doctor`
  reports them `ready` with a reason naming the missing confinement, not
  `policy-blocked`.

CI gained a `windows-latest` job running the full suite.

**agy's verdicts were in its output and a crossexam round failed anyway.** A
judge's verdicts sat at the end of about 12 KB of narration in agy's
`response`, behind quoted code whose stray `{` characters hid them from the
single-pass object scan, so the round failed with "payload has no 'verdicts'
array" and the run settled its claims with one judge fewer than the roster
promised. `result.structured_output` held the schema-conforming verdicts in
full the whole time; the adapter now reads that field ahead of the prose.

**A composed review context with CRLF line endings could not be resumed.**
`afriend run` checked a composite's exact bytes against its manifest, then
froze the newline-translated text, so a composite holding a CRLF lost its
carriage returns and every resume refused the frozen copy as unbound. The
bytes that were verified are now the bytes that are frozen. Windows exposed
it, but a CRLF plan reproduces it on any platform.

## 0.11.1

**`afriend resume <run-id>` went to the read-only skill.** Resuming a halted
run dispatches friends and writes to the run directory; on 0.11.0 the request
selected `status`, which can do none of that, so a user asking to resume got a
report of the run instead and nothing resumed. Only the `description:`
frontmatter decides selection, and `status` claimed "a named existing run"
behind a gate -- "explicit /afriend routing" -- that 0.11.0 removed along with
the selector, leaving the claim ungated. `review` now names resume and
`status` disclaims it, in the canonical assets and the generated plugin mirror
both. The rule had been written down the whole time in two skill bodies, and a
host never reads a body to choose a skill, so every text guard passed while
routing was broken; the new guard asserts on the frontmatter.

**The eval checker that should have caught it could not run.**
`scripts/check_eval_skill_selection.py` looked for case names in directory
paths, but a kept temp directory is `/tmp/claude-eval-<random>` and carries no
case name, so it matched nothing. It reads `aggregate-result.json` now -- the
only thing mapping a case to each run's `tracePath` -- and only the
plugin-loaded `with` arm, since the ablation baseline runs without the plugin
by design. Three states exit 2 rather than 0: nothing to check, traces not
kept, and a run that loaded no plugin. The last names the invocation that
produces a suite of meaningless passes: `claude plugin eval
plugins/afriend/evals` is accepted, resolves no plugin, and every negative
then passes for the wrong reason.

**The architecture diagrams could not be rendered from their own sources.**
PlantUML 1.2026.7 stopped parsing `#RRGGBB:label;` anywhere near a
`partition` or `repeat`, reporting `Cannot find group` against the line that
CLOSES the group. Bisected across seven releases: 1.2026.0 through 1.2026.6
render the same source. The colour moves to `<style>` classes, which fail on
the 1.2020.02 that Ubuntu ships -- so CI installs a pinned jar instead, by
version and sha256, rather than running a parser nobody develops against. An
unpinned "latest" is what changed the renderer under the gate without a
commit in the first place.

Rendering cannot catch what comes with the class form, so tests do: a class
body carrying two properties on one line is dropped in silence, a misspelt or
colour-valued stereotype renders plain, and either way the diagram reports
success with its meaning gone. The strongest of those checks asserts each
declared fill actually reaches the committed SVG, which fails however the
class was broken. `docs/architecture/README.md` had been telling contributors
to use a third syntax, abandoned earlier still, and now records why each was
dropped.

Diagrams are also restyled on the project's own palette, and their legends no
longer use tables whose swatch cells did not fill their rows.

## 0.11.0

Breaking: `run.json` is schema 5, the `afriend` router skill is gone, both
config files load through one pipeline, and `successful_friend_ids` records
every success rather than the independent ones only. A halted run written by
0.10.3 is refused by version rather than migrated.

**A thin roster silently became a narrow review, or a self-review.** The
review skill told the host to stop and offer choices when a judging roster
had one qualifying worker, and named none of the flags that perform them:
`--fresh-host-worker` appeared only in a further-reading reference,
`--enable-provider` and `--host-provider` nowhere at all. A reader who obeyed
the instruction still could not execute the option it told them to offer, so
the cheapest compliant path was to accept whatever `doctor` happened to
report ready. `doctor` made that worse by reporting `host-excluded` with
`reason=excluded because it is the detected host provider`, which reads as
terminal; it is a per-run default, reversible two ways, and the row says so
now. The rule also sat about a hundred lines below the sections explaining
how to run, so a top-down reader dispatched before reaching it -- it is now
in the preflight, above the dispatch block, with a table mapping each
reported readiness state to the flag that widens it. The skill also states,
in the second person, that the current harness never qualifies as an
independent friend under any flag, and that a review ending with the harness
as its only substantive reviewer is self-review and must be reported as one.

**Report escaping could be switched off by its own input.** `_escape_block`
escaped `<` with `re.sub(r"(?<!\\)<", ...)`; the lookbehind was there so an
already-escaped `\<` would not be doubled, but a lookbehind cannot count.
Two backslashes before a tag suppressed the escape as readily as one, and
CommonMark renders `\\` as a single literal backslash and then reads
`<div hidden>` as live HTML -- so any even-length backslash run in friend
prose reopened the unclosed-hidden-div defect that module's own docstring
records as having swallowed 3 of 3 findings. Brackets had the same hole at
one backslash. `&lt;` contains no backslash and cannot be defeated by any run
of them, which is why `_escape_cell` twenty lines away already used entities.
The escaping layer now lives in `reportescape.py`: it is the part of the
report with a security contract rather than a formatting one, and both
historical bypasses were in it.

**`afriend init` accepted exactly the flags that turn something off.** The
guided-only guard tested `not in (None, False, (), [])`, which is right for a
`store_true` and for a collection, and wrong for the two `store_const` pairs
whose off-switch carries `const=False` over a `None` default. It refused
`--enable-review-context` and accepted `--disable-review-context`, writing a
roster and exiting 0 with the request discarded.

**A resolution was verified against a baseline git never produced.** Three
faults, all in the direction of approving the fix. The gitignore guard was
named `_git_tracks` and returned `check-ignore`'s "is ignored" answer, the
inverse of its name and docstring; its one call site read it correctly, which
left the behaviour right and the contract backwards. Its `except OSError:
return False` reported "not ignored", which falls through to
`location-changed` and supports `fixed` -- the opposite of the refusal its
docstring promises. And `_git_show` returning None conflated "that path is
not in that tree" with "that tree is not here", so a garbage-collected
snapshot, or a run directory opened against a different clone, made every
existing tracked file report a change and approved a fix against no baseline
at all.

**One verbose friend destroyed a whole paid-for round.** `Ledger.append`
refusing an oversized record was correct, but it was called from a bare
per-claim loop with no handler, and the comment forty lines above that loop
already explains that halting mid-loop strands the claims of every friend
processed after. The UsageError escaped past `finish_run`, leaving no
run.json and no report.md, every other friend's answers unreported, and no
way to resume because restore needs run.json. A friend may print up to 32 MiB
against an 8 MiB ledger line cap, so this needed verbosity, not tampering.
One claim is dropped now, with a downgrade naming the friend and the reason.

**Six records asserted what the run never observed.** A recovered judge's
fallback audit row said `failed` while its verdicts were being counted from
the ledger. `--max-friends` discarded hand-written roster friends with
nothing anywhere to say which. `--lens was given` was written into durable
downgrades for operators who never typed it, because a review profile sets
the same attribute. A metadata size-bound handler wrapped `RunOutcome.apply`
and reported its validation failures as a size breach with a remedy that
cannot help. The review-context digest checked a second, unbounded read of
the artifact rather than the bytes about to be dispatched. And a non-string
`equals` in an adapter envelope rule was coerced to the empty string, which
matches no real event -- so the friend's answer was never recognised and the
run recorded it as having produced nothing.

**The diagram gate lost its own match to SIGPIPE.** `grep -q` exits the
instant it matches; under `set -o pipefail` the writer upstream takes SIGPIPE
and the pipeline reports 141, which an `if` reads as "no match". Both checks
in `verify_diagrams_render.sh` were written that way, so a render that IS a
PlantUML error image made the gate print "all 6 diagram sources render
cleanly" and exit 0. It only bites once the writer outruns the 64KiB pipe
buffer, and the largest SVG here is 64,010 bytes -- one detailed diagram away
from silently passing every broken render.

**The test suite read the developer's own afriend configuration.**
`rosterfile.discover()` reads `$XDG_CONFIG_HOME/afriend/roster.toml` and is
documented as trusted and picked up automatically; nothing isolated it, so
anyone who had ever run `afriend init` ran a different suite from everyone
else. Found when a bare `afriend init`, run while reproducing an unrelated
finding, created that file mid-session and the suite went from green to eight
failures across three files with no code change between the runs -- all of
them naming friends that appear nowhere in this repository. The direction
that matters is the inverse: the same leak can turn a real failure green.

**Which skill an activation eval selected is now asserted.** `claude plugin
eval`'s `tool_used` grader accepts only a tool name, so the positive cases
prove that *an* afriend skill fired, never which one, and a prompt that
wrongly routed `afriend resume <id>` to claim resolution scored the same as
the correct selection. `scripts/check_eval_skill_selection.py` reads the kept
transcripts and checks the qualified name against `expectations.json`, and
its rejection path is exercised against synthetic traces so it costs no model
call to verify. An empty directory returns 2 rather than 0 on purpose.

## 0.10.3

**A friend allowed through without a sandbox was handed a flag that
disabled its own.** `--sandbox danger-full-access` is codex's declared
`readonly_argv`, permitted by `check_denied_values` through a single
adapter-only exception whose whole justification is that afriend's outer
read-only OS policy binds the workdir instead. `allow_outer_readonly` was
computed from adapter declarations alone -- `sandbox_readonly_workdir and
sandbox_confine and not is_self_confining` -- and never from whether that
policy engaged, so on a host with no bwrap or sandbox-exec the exception was
granted on precisely the run where the policy never materializes. With
`--allow-unsandboxed-friend` the argv was `codex exec --json --sandbox
danger-full-access` with nothing outside it: the release recorded the lost
protection rather than not destroying it, and codex.toml's own stated
invariant -- the value "is refused when the outer mechanism is unavailable"
-- did not hold. The mechanism is probed before the argv is screened now,
and when it is absent `strip_outer_readonly_argv` drops the flag and its
denied value. Only that pair: agy's `readonly_argv` also carries `--agent
afriend-reviewer` and `--disable-slash-commands`, so suppressing the whole
list would have stripped the reviewer harness and re-enabled slash-command
expansion on exactly the run that already had no confinement -- a larger
authority than before the fix, and no longer the reviewer the report claims
it was. Nothing asserts what codex's own default sandbox does: dispatch
withdraws `readonly` from the capability either way, so the run records the
protection as lost rather than assuming a default holds.

**Readiness asked the real `shutil.which` while every other question went
through the injected one.** The confinement probe called `sandbox.detect()`
with no argument, so one row in `assess_all` was decided by whether the
machine running it happened to have bubblewrap rather than by the inputs it
was given -- and the existing test pinning codex's unqualified reason
therefore passed on macOS and in CI and failed on a contributor's Linux box.
`detect_confinement` is its own seam rather than a reuse of `which`, which
answers "is this ADAPTER's binary installed": every readiness test injects a
`which` naming a single adapter, so answering the confinement question with
it would report every mechanism absent on hosts that have one. The row also
predicted refusal with `needs_os_confinement` while dispatch refuses on `not
is_self_confining` -- two predicates for one statement, this release's own
defect in the row that reports it. An adapter with a working read-only mode
that opts into OS confinement anyway (the combination claude.toml's comment
weighs, and the loader permits) is not refused: it falls back to its own
flags and loses read protection only, and now says so.

**The friend that lost every protection read as the safer one.** report.md's
"Filesystem read scope" warning was gated on `write_protected and not
os_confined`. Once dispatch began withdrawing `readonly` for a skipped
sandbox, agy and codex under `--allow-unsandboxed-friend` reported
`write_protected: false` and dropped out of the warning entirely, while
claude -- write-protected and never confined -- stayed in it. Read exposure
is decided by confinement alone; write protection is irrelevant to what a
process may open, and the sentence no longer claims a property those friends
do not have. Separately, scope is chosen before dispatch and confinement is
decided per run, so `roster.py` and `cliargs.py` grant repo scope from
`is_readonly` -- true for agy only BECAUSE of its `[sandbox]` block. Moving
those three sites to `needs_os_confinement` would drop agy and codex to doc
scope on every host, including the ones where `readonly_workdir` genuinely
engages, so the mismatch is recorded as a downgrade where the run knows what
engaged rather than repaired by narrowing scope everywhere.

**A scalar in five more fields, and an empty string in two.** 0.10.2 routed
`readonly_argv` and the sandbox path lists through `_string_list` and left
`effort` and `env` unchecked, where a scalar reached `.items()`/`.get()` and
raised `AttributeError` out of `load_adapters` -- naming no file and
disabling every adapter in the directory, the exact defect shape that commit
fixed one field over. `base_argv`, `doc_argv`, `models_argv` and `env.pass`
were still shredded silently: `pass = "AWS_SECRET_ACCESS_KEY"` became 21
single-character names in the allowlist deciding what a confined child
inherits. The guard against a shredded path also stopped one bracket pair
short of the grant it exists to prevent: `_string_list` accepted `""`, which
resolves to the process working directory, so `[sandbox] write = [""]` --
what an unfinished placeholder looks like -- handed the invoking repository
over read-write while the record still reported `os_confined: true`. Refused
for path and name lists; still accepted for argv lists, where an empty
member is a legitimate flag value (agy's `base_argv` ends `"--print", ""`,
and that empty string is what satisfies `--print`).

**The guided roster described a sandbox the host did not have.**
`_render_roster` selected on the readiness state and read only
`assessed.model`, discarding the qualification the row carries, so on a
Linux box without bubblewrap `afriend init --guided --apply` wrote agy and
codex into the roster and told the operator each "runs under OS confinement
(§12.2)" -- a mechanism that is absent and a run dispatch will refuse. The
note it printed also called `repo` a limit ("limited to repo scope") while
`repo` is the WIDER of the two grants: a git worktree of the code under
review, against a doc-only directory. And the two-branch reason behind it
lived twice, in dispatch's refusal and inline in `init.py`, in two wordings
free to drift apart exactly as the four `is_readonly` copies did; it is one
`Adapter.confinement_reason` now, with a subject argument so dispatch's
message -- quoted verbatim in troubleshooting.md -- keeps its wording.

**Three of the five lines added for annotated tags could not run.**
`_git_text` allows only returncode 0, so `rev-parse --verify --quiet
'<sha>^{commit}'` either returned a commit id or raised git's own error: the
`UsageError("...must resolve to a commit")` written for a tag pointing at a
tree could never fire, and the re-run `cat-file -t` after it could only
confirm what `^{commit}` had already settled, at two extra subprocesses per
endpoint. Returncode 1 is allowed now so the rejection is reachable, the
identity guard stays on the peeled value that reaches the manifest, and the
second type lookup is gone. The outer non-commit check remains: an endpoint
that is DIRECTLY a tree or a blob never enters the tag branch at all.

**The signing fix was nine per-fixture copies in two spellings, and it
missed the trap one object type over.** `commit.gpgsign false` is set at
nine call sites across three modules while two other git-using modules set
nothing, so the release's one new test -- the only place in the suite that
creates an annotated tag -- inherited `tag.gpgsign` and would exit 128 with
"unable to sign the tag" for any contributor with global tag signing. An
autouse fixture in `tests/conftest.py` points `GIT_CONFIG_GLOBAL` and
`GIT_CONFIG_SYSTEM` at os.devnull, covering commit.gpgsign, tag.gpgsign,
gpg.format, core.hooksPath, commit.template and init.defaultBranch at once.
"One place" turned out to be two: `e2e_helpers._env()` builds a FIXED
environment dict and forwards only HOME, so roughly forty end-to-end git
invocations would have kept reading `~/.gitconfig` while the conftest
variable never reached them. Both are set, and the per-fixture lines stay.

**Two architecture diagrams could not be rendered at all.** `make diagrams`
failed on `run-flow.puml` and `gate-workflow.puml` with `Cannot find group`,
against every PlantUML from 1.2020.02 to 1.2026.0, with graphviz and UTF-8
both verified fine -- so the committed PNGs could not be reproduced from the
committed sources, and no CI job runs the target that would have said so. The
trigger is narrow: an activity carrying a `<<#COLOR>>` stereotype as the only
statement of a nested `if` that ends a `then` branch before its `else`. The
same colour written in PlantUML's canonical `#COLOR:label;` form parses
everywhere, so the fourteen coloured activities in those two files now use
it, and all six diagrams render. `run-flow` gained the branch this release
created: the mechanism is probed before the argv is screened, and where none
exists the weakening flag is dropped and the withdrawal recorded.

**Also.** The withdrawal added in 0.10.2 re-looked-up an adapter already
bound on every path reaching it and re-tested `spec.cli != "fake"`, which
the branch immediately after tested again and whose body performed the
identical `dataclasses.replace`; one guarded block computes both reasons
once. Adapter TOML validation moved to `adapterschema.py`, which is what the
777-line cap is for. The claim that removing the `--mode plan` docs pin left
the flag unasserted was withdrawn: `tests/test_confine_optin.py` and
`tests/test_adapters.py` already prohibit it, at token level, and a
re-addition fails three assertions across two files.

## 0.10.2

**A scalar where a list belongs granted a friend the whole filesystem.**
`readonly_argv`, `[sandbox] read` and `[sandbox] write` went straight into
`list()`/`tuple()` with no type check, unlike every sibling list field, so a
TOML string was accepted and shredded into its characters. For
`write = "~/.gemini"` -- brackets omitted, the same slip the format invites
everywhere else -- that yields the members `~` and `/`, which the policy
builder expanduser/resolves into $HOME and the filesystem root. The friend
got `--bind-try / /` on Linux and `(allow file-read* file-write* (subpath
"/"))` on macOS, read-write, while the run record reported it
`os_confined: true`. That is worse than no sandbox, because the record
certifies a confinement that does not exist. `readonly_argv = 0` had a
second shape: falsy, so it slipped past the declaration gate and then raised
`TypeError` out of `load_adapters` rather than a refusal naming the file --
and one bad file disables every adapter.

**Four places asked a different question from the one dispatch answers.**
Dispatch confines a friend when `not is_self_confining or sandbox_confine`;
the confinement notes, the guided roster, and the readiness path each asked
`is_readonly` instead. The two agreed until 0.10.1 gave agy a declared
read-only mode AND OS confinement, and then disagreed about exactly the one
adapter this release is about. agy was therefore absent from the note naming
whose filesystem is unconfined -- and because the mechanism is only probed
when that list is non-empty, a roster of agy alone never looked for a
sandbox at all. `init --guided` never mentioned that agy is sandboxed, and
the note it withheld would have said "no read-only mode" and "doc scope",
both false for agy. The refusal message said the same thing to the
operator's face. There is now one predicate, `needs_os_confinement`, and the
message states the reason it means.

**A skipped sandbox no longer reports the protection it did not provide.**
agy's `readonly = true` holds only while `sandbox.readonly_workdir` engages,
so a run with no mechanism available and `--allow-unsandboxed-friend`
recorded `write_protected: true` beside `os_confined: false`, and report.md
described the friend as write-protected but not OS-confined -- the audit
artifact asserting the one property the run had just lost. Dispatch already
withdrew readonly for unvalidated extra args; it now makes the same
withdrawal when the sandbox that was going to provide the protection never
ran. Readiness gained the matching admission: `afriend doctor` printed agy
ready and exited 0 on hosts where every agy run was refused, so an upgrade
from 0.10.0 turned a working friend into a per-run refusal with the
documented readiness check still green. The row stays ready -- the
executable is there, and the override still runs it -- and now says the
sandbox it needs is missing.

**Four tests and four comments still described the release they document.**
`test_only_adapters_without_a_readonly_mode_are_confined` derived the
confined set from `not readonly_argv` and asserted `{"opencode"}`, which is
still that predicate's answer, so the one test named for which adapters are
confined stayed green while naming a policy the code had stopped
implementing. The self-confining fixture in `test_confinement_record.py`
silently stopped being self-confining when declaration-by-argv was removed,
and its assertion went on passing only because a detected sandbox meant no
note was due either way. A docs test pinned `--mode plan`, which the adapter
deliberately no longer emits, requiring README and troubleshooting.md to
keep asserting it -- a drift detector holding drift in place. The
`readonly`/`self_confines` field comment still promised the inference this
project deleted, which is the belief that shipped agy unconfined. Deleting
`tests/test_plugin_command_alias.py` in 0.10.1 also took the only
success-path coverage of `copy_expected`, the destructive half of
`make plugin-sync-copy`; both assertions are back, retargeted at the
`.claude-plugin/` manifest that now lives beside it.

**`--range v0.10.0..HEAD` was refused for every annotated tag.** The review
context resolved a range endpoint and then required its object type to be
`commit`. An annotated tag resolves to its own tag object, so the error --
"range endpoint must resolve to a commit" -- named the one thing the tag
does resolve to once peeled. It is peeled now. Separately, every fixture
that builds a git repository set `user.name` and `user.email` but left
`commit.gpgsign` inherited, so a contributor with global commit signing and
a path-scoped signing key had 33 tests error at setup with exit 128.

## 0.10.1

**agy ran unconfined on flags that restricted nothing.** An adapter counted
as read-only and self-confining whenever it declared any `readonly_argv`, so
the presence of flags stood in for evidence that they worked. Measured
against installed agy 1.1.22, with the reviewer agent staged exactly as
dispatch stages it, none of the four restricted anything: the friend wrote a
file (relocated into `~/.gemini/antigravity-cli/scratch` by `--sandbox`
rather than refused) and read an absolute path outside its working
directory, with `tools: []` in the agent ignored. It was the one shipped
adapter running under no OS confinement and no restriction of its own. agy
is confined now, the way codex is, with `~/.gemini` granted read and write so
its token refresh still works -- withholding that is what risks provoking a
re-authentication. `--mode plan` is gone from its argv, having printed
`--mode plan has no effect` on every run since `--disable-slash-commands`
joined the same list.

**An adapter must say whether its flags work, not merely that it has some.**
`readonly` and `self_confines` are no longer derived from `readonly_argv`
being non-empty, and an adapter that declares restriction flags without
declaring both is now refused at load. The old inference could not
distinguish agy's four inert flags from claude's `--tools Read,Grep,Glob`
allowlist, which was measured and does hold -- asked to create a file, claude
answers `NO_WRITE_TOOL` and creates nothing. Both adapters now record what
was measured against the installed CLI, including claude's read gap, which
stays open deliberately: its credentials live in the macOS Keychain, and the
`~/Library/Keychains` grant that OS confinement would need hands a friend
every credential the operator has.

**Removed `/areview`.** It shipped in 0.10.0 as a shortcut for the review
skill, on the belief that a plugin's `commands/` directory yields a bare
slash command. It does not: plugin commands are namespaced by plugin, so it
was only ever reachable as `/afriend:areview` -- no shorter than the
`$afriend:review` it was meant to abbreviate, and a second surface with the
same behaviour is a thing that can drift.

## 0.10.0

**Security.** `claims.jsonl` was the one input a resume trusted, and it was
the input that decided whether work happens: a judge is handed only the
claims with no durable verdict, so anyone able to write into a halted run
directory could append forged verdicts for every contested claim and that
judge was never dispatched -- with the forgeries carried into the report as
votes a friend had cast. A durable verdict may now suppress dispatch only if
the judge's own version-2 batch records a vote on that claim; that batch
binds the judge, the round, the prompt bytes and the parsed capture by
digest. This costs no legitimate recovery, because the batch is persisted
before the first ledger append, and the crash window that does exist (batch
written, appends interrupted) is unaffected. Present since before 0.9.0.

**Prompts arrive on stdin.** Every shipped adapter now hands its prompt to
the CLI over stdin rather than argv, closing the last transports where a long
prompt could hit a single-argument size cap or leak into a process listing.
agy needed a JSON message per line, so adapters gained `stdin_template` --
validated at load, because a template that never names the placeholder would
send a well-formed message containing no artifact and record a review that
reviewed nothing.

**An exhausted quota is not a broken credential.** Auth failures abort a run;
a spent allowance now stops one friend, records a downgrade, and reports what
else that provider offers (`afriend providers models`). A failed friend's
audit row records what the CLI said failed rather than what it printed on the
way there -- codex on a spent quota wrote its reason to stdout and left only
a banner on stderr, so the row said `exit 1 (stderr: Reading prompt from
stdin...)` and the sentence naming the reset date was readable only in the
raw capture.

**One ready provider can reach a judging run.** Discovery built one friend
per provider, so a machine with a single ready provider could not satisfy any
judging policy -- including `distinct-sessions`, which exists to accept two
sessions of one provider. Discovery now fans a sole worker across further
lenses under that policy, and the refusal names the flag rather than leaving
it to be discovered. A quorum drawn from one provider is recorded as a
downgrade: those sessions share an account, a model and a failure mode.

**`/areview`** is a slash-command alias for the `afriend:review` skill.

Also fixed: a stream that emitted anything after its terminal event hid that
event and cost the full `--print-timeout` (7-12 minutes per hung friend);
model listings ran with the parent's whole environment and an inherited
stdin, bypassing the `env.pass` filtering every dispatched friend goes
through; quota downgrades were reported once per round rather than once; and
`make quality` now runs a mutation probe that can actually fail.

## 0.9.0

Every legacy compatibility path is gone. Each one was a second definition of
what a run, a configuration or a snapshot is, and the older definition was
completed with silent defaults -- which is where the defects were, because a
check satisfied by an absent field is not a check.

**Breaking.** A `run.json` or `session.json` written before 0.9.0 is refused
rather than upgraded. A run directory is plain text, so `report.md`,
`claims.jsonl` and the round transcripts stay readable without the CLI; a
session configuration can be replaced by deleting it or rerunning `afriend
setup`, which the refusal says.

Three of the removed paths were reachable from an edited `run.json` and are
fixed rather than merely deleted around:

- Judging resume derived host roles from a frozen `detected_host` and
  carried the saved authority state forward, so an advisory host could reach
  a verdict. The refusal that protects this no longer treats a known host as
  an exemption: the roles are derivable, but the authority state saved
  beside them was computed under a host-role model this version cannot
  confirm.
- `applied_response.request_sha256` binds a saved response to the request it
  answers. It was optional for a checkpoint already in `response-applied`,
  and the comparison defaulted the missing key to the value it was being
  checked against, so a response with no binding compared equal. It is
  required now.
- `successful_friend_ids` decides the participation floor and was derived
  from the friend audit rows only when absent -- so a `run.json` carrying the
  field was believed about which friends succeeded, including about one its
  own audit row records as `failed`. It is required and cross-checked
  against those rows.

Also removed:

- Run metadata migration. `run.json` matches schema 4 or is refused.
- The flat `repo_root`/`snapshot_sha` snapshot mirror and the tree walk that
  recovered a binding from a saved invocation path. The nested `snapshot` is
  the only identity, and bindings are resolved once at snapshot creation.
- `RESPONSE.json.applying`. Nothing wrote that pathname, but resume read it
  and could select it as the response source.
- Session configuration schemas 1 and 2, which loaded with review context
  silently off.
- The `legacy-unknown` sentinel. Where it marked something merely
  unrecorded, the report now says `unrecorded` or `role unknown`; where a
  resumed run's `external_tool_policy` was copied forward verbatim, the
  audit summary is now always the policy actually in force.

## 0.8.1

Fixes for evidence that did not survive being written down, and for an
artifact size limit that silently excluded one provider.

- Records the qualification policy a pre-0.8.0 run was actually admitted
  under, rather than letting resume fill the gap with the current default. A
  halted same-provider judging run created before 0.8.0 refused to resume,
  because it was re-admitted under `cross-provider` -- a rule that did not
  exist when it was accepted. Only the policy is recorded, never a verdict:
  host role is assigned at resume from the current environment, so a verdict
  computed during migration counts the advisory host as a worker.
- Replays a run's frozen qualification on resume instead of re-deciding it,
  so acceptance is a property of the run rather than of the binary reading
  it. The payload is still validated as hostile input, and a replayed
  verdict is still enforced: a run whose metadata says it never qualified
  does not become judgeable by being resumed.
- Stops stamping a literal schema version over terminal run metadata. Every
  completed run recorded schema 2 regardless of the schema that produced it,
  so a later migration would treat a new run as legacy.
- Reads the `claude` prompt from stdin. As one argv element it hit Linux's
  ~128KB single-argument cap, so any artifact past that failed to dispatch
  with E2BIG while codex handled the same artifact in the same run (#4).

## 0.8.0

A judging run now states the rule that makes its evidence independent, and
enforces it before dispatch instead of implying it afterwards.

- Adds qualification policies for judging modes. `cross-provider` (two fresh
  workers from different provider families) is the default; a run or review
  profile may select `distinct-sessions` (two fresh workers) or
  `distinct-models` (two fresh workers with different exact requested model
  identities). An unmet policy is refused before a run directory exists, and
  the selected policy is frozen into the run so a resume cannot be
  retroactively qualified by a later preference change.
- **Behavior change:** judging modes previously admitted any two independent
  friends regardless of provider. Two same-provider workers now need an
  explicit `--qualification-policy`.
- States what each policy did not verify. `distinct-sessions` checks only that
  invocations were separate, so the report says provider family and model were
  not compared rather than letting the policy name imply more.
- Refuses selection labels such as `fast`, `default`, and `unknown` as model
  identities under `distinct-models`; an accepted identifier remains a recorded
  provider request, not proof of the backend model that answered.
- Keeps an explicitly requested fresh worker on the host's own provider family
  in the roster. It stays independent and is disclosed as sharing the host's
  family, which is what lets a Claude-hosted task qualify beside Codex.
- Carries a next action on each worker completion event, so a host consuming
  the stream is told what a finished worker means for it rather than inferring
  that from the single run-level event at the end.
- Isolates the test suite from the developer's own environment and runs it in
  parallel.

## 0.7.2

Run evidence is easier to retain, inspect, and turn into an explicitly
reviewed follow-up without exposing raw friend transcripts.

- Adds `afriend runs list` and confirmation-gated `afriend runs prune` for
  retained terminal runs. Retention remains the default; pruning previews
  candidates unless `--confirm` is supplied and refuses unsafe, active, or
  malformed runs.
- Adds transcript-safe status triage that follows final claim lineage,
  preserves recorded resolutions, and links only report, ledger, and parsed
  evidence artifacts.
- Adds `afriend plan RUN`, which writes one durable, claim-linked `PLAN.md`
  proposal for unresolved terminal-run claims without dispatching friends,
  editing repository code, or changing review state.
- Makes the host/worker boundary explicit in the shipped skills: a completed
  worker reports its outcome and next action instead of becoming an implied
  queue, while host authority remains separate from provider tool grants.

## 0.7.1

Model selection is visible and auditable before a review begins.

- Shows each resolved friend's requested model and selection source before
  dispatch, so the selected review configuration is visible before any provider
  starts.
- Describes provider defaults truthfully: an omitted model is the provider CLI
  default rather than a verified backend identity, including OpenCode's generic
  CLI default.
- Persists requested models and their selection sources in both `run.json` and
  the report's friend table, preserving audit provenance after the run.
- Adds installation and troubleshooting guidance to the shipped Claude
  marketplace documentation, including provider readiness and model-selection
  diagnostics.

## 0.7.0

Context-aware review composition makes a review, plan, and related repository
changes available to friends as one explicit, frozen artifact.

- Adds configurable session review-context policy and `afriend context show`,
  `set`, and `compose` commands. Hosts can automatically combine unambiguous
  current-task inputs, ask when intent is ambiguous, and present the selected
  review intent and sources before dispatch.
- Binds plans, code reviews, and one or more repository changes
  deterministically, including untracked changes, into a size-bounded composite
  with a signed-content manifest. Friends receive the frozen composite rather
  than mutable source inputs.
- Preserves replay integrity: run metadata records the context provenance and
  resume refuses missing, forged, malformed, or mismatched context bindings.
- Updates the shipped skills, README, routing diagram, and architecture guide
  for context-aware review selection and preflight behavior.

## 0.6.2

A repository-review access correction for confined Codex friends.

- Allows only Codex's measured `~/.agents/skills` startup dependency as a
  read-only sandbox path; user configuration stays ignored, and apps and
  plugins plus built-in browser, computer, and web-search features stay
  disabled.
- Uses the outer read-only OS policy for Codex's review directory because its
  macOS command sandbox cannot nest inside that policy. Codex is refused when
  the outer policy is unavailable; this does not grant it a writable review
  checkout.
- Classifies a declared raw sandbox access diagnostic as **not assessed —
  judge access failure**. Affected claims remain incomplete and gate-blocking;
  they cannot become discarded merely because the judge could not read the
  review context.
- Aligns the current skill guidance and claim-state/gate diagrams with that
  contract.

## 0.6.1

`afriend` is the canonical project identity on GitHub and PyPI.

- Canonical repository: `livingstaccato/afriend`.
- Canonical distribution, Python import, command, and Codex/Claude plugin:
  `afriend`.
- `adversarial-friends` and `afriends` are metadata-only PyPI distributions
  that install exactly the matching `afriend` release. They provide no extra
  import, command, runtime code, or plugin payload.
- The release workflow builds, inspects, isolated-installs, and publishes all
  three distributions in canonical-first order.

## 0.6.0

The package and product were renamed to `afriend`. This source tag was not
published to PyPI because the new canonical project was not yet configured for
trusted publishing.

### Clean package identity

- Published distribution: `afriend`.
- Python import and source package: `afriend` in `src/afriend/`.
- Console command, Codex plugin, Claude plugin, skills, configuration, and
  runtime state: `afriend`.
- Removed the old Python package identity rather than shipping a compatibility
  alias; this is a deliberate clean cutover before external package adoption.

### Release assurance

- Updated wheel checks, isolated-install smoke tests, release artifact names,
  current documentation, and architecture diagrams for the new package.
- The successor release moves first-party repository URLs and image asset names
  to the canonical identity.

## 0.5.1

A compatibility hotfix for the Python versions Adversarial Friends declares
and a release gate that prevents an interpreter-specific broken wheel from
being published.

### Python compatibility and release gating

- Fixed immutable profile and session-config defaults so the installed CLI
  starts on Python 3.11 as well as Python 3.12 and 3.13.
- The release build now installs and starts the exact wheel on every supported
  Python version before it may publish to PyPI.

## 0.5.0

A repository-scope release that lets an artifact be reviewed against an
explicitly selected Git worktree without weakening frozen-input or replay
guarantees.

### Explicit repository review context

- Added `afriend run ARTIFACT --repo PATH`. `PATH` must name exactly a local
  Git worktree root; the artifact is independently frozen while friends receive
  the selected repository snapshot. `--repo` cannot be combined with
  `--resume`.
- Preserved automatic scope for artifacts whose resolved final target is inside
  their invocation repository. A repository-local symlink that resolves
  outside it is document scope only and does not create a repository snapshot.

### Replay integrity and release assurance

- Records automatic versus explicit scope in the original lifecycle event and
  rejects a resumed run if its saved metadata does not agree. Old runs that
  predate this field and lifecycle events continue to resume normally.
- Hardened snapshot binding, loop history, event parsing, and symlink-race
  behavior; synchronized the shipped skills, plugin projection, troubleshooting
  guidance, and architecture diagram with these contracts.

## 0.4.1

A reliability release that makes Linux-confined friends retain host resolver
configuration and makes incomplete reviews explicit instead of silently
appearing clean.

### Linux confinement and DNS

- Resolves the host resolver configuration and read-only binds its actual
  target into Linux `bwrap` confinement, covering systemd-resolved,
  resolvconf, and NetworkManager layouts.
- Adds regression coverage for those resolver layouts, including a real Linux
  `bwrap` runtime check.

### Incomplete-review reporting and safety clarity

- Reports an explicit, sanitized `0/N friends answered` outcome in reports,
  status, and terminal output; `--failure-summary report-only` keeps that
  outcome in the saved report while suppressing the terminal line.
- Preserves terminal failure precedence and tolerates malformed historical
  friend rows during status reconstruction.
- Clarifies that `--allow-unsandboxed-friend` is a fallback only when no OS
  confinement mechanism is available; it never disables available confinement
  and does not imply read protection.

## 0.4.0

An interaction-focused release that makes Adversarial Friends easier to set
up, observe, and steer without weakening the independent-review or
deny-by-default authority boundaries.

### Guided review sessions

- Added safe built-in review profiles (`quick`, `balanced`, and `thorough`),
  configurable session defaults, and constrained named profiles that cannot
  select providers, rosters, models, processes, or authority.
- Added `afriend init --guided` for a no-write setup preview and explicit
  `--apply` for precisely selected configuration changes. Guided setup keeps
  external tools denied and preserves normal roster overwrite protection.
- Records selected profile provenance while keeping saved run settings
  authoritative on resume.

### Run visibility and resolution

- Added private, append-only lifecycle events with safe correlation data,
  terminal completion feedback, and event-backed `afriend status` with a
  read-only watch mode.
- Added `afriend resolve --list` and `--next` for read-only claim discovery.
  Discovery preserves the existing evidence and disposition requirements for
  actual resolutions.
- Hardened live/resumed/legacy status reconstruction, untrusted event and
  ledger parsing, terminal rendering, and suggested command quoting.

### Product surface and assurance

- Updated the five shipped skill entry points, plugin projection, routing
  diagram, documentation, and activation evaluations for the current guided
  workflow.
- Added regression coverage for atomic guided setup, event privacy and
  terminal durability, read-only inspection, profile validation, and bounded
  discovery. The repository quality gate now verifies 2,102 tests.

## 0.3.1

A confinement and review-scope correction release.

- Preserved DNS for Linux `bwrap`-confined friends by read-only binding a safe
  resolved `/etc/resolv.conf` target when the host uses a symlinked resolver
  configuration.
- Made a doc-scoped run explicit before dispatch: an artifact outside a Git
  repository emits one stderr warning that friends can inspect only the
  artifact, not repository code.
- Updated the live documentation, architecture diagrams, and troubleshooting
  guidance for the scope and resolver contracts. Antigravity is named as the
  product while retaining `agy` where the CLI identifier is required.

## 0.3.0

An authority-focused release that makes Adversarial Friends easier to invoke
deliberately, clearer about the Codex host's dual role, and extensible to
provider harnesses without weakening deny-by-default behavior.

### Activation and host roles

- Narrowed conversational activation to `afriend ...`, `afriend to ...`, the
  full Adversarial Friends name, or direct skill selection; ordinary review
  requests no longer select the skill implicitly.
- Included Codex as an advisory host self-review by default in Codex, with
  `--exclude-self` as the opt-out. Host review remains non-independent and
  cannot satisfy judging admission, quorum, gate clearance, or convergence.

### Provider authority and harnesses

- Replaced the global external-tool escape hatch with repeatable,
  provider-scoped `--allow-external-tools=PROVIDER` grants while preserving an
  explicit `=*` global form and exact grant re-assertion on resume.
- Added generic, digest-pinned workspace-asset staging for adapter-controlled
  harnesses. Antigravity receives a constrained reviewer agent as defense in
  depth but remains policy-blocked unless explicitly granted for the run.
- Passed the Google provider's actual `GOOGLE_GENERATIVE_AI_API_KEY` variable
  to confined OpenCode friends alongside the compatibility variable reported
  by `opencode auth list`.

### Release assurance

- Hardened host-role, readiness, resume, workspace-asset, and report
  invariants; synchronized the packaged skill and Codex/Claude plugin payloads.
- Refreshed live documentation and architecture diagrams, with reproducible
  renders and complete distribution/install verification.

## 0.2.1

A contract-first hardening release that makes provider selection, authority,
and replay behavior explicit and fail-closed. It also completes the
end-to-end dogfood and release-quality work for the hardened runner.

### Provider policy and authority

- Added persistent provider enable/disable preferences and per-run overrides,
  with the current host provider excluded from automatic discovery unless
  `--include-self` is passed.
- Added readiness states and model configuration, so unavailable, disabled,
  host-excluded, unconfigured, and policy-blocked providers do not consume the
  friend cap.
- Denied provider-managed tools, plugins, apps, and MCP servers by default.
  Providers that cannot prove denial now fail closed unless the operator grants
  `--allow-external-tools` for that invocation.

### Replay and judging correctness

- Bound resume to its frozen artifact, repository commit, tree, blob, and
  invocation-local authority grants, rejecting changed or unverifiable input.
- Made `crossexam`, `gate`, and `loop` require two independent ready friends
  before creating a run; single-friend `report` remains available as an
  explicit downgrade.
- Centralized terminal outcomes and made unconverged loop exhaustion a ceiling
  with exit 11. Hardened checkpoint, ledger, merge, and judging recovery across
  crash and resume boundaries.
- Fixed an exact-call-budget resume regression where a completed report could
  not consume its already-written orchestrator merge response.

### Release assurance

- Raised the enforced source-file ceiling to 777 lines and expanded the
  contract, replay, authority, readiness, recovery, and end-to-end test suites.
- Added hermetic Ollama HTTP end-to-end coverage, wheel and source-distribution
  validation, isolated installed-CLI smoke tests, and Linux confinement checks.

## 0.2.0

A staged hardening release centered on replay-safe state, bounded
cancellation, durable evidence, and reports that state their actual security
guarantees. The durable ledger is now the single source used to reconstruct
claims, provenance, verdicts, resolutions, gate decisions, and reports.

### Correctness and replay

- Fixed transitive origin loss after resumed alias chains, so every friend
  that contributed to a canonical claim remains excluded from judging it.
- Made resolution verification independent of the invocation directory by
  anchoring evidence paths to recorded run context and resolving symlinked
  repository roots safely. `fixed` now requires verifiably changed evidence;
  unverifiable evidence can only support `rejected` or `accepted-risk`.
- Added early validation for all positive run ceilings and global model
  values, before artifacts or run directories are created or friends are
  dispatched.
- Added `ReviewState`, a deterministic ledger reducer with incremental/replay
  equivalence checks, transition validation, compatibility warnings, and
  generated sequence tests. Live runs, resumes, halts, gate decisions, and
  reports now derive their observable state through this boundary.

### Safety and durability

- Made HTTP cancellation bounded by moving each blocking request into a
  helper process that is terminated and, if needed, killed on abort.
- Made ledger appends POSIX-durable with complete-write loops, file `fsync`,
  parent-directory `fsync` on creation, and file-and-line corruption errors.
- Separated write protection, declared scope, transport, and actual OS
  confinement in `run.json` and report friend tables. Reports now warn when a
  write-protected executable still has same-user filesystem read access.

### Verdict semantics and release engineering

- Kept conflicting amendments contested instead of choosing one rewrite
  arbitrarily; every proposed amendment remains visible in the report.
- Included evidence assessment, counter-evidence, and amendment content in
  consecutive-round discard equivalence, while ignoring reasoning and
  confidence changes that do not change the substantive verdict set.
- Narrowed supported-platform metadata to macOS and Linux. `make quality` now
  includes wheel asset inspection and isolated installed-entry-point smoke
  tests; Linux CI remains responsible for the real bubblewrap assertion.

## 0.1.8

Three fixes, all found by cross-examining the runner's own `--resume` and
failure-handling machinery for the first time. The most serious: a friend
that could not authenticate used to discard the *whole round* it happened in
-- including findings from other friends that had already answered -- and
left no `run.json` or `report.md` behind at all. The other eight share one
cause: state that lives only in the process a `--resume` starts fresh
(`Budget.calls`, the repeat-failure tracker, merged aliases, a crash
mid-application) was silently lost or corrupted across a halt. A third gap,
unrelated to resume: a run where 1 of 50 friends answered used to exit `0`,
identically to 50 of 50 -- `--require-friends N` closes it.

### An auth failure lost the whole round it happened in, not just that friend

`dispatch_round` raised the moment ANY friend in a round classified as a
deterministic auth failure (§14/§7.2) -- before its caller had a chance to
persist a single result. A round with four friends, two of which produced
real findings before the third hit a lapsed login, lost all four: the
exception propagated straight out of `run_critique`/`run_rounds`, so
`persist_result` never ran for anyone in that round, and `cmd_run`'s only
local `except` catches `NeedsOrchestrator`, not a plain `AfError` -- so it
reached `cli.py`'s top-level handler, which prints a message and exits.
`run.json` and `report.md` were never written at all. Reported independently
against a real run: an opencode auth failure discarded findings from two
friends that had already answered.

The raise inside the recording loop had a second effect nothing had
noticed: it also skipped `RepeatTracker.record` for every friend later in
iteration order than the one that tripped it, so their outcomes were never
recorded either.

`dispatch_round` now returns `(results, auth_abort_message)` instead of
raising. `run_critique` and `run_rounds` persist and merge every result
exactly as they would for a normal round, then surface the abort
themselves: `CritiqueOutcome`/`CrossexamOutcome` gained an `auth_abort`
field, `cmd_run` stops scheduling further rounds and iterations once it
sees one, and `decide_exit` gained an `auth_abort` parameter that forces
exit `1` ahead of every other outcome -- including a partial `any_success`,
since a broken roster has not produced the review its exit code would
otherwise claim. `run.json` and `report.md` are now written with whatever
the run actually produced before the abort, the same as any other stop.

### A crash mid-resume could permanently strand a run

`commands/resume.py`, cross-examined for the first time -- inevitable, given
today's changes to it were the highest-density source of defects this
project has found in itself. All eight findings are closed. Two (c-0004,
c-0008) were a regression in this afternoon's own fix; the other six share a
different root cause -- in-memory state that a `--resume` (always a new
process) never inherits -- and are fixed below it.

**The regression.** `_mark_response_consumed` protects a resume against
replaying a response that was already FULLY applied. It did not protect
against a crash *between* writing a ledger record and renaming the file --
the exact case that motivated it in the first place, just narrower. For
extraction, a crash after finding 1 of 3 landed re-appended finding 1 on
retry, under a fresh id: permanent duplicate content. For merge, worse:
`canonical_claims` had already folded away the `duplicate` id a prior
partial application removed, so the retry's own validation refused the
now-unknown id with `UsageError` -- and every subsequent retry re-read the
identical file and hit the identical refusal. A transient crash became a run
that could never be resumed again.

Fixed by reading progress from the ledger itself, the same source
`canonical_claims` and the claim counter already read, rather than a new
progress file: how many `lens="extracted"` claims already carry this round
number, and which `duplicate` ids already have an Alias recorded for it.
Extraction skips the leading N entries a fresh read of RESPONSE.json
provides; `read_response` gained a `tolerate_duplicates` parameter so it
skips re-validating exactly the merges a prior attempt already finished,
instead of refusing the whole file. Verified against the actual crash: each
new test writes the ledger records a real kill -9 between an append and a
rename would leave behind, then calls the retry path directly.

**The other six: state a resumed process never inherited.** `Budget.calls`
and `RepeatTracker`'s disabled-friend set are in-memory dataclasses, and
`--resume` is a new process -- so a `--mode loop --merge orchestrator` run
halting once per iteration forgot its own spend and its own repeat-failure
history at every halt (c-0001, c-0007, c-0002). A 5-iteration loop could
blow past `--max-calls` by a large multiple with the ceiling never firing,
each resuming process believing only its own round 1 had ever run; a friend
disabled for repeated failure in iteration 1 came back after every resume.
Both are now persisted into `run.json` at every halt (`spent_calls`,
`repeat_tracker`) and restored on resume -- the true cumulative total, not
the one-round guess `resume_round_one` charged back before.

`resume_round_one` also never passed `final_block` to `run_rounds`, so a
resumed judging call always took the default `True` even mid-loop -- an
amendment nobody could judge in the last round of a non-final block was
marked `incomplete` with a downgrade telling the operator to raise
`--max-rounds`, even when the very next iteration was about to judge it
(c-0005). And a halt's own report had forgotten what an EARLIER iteration,
in a process that has since exited, had already produced: `all_aliases` was
a process-local accumulator that restarts at `[]` on every resume, so a
second halt's "Merged duplicates" section silently dropped the first
iteration's merges (c-0003); `write_halt`'s own `render()` call never passed
`states=`/`verdicts=` at all, so a halt mid-loop showed raw findings with
none of the reasoning an earlier iteration's judges had already produced,
even though `carry_over` held it directly (c-0006). Aliases are now read
straight from the ledger (`merge.ledger_aliases`) rather than accumulated,
the same fix pattern as everything else in this batch: state that must
survive a halt lives in the ledger or in `run.json`, never only in a
variable.

`commands/haltstate.py` now holds everything a halt persists and a resume
restores, split out of `resume.py` (which crossed the then-current line cap for the
third time today) and `commands/run.py` gained a `finish_run` helper in
`runmeta.py` for the same reason.

### `--require-friends N`: c-0013, closed

The last open finding from cross-examining `commands/run.py`. A run where 1
of 50 friends produced a usable answer exited `0` -- identically to a run
where 50 of 50 did. The report already said plainly that a single answer is
one opinion rather than disagreement between several; nothing in the exit
code carried that, so a CI wrapper reading only the exit code could not tell
the two apart and read a near-total roster failure as success.

Opt-in and unenforced by default (exit `12` when set and missed): a fresh
checkout with one CLI installed is a normal use of this tool, not a degraded
one, and a floor nobody asked for would fail that case for no reason. Outranks
gate and crossexam completeness in the exit precedence -- a run below the
declared floor has not produced the review its exit code would otherwise
claim -- but a ceiling still outranks it, since a truncated run has not
evaluated anything including quorum. Unenforced, not guessed at, on a
`--resume` of `--merge orchestrator`: that path never dispatches a fresh
critique round in the resuming process, so there is nothing of this run's own
to count, and reporting a failure on a number the process never saw would be
worse than not checking.

## 0.1.7

A documentation release. Every shipped doc was read against the code it
describes -- `README.md`, `AGENTS.md`, `SKILL.md`, all three `references/`
pages, and the `docs/` index -- and ten claims were found to be false. Three
of them told a reader that a feature which ships does not exist, which is the
worst thing a doc can do: it does not merely fail to help, it actively stops
someone using what they already installed.

Nothing about the runner changed. If you are on 0.1.6, the code you have is
the code this describes.

### Docs that described a build from several releases ago

- **`AGENTS.md` said `report` was "the only mode this build implements".**
  `crossexam`, `gate` and `loop` have all shipped since 0.1.0. This is the
  file an agent reads first when working in the repository.
- **`ledger.md` said `verdict` records were "schema only -- not produced by
  this build"**, three paragraphs after its own opening line says all four
  record types are written. Every judging mode has written verdicts since
  `crossexam` landed. The section now documents the record as it is actually
  written -- `confidence`, `counter_evidence` and `amended_claim` included,
  none of which were mentioned -- with an example taken from the real dataclass
  rather than from memory, and the correct `evidence_assessment` values
  (`confirmed`/`disputed`/`unverifiable`, not the `verified` a reader could
  reasonably have inferred).
- **`ledger.md` said an `orchestrator` alias "has no implementation to produce
  it yet".** `--merge orchestrator` ships, and that alias is the only way two
  differently-worded claims are ever linked -- which the same page's closing
  paragraph flatly denied was possible at all.

### Exit codes, in three places, none of them agreeing

- **The README's table listed five codes and omitted `10` and `11`** -- while
  the prose two sections above it told you to expect exit `10` from `--merge
  orchestrator`. A CI wrapper written from that table treats a halt for merge
  adjudication as an unknown failure.
- **`SKILL.md` listed `--mode gate` and `--mode loop` as *causes* of exit
  `2`,** a usage error. Both are supported modes. It also omitted `10`
  entirely and carried a doubled word.
- **`modes.md` claimed `--preset` set to anything but `inherit` was a usage
  error,** in a table three sections below the one documenting what
  `thorough` and `cheap` do. Replaced with the usage errors that are real: a
  `--resume` naming a run that never halted, and an `--out` directory that
  already exists.

### Numbers and output nobody had re-checked

- **The README advertised 365 tests, twice.** The suite collects 912.
- **The `doctor` sample output had the wrong rows in the wrong order** with
  column widths that never matched the format string. It is now literal
  captured output.
- **`--pass-env` and `--no-progress` appeared in no document at all.** Both
  are now in `modes.md`, along with `--include-self`, which only ever appeared
  parenthetically inside an exit-code description.
- **The README still said a run "prints one thing".** Since 0.1.6 it also
  prints per-friend progress and a heartbeat to stderr -- the change that
  exists specifically so a long run is not mistaken for a hung one, described
  nowhere a user would look for it.
- **`docs/architecture/README.md` listed three of the five diagrams**;
  `crossexam-states` and `gate-workflow` had been rendered, committed, and
  linked from two other pages without ever being added to the index that
  claims to enumerate them.
- The run-directory listing in both the README and `SKILL.md` omitted
  `<friend>.sandbox`, the file that records what a confined friend was
  actually allowed to read.

### Two gates, so this is the last time

The existing guard scanned shipped docs for absence claims and checked them
against `--help`. Every defect above slipped past it, because it only knew
how to recognise a **flag**: nothing in "the only mode this build implements"
or "not produced by this build" is a flag.

- `test_no_shipped_doc_calls_a_shipped_mode_unimplemented` checks any
  paragraph claiming absence against the modes in `IMPLEMENTED_MODES` and the
  record types in the ledger, and covers `AGENTS.md` and `docs/README.md`,
  which the flag guard never read.
- `test_the_advertised_test_count_is_the_real_one` takes the count from
  collection rather than from a constant someone has to remember to update, so
  the only way to change the advertised number is to change the suite.

### Also

`v0.1.6` was published to PyPI and never tagged in git -- the mirror image of
0.1.4, which was tagged and never uploaded. Both leave the same question
unanswerable: which commit is the version you installed. The `v0.1.6` tag is
added here, at the commit that was uploaded.

`ci/verify_wheel_assets.sh` opened with `rm -rf dist`. Harmless on a CI
runner with nothing in it; destructive when a release is cut by hand, where
it sits between `uv build` and `twine upload dist/*` and quietly deletes the
sdist. 0.1.7 reached PyPI as a wheel with no source distribution, the only
release of this project missing one, and the sdist was uploaded separately
once that was noticed. The check now builds into a scratch directory.

## 0.1.6

Everything here came out of pointing the tool at its own source twice more --
`commands/run.py` and the leftover deadlock from `dispatch.py` -- plus the
first time it was ever run against a different project.

**Two things a user notices immediately.**

A run is no longer silent. A crossexam took tens of minutes and printed
nothing until it was over, which is indistinguishable from a hang; there is
now a line per friend and a heartbeat naming whatever is still outstanding.
And `SKILL.md` states the runtime, so an agent invoking this skill no longer
reads a normal twenty-minute wait as a failure.

**One that matters if you use `--merge orchestrator`.** That mode combined
with `--mode loop` was effectively broken: claim ids were re-issued after a
merge, the resumed judging round inherited nothing from earlier iterations,
the loop could not converge, and a second `--resume` could apply the same
adjudication twice. All four are fixed.

**Still open, deliberately.** `c-0013`: a run where one friend out of fifty
succeeds exits `0`. The report is honest about it -- it says plainly that a
single answer is one opinion rather than cross-examination -- but the exit
code does not carry that, so CI reads success. Changing it is a change to the
exit-code contract, not a bug fix, and is left for a decision rather than
made quietly.

### commands/run.py, cross-examined

Thirteen claims against the largest module never examined, twelve upheld and
one deadlocked. Twelve are fixed here. They fell into three groups.

**Resume and loop, five claims and one cause.** `--mode loop --merge
orchestrator` halts once per iteration, and almost nothing survived the halt.

- **A merged claim's id was handed out twice.** The resumed counter was
  `len(all_claims)`, and that list is the CANONICAL one, which drops claims a
  merge retired. Merge `c-0002@1` into `c-0001@1` and the next iteration
  minted `c-0002@1` again -- into an append-only ledger, where aliases,
  verdicts, states and resolutions all key on that id. The counter now comes
  from the whole ledger (`merge.next_claim_number`): an id is spent when it is
  written, not while it happens to still be live.
- **The resumed judging round inherited nothing.** `resume_round_one` called
  `run_rounds` with no `prior`, so a loop resumed at iteration 2 re-seeded
  every claim `contested` and re-judged what iteration 1 had settled, at full
  fan-out, with judges shown none of the prior arguments. The same call was
  also missing `tracker`, `keep`, `extra_args` and `pass_env` -- one omission,
  five behaviours.
- **A resumed loop could not converge.** The streak arithmetic on that path
  was `next_streak(streak, failed=False, dry=round_is_dry(False, True))`, and
  `round_is_dry(False, True)` is always False -- so it zeroed the streak
  `loop_position` had just restored, every time. Termination needs two
  consecutive dry rounds, so the run went to `--max-loop-iterations` paying a
  full fan-out per iteration after it had stopped learning anything.
  `write_halt` now records what the halted round actually did.
- **An adjudication response could be applied twice.** `ledger.append` is a
  bare JSONL write with no dedupe, and nothing marked `RESPONSE.json` used, so
  a second `--resume` re-appended every extracted claim under fresh ids. This
  was the deadlocked claim, and the deadlock was the useful part: two judges
  amended it to say the defect is real but on the extraction branch rather
  than the merge branch the claim named, and the third refuted it precisely
  because amending would invalidate the stated scenario. The merge branch is
  genuinely guarded. The response is now renamed `.applied` -- kept, not
  deleted, because it is the operator's own written judgment.

**A fix applied to one of two paths.** The wall-clock cap reserved
`KILL_GRACE_S` and floored at one second for judging rounds and did neither
for critique rounds, so a critique friend dispatched with 20s left got a real
kill deadline of 80s, and with 0.6s left got a timeout of `0` -- which agy
turns into `--print-timeout 0s` and dies instantly, having spent a call and
marked the run incomplete. Two friends raised this independently from two
lenses, which is what an asymmetric fix looks like from outside. The helper
now lives in `ceilings.within_deadline` and both paths call it.

**Durability and hygiene.**

- `run.json` and `report.md` are written to a sibling temporary file and
  renamed. `write_text` truncates first and writes second, so a crash between
  the two left the file existing and invalid -- and `--resume` reads run.json
  to reconstruct the run, so that was permanent loss of an hour of metered CLI
  time. A `loop` rewrites it every iteration, so the window recurred.
- A deliberate stop no longer waits out every other friend. `pool.map` raises
  as soon as one worker does, but `ThreadPoolExecutor.__exit__` then joined
  the rest -- so a flag-validation error raised in the first second surfaced
  only after seven other friends had each spent up to `--timeout`.
- `AF_CLOCK_OFFSET_S` is validated and recorded. It was a bare `float()` on an
  environment variable, so a malformed value was a traceback; and because it
  shortens every wall-clock ceiling, an ambient value in CI made a run report
  `budget-exhausted` while the downgrade blamed a `--max-wall-clock` the
  operator had set correctly.
- Three comments describing code that is not there, including one asserting a
  lock ordering both branches above it violate.

- The startup ceiling warning counted one iteration. `--mode loop
  --max-loop-iterations 5 --max-rounds 3 --max-calls 12` with four friends
  computed 12 and said nothing, then hit `budget-exhausted` mid-run -- the
  exact outcome the warning exists to pre-empt. `derive_max_calls` had always
  multiplied by iterations, so the default and the warning disagreed about
  what the same run costs.

One claim is not fixed, and is recorded rather than hidden. **c-0013** -- one
friend succeeding out of fifty exits `0`, so CI reads success and discards the
rest -- is a change to the exit-code contract rather than a bug fix, and is
left for a decision.

`cmd_run` crossed the then-current line cap twice more along the way, so
`commands/setup.py` now holds everything decided before the first dispatch.

### A friend's scratch no longer lands in the tree it is reviewing

`c-0009`, the one claim from the `dispatch.py` cross-examination that
deadlocked. Judges split on what "scratch inside the isolation directory"
meant, and neither ran it. It means the git worktree: for a repo-scope
friend the working directory IS the snapshot of the code under review, so
pointing `$TMPDIR` and the `$XDG_*` variables at it made the runner dirty
the tree it had just taken a snapshot to keep pristine. A friend running
`git status` to orient itself saw two untracked directories that were not in
the commit it was reviewing, and the CLI's own config sat among the files it
had been asked to critique.

Scratch now goes to a sibling — `<friend>.private` beside `<friend>` under
the round's isolation root — granted to the sandbox as that one directory.
Not the parent: the parent is the isolation root, which holds every other
friend's worktree, and granting it would repeat the `$TMPDIR` mistake one
level down. Torn down with the isolation root, so it needs no cleanup of its
own.

The fix is in the caller. `private_dirs` was never wrong — it wrote under
whatever root it was handed, and `_dispatch` handed it `cwd`. The choice is
now a named function, `childenv.private_root_for`, because nothing named it
before and so nothing could test it. `tests/test_scratch_placement.py` pins
it at both levels, and three of its cases run a real sandboxed process:
the friend can still write to its redirected `$TMPDIR`, the reviewed
worktree is left byte-for-byte as it was found, and a write aimed at a
neighbouring friend's tree is refused.

### The spec's §12.2 divergence said the gap was still open

It recorded that closing confinement "needs verified credential-path
declarations for `claude`, `codex` and `agy`, which this project does not
have". codex's were captured and verified by running it confined in 0.1.5;
codex opts in through `[sandbox] os_confine`, and the doc-scope hole closed
when `readonly_argv` started being emitted in both scopes. Three statements
about the code had stopped being true. The residual gap is now stated as
what it is: `claude` and `agy`, each with the reason it is still out.

The guard that exists to catch exactly this — a doc calling an implemented
feature absent — had a blind spot the shape of a text wrap. It scanned
single lines, and every doc here is hard-wrapped prose, so "not in this
build" and the flag it disclaims routinely land on different lines. It was
strictest on the one formatting these docs never use. Now scans paragraphs,
verified against the wrapped case it previously let through.

## 0.1.5

**The first release published since 0.1.3, and 0.1.3 is what PyPI still
serves.** 0.1.4 was tagged and never uploaded, so anyone who installed this
tool from PyPI is running a version with both confinement holes 0.1.4 fixed:
`codex`, `claude` and `agy` inheriting every exported secret, and a binary in
`~/bin` granting read over the whole home directory. Upgrading is the point of
this release.

On top of 0.1.4, this adds what came out of pointing the tool at its own
source five more times — `normalize.py`, `spawn.py`, `procio.py`,
`crossexam.py` and `dispatch.py` — and closing the last of the recorded gaps.
One more security fix among them: `--unsafe-extra-args "--sandbox
danger-full-access"` bypassed the denied-value screen, because the argv that
was checked was not the argv that ran.

### spawn.py, cross-examined

Eleven claims upheld against the module that runs a friend, six of them about
code written an hour earlier. Eight are fixed here; the ninth is a limitation
rather than a defect and is recorded below.

- **Truncated output reached the extraction path after all.** spawn's
  docstring says a killed friend's truncated output "never enters the repair
  path". That was true of `normalize()` and only of it: `commands/critique.py`
  hands raw stdout to §14.2 extraction gated on `payload is None`, which is
  exactly what a timed-out or overflowed result carries. Extraction is the
  path built to pull meaning out of text nothing else could parse, so it is
  the worst possible destination for a cut-off buffer.
- **A noisy stderr discarded a good answer.** One `overflow_event` was shared
  by both pumps, so a friend that answered correctly on stdout and merely
  chattered on stderr had its valid answer thrown away unparsed. Nothing reads
  stderr for content; its truncation cannot make an answer wrong. Now recorded
  as an annotation while the answer still goes through `normalize()`.
- **Overflow stopped draining rather than stopping accumulation.** The first
  version returned from the pump at the ceiling, leaving the pipe unread — so
  the friend blocked writing and died flushing at exit, and a complete valid
  answer came back as `exit 120`. It now reads and discards, which bounds
  memory just as well and leaves the child able to exit on its own terms.
- **The early-answer probe joined the whole buffer for adapters that could
  never use it.** `answer_is_complete` rejects every ndjson envelope
  unconditionally, while the cheap guard added to avoid that join is *true* on
  almost every poll, since each NDJSON line ends with `}`. The envelope kind
  now settles it once, before the loop.
- **A pump ignored its stop signal while data kept arriving.** The loop
  `continue`d straight past the check after any successful read, so a writer
  trickling bytes kept it from ever running — the thread then lived until the
  byte ceiling stopped it, a bound but not the documented one. Checked every
  iteration now, with a drain window so setting the event still never
  truncates what is already buffered.
- **The stdin pump could block forever.** The output pumps were built
  non-blocking because a descendant can inherit a friend's stdio and hold it
  open; `_pump_stdin` used a plain `write()`, which blocks once the pipe fills
  and nothing drains it. Prompts carry the whole artifact, so "larger than the
  pipe buffer" is ordinary. Now non-blocking on the same selector pattern.
- **Repair amplified a bounded capture into an unbounded cost.** The byte
  ceiling bounded what was captured, not what normalizing it cost:
  `drop_trailing_commas` allocated one list entry per character, measuring 61
  seconds and 308MiB of peak memory on a 32MiB input — per friend, several in
  flight. It now scans between the only characters that can change its state,
  collects the spans it intends to drop before building anything, and returns
  the original string untouched when there are none. The same input takes
  0.005s and no measurable extra memory.
- **`output_truncated` was recorded where nobody could read it.** Its stated
  purpose is to let a reader tell truncation from a friend that said little;
  it was written to the result and to no file, unlike every sibling flag.

Not fixed, and stated rather than implied: a descendant that calls its own
`os.setsid()` leaves the process group and cannot be reaped or reliably
detected. Closing that needs a cgroup, PID namespace or job object, none of
which macOS offers an equivalent of. It remains covered by
`test_setsid_escapee_is_not_reaped` and by the orphan reporting that infers it
from a pipe held open.

spawn.py crossed the then-current line cap again, so the pumps moved to `procio.py`.

### dispatch.py, cross-examined

Eleven claims, eight upheld. Two of them I had already found reading the file
while the run was in flight; the friends reached both independently.

- **The HTTP transport ignored the abort signal entirely.** The exec
  transport has honoured it since signal handling was added — a cancelled run
  must not leave a friend running, nor make the operator wait out a timeout
  they already interrupted. `run_request` never received the event, so Ctrl-C
  on a run with an ollama friend sat until the network deadline expired. The
  request runs on a worker now and the wait ends on abort.
- **The argv that was screened was not the argv that ran.**
  `check_denied_values` fires before `--unsafe-extra-args` are appended.
  `parse_unsafe_extra_args` refuses a denied *flag* on those tokens but never
  looked at denied *values*, so the flag spelling of "turn the sandbox off"
  was blocked while the value spelling —
  `--unsafe-extra-args "--sandbox danger-full-access"` — went straight
  through to the CLI. The final argv is re-screened.
- **The wall-clock ceiling was a ceiling only for friends that behaved.**
  Dispatch hands `run_process` a kill deadline of `spec.timeout +
  KILL_GRACE_S`, a full extra minute, which the cap ignored: a hung friend
  overshot the operator's limit by that minute plus the group escalation
  windows. The cap reserves the grace, and when only the grace would fit
  nothing is dispatched — an existing test asserted the older half-guarantee
  (cap the timeout, ignore the kill) and was updated to the stronger one.
- **The round most likely to trip the argv size limit was the one not
  measured.** `PROMPT_ARGV_WARN_BYTES` was documented as covering every
  friend prompt and only ever ran in the critique round. Judging prompts are
  strictly larger — the same artifact plus the claims under review plus prior
  verdicts. The check is shared now.
- **The stderr sanitizer left attacker-controlled links clickable.** It
  stripped `` ` * _ [ ] < > `` and claimed to neutralize inline links, but
  GFM autolinks a bare `scheme://host` with no delimiters at all, so nothing
  in that strip could reach one; `~~strike~~` used a character outside the
  set too. A friend's stderr is attacker-influenced text — the artifact under
  review steers what the CLI prints. URLs are defanged visibly rather than
  deleted, since the host is usually the useful part of an auth error.
- **Two comments contradicted their own code**, both written earlier the same
  day: the §12.2 block still declared the rule to be "this CLI has no
  read-only mode at all" after `sandbox_confine` was added beside it, and the
  `private_dirs` comment still said self-confining CLIs were excluded after
  codex became both.

Left unsettled, and recorded rather than quietly dropped: two deadlocked
claims — that appending extra_args at the end ignores the flag-ordering rule
`build_argv` documents as a verified trap, and that "scratch inside the
isolation directory" means the git worktree of the code under review for a
repo-scope friend. Both had judges on each side.

### crossexam.py, cross-examined

Eleven claims, and the friends refuted three of each other's rather than
nodding them through. Six upheld and fixed here.

- **A judge was shown its own prior verdict as an anonymous stranger.** One
  set of prior verdicts was built per round and handed to every judge, and
  §5.1 strips the judge's name — so from the first round carrying priors, a
  judge weighing "what did the others conclude" read its own earlier opinion
  back as independent corroboration. Worse than leaking identity: it
  manufactures consensus in the direction each judge already leans, which is
  the exact thing blind presentation exists to prevent. Built per judge now.
- **A re-amended claim could mint a successor id that already existed.**
  `bump_claim_id` derives an id from (number, version + 1) and knows nothing
  about the ledger. When the artifact changes mid-run a loop passes
  `prior=None` — deliberately, so claims settled against the old text are
  judged against the new one — while keeping the accumulated claim list. An
  already-superseded claim is re-seeded contested, amended again, and
  produces the same successor id twice, leaving two different claims under
  one id. Fixed where the id is chosen rather than by asking the caller to
  keep state it discards on purpose.
- **The all-withheld path settled against the full roster.** The other two
  settle paths pass the shrunken one; this passed `specs`, counting friends
  that cannot vote toward quorum — the precise thing shrinking the roster
  exists to prevent.
- **A sub-second remainder dispatched a friend with a zero timeout.** `int()`
  floors, so 0.6s left became `timeout=0`: a friend launched only to be
  killed instantly, spending a call from the budget and reporting a failure
  that marks the run incomplete. Nothing is dispatched under one second now.
- **A loop re-announced a disabled friend every iteration.** The set tracking
  who had already been reported was local to `run_rounds`, which a loop calls
  once per iteration; the spec asks for once per run. It moved onto the
  outcome, where `signatures` already lived for the same reason.
- **A comment was false about the code it cited.** It claimed
  `RepeatTracker` never clears a disabled friend; `record` clears one on any
  success. What actually makes the exclusion permanent is the roster filter
  itself — a friend dropped from `active` is never dispatched again, so it
  never records the success that would re-enable it.

crossexam.py crossed the then-current line cap, so the rules a round applies before
and after dispatch moved to `commands/judging.py`.

### A refused signal crashed the round instead of reporting an orphan

`_signal_group` caught only `ProcessLookupError`, so a `PermissionError` from
`os.killpg` propagated out of `_terminate_group` and out of `run_process`
itself — killing the round rather than the process, and discarding an answer
that in the reported case had already been written and parsed.

Worth recording how it was found. A full test run failed with
`PermissionError: [Errno 1] Operation not permitted`, and that was written off
as interference from a cross-examination running concurrently. Two of the
three failures in that run really were interference; this one was not. agy
raised it independently while cross-examining spawn.py, which is what prompted
reading the exception handling rather than the test output.

EPERM and ESRCH mean opposite things and were being collapsed. ESRCH means
nothing holds that pgid — a clean no-op, the common case for a friend with no
children. EPERM means something *does* hold it and the kernel refused us, so
the group was never reaped and an orphan is exactly what should be suspected.
Reporting that as "gone" claims a cleanup that did not happen. `_group_alive`
had drawn the distinction correctly all along, treating EPERM as alive; only
the signalling half was wrong.

### Every adapter now says how it fails to authenticate, and codex is confined

Four gaps closed, three of which had been sitting behind "nobody has captured
a real failure yet".

- **codex declares auth markers**, captured verbatim from a real 401 on
  2026-08-28. Provoked without touching credentials: point `CODEX_HOME` at an
  empty directory and the CLI finds no auth of its own while `~/.codex` is
  neither read nor written. Not the marker, each for its own reason: `exit 1`
  (codex uses it for a rejected sandbox write and a refused git-repo check
  too), the five-retry reconnect noise, and the websocket connect error a
  plain network failure also prints.
- **claude declares one too**, and as a structured path rather than a stderr
  substring, because under its real flags it states the failure in its own
  JSON: `result: "Not logged in · Please run /login"`. Provoked by denying
  Keychain *read* access to one child process under this runner's own
  sandbox — nothing logged out, nothing written. Deliberately not keyed on
  `is_error` or `terminal_reason: api_error`, which a rate limit sets
  identically; classifying that as auth would stop dispatching a friend that
  only needed to wait.
- **ollama was a category error, not a missing capture.** A local ollama has
  no credentials, so waiting for a captured auth failure meant waiting
  forever. Behind an authenticating proxy it answers 401/403, `http_transport`
  already records the status as `exit_code`, and `classify` already matches on
  exit codes. Those two statuses are specified by RFC 9110 rather than chosen
  by a vendor, which is why declaring them is not the guess §14 forbids.
- **codex now runs under OS confinement** despite having a read-only mode of
  its own. That mode stops it writing and says nothing about what it may
  read: measured, under `--sandbox read-only` alone and asked to list
  `~/.ssh`, it listed the directory; under the sandbox the same request
  returns "the filesystem sandbox denied access". Opt-in per adapter via
  `[sandbox] os_confine`, because blanket confinement would break claude.

Found while doing it: a confined friend could not read its own prompt or
output schema. Both are written to the run directory rather than the friend's
isolation directory, so codex died with `Failed to read output schema file`
the first time it ran confined — opencode had never hit it because it declares
no schema flag. The two files are granted individually rather than by
directory: that directory also holds every other friend's prompt and captured
output.

## 0.1.4

**Upgrade from 0.1.1–0.1.3 if you run `codex`, `claude` or `agy`.** Two holes
in the confinement boundary were open in every one of those releases, and one
of them was announced as closed when it was not:

- **Those three friends inherited every secret you export.** Environment
  filtering was gated on the same condition as filesystem confinement, so the
  three CLIs that confine themselves received no filtering at all. A read-only
  flag stops a CLI writing files; it does nothing about what it can read out
  of its own environment, and an artifact that talks a friend into echoing
  `env` sends every exported token to a model provider. The allowlist 0.1.1
  introduced — and whose arrival that release announced as closing this hole —
  only ever applied to `opencode`.
- **A binary in `~/bin` granted the whole home directory.** A CLI installed as
  a real file in `~/bin` or `~/.local/bin` — the normal shape for a
  curl-installer — was granted `(subpath "/Users/<you>")`, read. That is the
  exact thing this module's docstring says confinement removes.

The rest of this release is the tool being run against its own source, which
is how all of it was found: `opencode` had never once been dispatched
successfully, and a cross-examination of `normalize.py` returned six defects
including a regression introduced three commits earlier.

### A timeout bounded how long a friend ran, not what it cost

c-0002 from the same cross-examination, which the judges ruled out of scope
because it lives in spawn.py rather than in the artifact under review. It was
parked rather than dismissed, and it was real.

stdout, stderr and HTTP response bodies were accumulated with no ceiling. The
documented timeout bounds how LONG a friend may run and says nothing about how
much memory it may make the runner hold -- and friends are dispatched
concurrently, so it was never one friend's memory at stake. A model looping on
generation, the failure this codebase already designs around elsewhere, is the
realistic way to reach it. Measured: an uncapped stream accumulated 13MB where
the cap now holds it to the ceiling exactly.

Each stream is bounded at 32MiB, orders of magnitude above a real critique.
Output that hits the ceiling is never offered to the parser, matching the rule
a timeout already follows and for the same reason: a truncated answer can
still parse, and reporting a friend's partial answer as its whole answer is a
worse failure than reporting none. The run records `output_truncated`, because
a short stdout beside a long duration is otherwise indistinguishable from a
friend that simply said little.

On the HTTP side it was specifically the success path that was unbounded --
the error path beside it had capped its body at 500 bytes all along.

Found while fixing it: the early-answer probe joined the entire stdout buffer
on every 50ms poll, which is quadratic across a run. Affordable to overlook
only while output was unbounded in the first place; it now settles the same
question from the last chunk without joining anything.

spawn.py crossed the then-current line cap, so process-group reaping moved to
`procgroup.py`.

### normalize.py, cross-examined

Six defects in the module that parses untrusted friend output, found by
pointing the tool at it with codex, claude and agy. Three were HIGH and
settled unanimously; all six were reproduced here before being fixed.

- **The early-answer stop discarded the answer it existed to preserve.**
  Shipped three commits earlier. Breaking the wait loop is followed by a
  process-group sweep, so the exit code becomes the signal *we* sent, and
  `if returncode != 0` marked the friend failed: measured
  `normalize succeeded: True` beside `failure_reason: exit -15`. agy's
  answer-then-hang path went from a slow success to a fast failure, which is
  worse than the hang it replaced. The existing test could not see it — its
  payload was agy's ERROR object, which fails normalization anyway, so a
  discarded answer and a preserved one looked identical.
- **The trailing-comma repair was quadratic on exactly its stated input.**
  `(?:,\s*)+(?=[}\]])` carried the note "Verified linear with this
  pattern", and is — when the comma run ends in a bracket. When it does not,
  every start position rescans the run: 16k commas took 7.5s against 0.3ms
  for the same count with a bracket. The cited threat, a repetition-looping
  local model, emits the unbracketed case; and `normalize()` runs *after*
  the process is killed, so that cost lands past the timeout meant to bound
  it. Replaced with a single linear pass.
- **That pass is also string-aware**, which the regex could not be:
  `{"a": "x, }"}` was rewritten to `{"a": "x}"}` — valid JSON, silently
  different value. Repair is structural and has no business editing content.
- **"Latest first" never fixed the codex progress bug it claimed to fix.**
  `extract_json` ranks globally by tier and short-circuits on tier 0, so
  ordering only breaks ties. Schema-valid progress narration (tier 0, carries
  `findings`) beat a real `{"no_findings": true}` answer (tier 2) from any
  position — including with the real answer first. An ordered source now
  takes the first candidate that succeeds under the contract; a single
  document keeps tier ranking, so a stray marker still loses to real findings.
- **An envelope rule could not express the match its own comment described.**
  codex.toml documented "the item.completed event whose item.type is
  agent_message" and declared only the first half, so it matched every
  item.completed — reasoning, command-execution and file-change items
  included. Verified live: a reasoning item's text was extracted as the
  answer. Rules take an optional second condition now.
- **The Envelope docstring reasoned from a false premise**, claiming all five
  shipped adapters declare an envelope and that the no-envelope path is
  reserved for adapters nobody has run. ollama declares none and takes that
  path on every run.

normalize.py crossed the then-current line cap during this, so the envelope machinery
moved to `envelopes.py` — "where the answer lives" apart from "turn text into
a validated payload".

### opencode had never been dispatched, and could not have been

The first crossexam to include `opencode` — the one adapter with no schema,
no read-only mode of its own, and therefore the only one that runs under OS
confinement. It failed in 0.06 seconds, in every round, with `error: An
unknown error occurred (Unexpected)`. It had never been dispatched in a real
run before, so the confinement path shipped in 0.1.0 had never executed
against the CLI it exists for.

Three separate things were wrong, each hidden behind that one message:

- **It could not write its own log.** opencode opens
  `~/.local/share/opencode/log/opencode.log` before it will do anything and
  exits if the open fails. The profile granted that directory read-only.
  Adapters can now declare `[sandbox] write`, which stays empty for every
  adapter that has not earned it.
- **It could not read the temp directory.** It runs on bun, which keeps its
  cache directly in `$TMPDIR` — so granting the friend's own isolation
  directory, which lives there, was not enough. Adapter paths now expand
  `$TMPDIR` as well as `~`, and a declared path is granted alongside its
  real path: `/tmp` is a symlink to `/private/tmp` and `$TMPDIR` sits under
  `/var/folders`, so granting only what was written granted nothing at all.
- **It had no credentials.** `opencode auth list` reports where it actually
  looks, and on the machine this was captured from it named `GEMINI_API_KEY`
  and `HF_TOKEN` — neither in the adapter's allowlist, so a confined
  opencode reached its provider and was refused by it.

With those fixed it starts, runs for a minute rather than dying instantly,
and reaches its provider. It also produced the first auth marker of the kind
§14 actually describes — a CLI naming the failure in its own structured
output, `{"error":{"name":"ProviderAuthError"}}`, rather than the stderr
sentence agy needed. agy's remains a recorded divergence; opencode's is the
shape the spec asked for.

The machinery around the failure behaved correctly throughout, which is worth
recording: the environment was filtered to eight variables, the repeat
tracker disabled opencode after two identical failures, the run reported
itself incomplete, and the shrunken roster was named in the report.

Cross-examining `sandbox.py` immediately afterwards found three defects in
that fix, and the corrections collapse into something better than what it
replaced:

- **The `$TMPDIR` grant exposed every other friend.** Isolation directories
  are created there, so reading it meant reading other friends' trees and
  every other same-user temporary file.
- **One log file was paid for with the whole state directory**, which
  outlives the run: a friend could corrupt saved sessions or auth state that
  a later run depends on.
- **The isolation directory itself was the one path never resolved**, so on
  macOS the profile granted `/tmp/...` while the kernel saw
  `/private/tmp/...` — a friend denied write access to its own working
  directory, by the module that states the resolve-paths rule for
  everything else.

A confined friend now gets a private scratch and state directory *inside*
its isolation directory (`TMPDIR`, `XDG_DATA_HOME` and their neighbours), so
opencode writes its log where the round deletes it and needs no grant
outside the boundary at all. Redirecting where a CLI thinks its state lives
beats widening the sandbox to reach the real one.

### Three friends were inheriting every secret you export

The same crossexam's highest finding, and the only one in this batch that
was not about a change made an hour earlier.

Environment filtering was gated on the same condition as filesystem
confinement — `if not adapter.readonly_argv` — so codex, claude and agy, the
three CLIs that confine themselves, received no environment at all and
inherited the operator's whole shell. A read-only flag stops a CLI writing
files; it does nothing about what it can read out of its own environment,
and an artifact that talks a friend into echoing `env` sends every exported
token to a model provider. The allowlist 0.1.1 introduced — and whose
arrival that release announced as closing this hole — only ever applied to
opencode.

Every exec friend is filtered now. Verified against all three before the
coupling was cut: each authenticates under the allowlist, because their
credentials are files under `HOME` rather than variables.

The run's record follows dispatch again — every exec friend counted, HTTP
friends excluded because there is no child process to deny anything to, and
a host with no sandbox now reports that the filesystem is unconfined *while
the environment is still filtered*. The previous wording understated the
protection as badly as the original overstated it.

### Waiting twelve minutes for an answer already in the pipe

agy, on its error path, writes its JSON and then does not exit until its own
`--print-timeout` elapses. Measured across seven cross-examinations: eleven
successful runs exited about 2.5 seconds after the work they reported, and
all three hangs exited at 906 seconds having reported 163, 372 and 482 — up
to twelve minutes spent waiting for a process that had already answered.

Nothing on this side was wrong: stdin is closed, and §11.3's timeout
reconciliation was doing exactly what it says. So the fix is narrow. A
`json_path` adapter's contract is that stdout **is** one JSON object, so
once it parses, the answer is in hand and the run stops waiting. Restricted
to that envelope kind on purpose: an NDJSON friend streams events and codex
emits a schema-shaped progress message *before* its real findings, so the
same check there would truncate the thing it is waiting for. The run records
`stopped_after_answer`, because a reader comparing a friend's wall clock
against the CLI's own report of itself should not have to guess.

Found while testing it: `cwd=str(cwd)` turned `None` into a literal
directory named `None`, and Popen's `FileNotFoundError` was reported as
**"binary not found"** — sending a reader to hunt for a CLI that is
installed. It now names whichever is actually missing.

### `--merge orchestrator` works with `--mode loop`

It was refused, and the refusal was honest about why: a loop halts once per
iteration and would resume into mid-flight state — a budget, a dry-round
streak, a claim set — that the build had never reconstructed.

All of it was already on disk. States and notes in `run.json`, verdicts in
the ledger, discard signatures derivable from those, iteration and streak in
the metadata. The one thing genuinely missing was that **the halt path
recorded none of it**: the completion path wrote `iterations_run`,
`dry_streak` and `claim_states`, so a resumed loop re-entered knowing only
that it had been interrupted. Both paths build the run's metadata the same
way now — a halted directory a resume cannot read is worse than no halt.

A resumed loop re-enters the iteration it halted in, inherits what earlier
iterations decided, and carries on; the next iteration halts for its own
adjudication.

### A binary in `~/bin` granted the whole home directory

From the same crossexam, and confirmed by running it before it was fixed: a
CLI installed as a real file in `~/bin` or `~/.local/bin` — the normal shape
for a curl-installer or a single-file binary — was granted
`(subpath "/Users/<you>")`, read. That is the exact thing this module's own
docstring says confinement removes.

The rule was "the parent of any directory named `bin`", which is right for a
symlink into an installation (`~/.opencode/bin/opencode` needs the 61MB
`node_modules/` beside it) and wrong for everything else: a real file in
`~/bin` resolves to `~/bin`, whose parent is your home directory. An install
root must now look like one — a `lib`, `libexec`, `share` or `node_modules`
sibling — and the home directory is never one, whatever it happens to
contain.

Two related corrections, both about the boundary describing itself
accurately:

- The generated profile is written into the run directory **to be audited**,
  and its comment claimed link-local and cloud-metadata endpoints were
  denied while emitting only a `localhost` rule. It now says outright that
  SBPL cannot express a numeric address and that `169.254.169.254` stays
  reachable.
- `--ro-bind-try` was documented as used "throughout" when the system set
  and the working directory bind hard, and `read_paths` was documented as
  "the resolved path of the binary" when it carries up to three directories.

The rest of the fifth crossexam's findings -- the eight the 0.1.2 batch left
open -- plus two defects that surfaced while testing them.

- **Friends reviewed the live file, not the frozen copy.** §4.1 lists "the
  frozen artifact" among a friend's three inputs and `artifact_hash`
  attests to those bytes, but every dispatch re-read the live path, which
  made the frozen read dead code. An artifact edited between a halt and a
  resume was judged while run.json still reported the original hash, and
  `afriend resolve` compared locations against a copy nobody had reviewed.
  A loop re-freezes per iteration instead, so the copy, the hash and what
  friends read are the same bytes.
- **A `fixed` resolution could be accepted for a file nobody touched.** The
  snapshot was taken only for repo-scope friends or `gate`, but `afriend
  resolve` accepts any run directory and never reads the mode -- so a
  doc-scope crossexam recorded no snapshot, every location verified as
  `unverifiable`, and `unverifiable` does not refuse `fixed`. The snapshot
  is taken whenever there is a repository; it is a commit object built from
  the index, with no worktree and no checkout.
- **A symlinked artifact reviewed the wrong repository.** Repository
  selection resolved the artifact before asking git which repo enclosed it,
  so `repo-A/docs/spec.md -> repo-B/spec.md` snapshotted repo-B. The path
  the operator names picks the context; the link's target supplies only the
  bytes.
- **Two concurrent resumes shared one run directory.** A fresh run is
  protected by the "already exists" refusal, but a resume deliberately
  reopens a directory that has one, so two CI workers could dispatch the
  same round twice, append duplicate records to one ledger, and overwrite
  each other's run.json. An advisory lock now refuses the second with an
  explanation.
- **The fan-out was unbounded**: one thread, one process and one worktree
  per friend, all at once. A large generated roster could exhaust file
  descriptors or a provider's rate limit before repeat detection saw a
  single failure. Bounded at eight, which a hand-written roster never
  reaches.
- **The wall-clock ceiling bounded the gaps between rounds, not the run.** A
  friend dispatched a second before it expired ran its own full timeout
  past it -- 900 seconds by default -- and a run that finished in that
  round reported no ceiling hit at all. Every friend's timeout is capped at
  what is left.
- **Nothing had ever executed the wall-clock branch.** `Budget.out_of_time`
  had a unit test; the code that calls it did not, because an end-to-end
  run cannot wait two hours and the check read the clock directly.
  `AF_CLOCK_OFFSET_S` moves the clock the run reads, so the same arithmetic
  runs against a clock a test can advance.

Two more, both found by writing that test:

- The first clock injection cancelled itself out -- the offset was added to
  the run's start as well as to each reading -- so the ceiling could never
  be reached however far the clock was moved.
- A ceiling hit in the iteration loop exited **1**, not 11: `ceiling_hit`
  was only ever read off the crossexam outcome, and a budget exhausted
  before any crossexam existed left the operator with a plain failure and
  no mention of the ceiling they had set.

Also: dead comments and a dead type alias left by the `commands/` split are
gone, `JUDGING_MODES` is defined once rather than twice, `cmd_run` crossed
the line cap again and the revision an iteration reviews now lives in one
function (`environment.freeze_revision`), and the README installs from PyPI.

## 0.1.3

**The first release published to PyPI.** 0.1.2 was tagged but never
published, because building it turned up the reason to look: `afriend
--version` printed `0.1.0` from a 0.1.2 wheel.

- **The reported version had drifted two releases.** `__version__` was a
  literal in `__init__.py`, and nothing compared it to `VERSION` -- the
  file that drives the build, the plugin manifests and the wheel metadata
  all agreed with each other while the string a user actually sees did not.
  It is derived now: from `VERSION` in a checkout, from distribution
  metadata when installed. `scripts/check_version_sync.py` checks it
  alongside the manifests, so the next spelling that reintroduces a literal
  fails the gate.
- **The test for it passed by construction.** `test_af_reports_version`
  asserted the output started with `"afriend "` and never looked at the
  number, which is exactly how an installed 0.1.2 could print 0.1.0 with
  the suite green. It compares the number now.

## 0.1.2

**Upgrade from 0.1.1 if you use `--mode gate`, `--mode loop`, or run friends
confined.** A gate could clear without checking anything, a run's record of
withheld secrets could describe a filter that never ran, and a loop could
judge one revision's wording against another revision's code.

Everything below was found by pointing the tool at its own source: five
cross-examinations, each one reviewing the file the previous one's fixes had
just changed. Every round found defects in the round before it.

### Doc scope was the unguarded half

Every friend is downgraded to doc scope when the artifact is not inside a git
repository. That path had never been exercised against a real CLI. Two
defects, found by finally running it:

- **codex could not run in doc scope at all.** It refuses to start outside a
  git repository — `Not inside a trusted directory and --skip-git-repo-check
  was not specified` — so it failed before the model saw the prompt, every
  time. Adapters can now declare `doc_argv` for flags a CLI needs in order to
  *start* in a bare directory.
- **Doc scope dropped the CLI's own read-only mode.** The reasoning was "doc
  scope has no repo to protect", which skips that there is still a
  filesystem — and that doc scope is exactly where a read-only-capable CLI
  gets no OS confinement either. Measured, not inferred: real codex in a bare
  directory with no `--sandbox` flag, asked to write outside its working
  directory, did so on the first attempt. Fixing only the first defect would
  have turned "fails to start" into "starts able to write anywhere", so the
  two ship together.

### A crossexam that produced zero verdicts

Pointed `--mode crossexam` at `verdicts.py` with codex, agy, and claude. Two of
three friends failed every round; the failures were worth more than the
verdicts would have been.

- **claude had never produced output under a schema.** `--json-schema` takes
  the JSON itself; every adapter was handed a file path, so claude failed
  before the model saw anything. The third of three native-schema adapters
  found broken the same way, after codex and agy in 0.1.1 — and for the same
  reason: no test ran a real CLI under a schema. Adapters can now declare
  `schema_inline`, and claude's envelope reads `structured_output`.
- **Discard fired on nothing.** Once the repeat tracker disabled both other
  judges, two more rounds ran with nobody dispatched and every claim ended
  `discarded` — "judges looked twice and could not verify" — when no judge
  had looked at all. A judge the tracker withholds now counts as one that
  never reported (§7.2 M12), those claims read `incomplete`, and a round in
  which every judge is withheld ends the run instead of burning the rest.
- **Discard compared non-consecutive rounds.** `unproven` in round 2,
  `contested` in round 3, `unproven` again in round 4 was compared against
  round 2 and discarded — closing a claim with live disagreement on the
  record. codex raised this while reviewing the file; a reachability test
  confirmed it before it was fixed.
- **The first real auth marker.** agy's login had lapsed, and it said so only
  on stderr: `Error: authentication required. Run 'agy' to log in, then
  retry.` §14's marker kinds could not express that, so adapters may now
  declare `stderr_contains` — restricted to a sentence captured verbatim from
  a real failure (recorded as a divergence in the spec's §20). Beside it,
  the near-miss that must not be adopted: `authentication timed out` is what
  agy says when it cannot *reach* the auth endpoint.

### What the second crossexam found

The same three friends, run again on `verdicts.py` after those fixes. All
three succeeded in rounds 2 and 3 -- twenty verdicts, two claims
settled-upheld -- and the round-1 failures, the verdicts, and a two-day-old
process found along the way each turned into a fix.

- **codex's real findings were dropped.** Under `--output-schema` codex emits
  its progress narration as `agent_message` events, each forced into the
  schema's shape: "I'm inspecting the repository..." arrived as a valid
  findings object with `location: null`, before the answer. The normalizer
  keeps the first candidate that ranks best, so the progress line was
  recorded as a claim (and duly discarded) and the answer -- a high-severity
  finding about amendment wording -- was never seen. An NDJSON envelope now
  offers its matches latest-first: in an event stream the final event is
  the answer.
- **The abort handler could deadlock the run it was aborting.** A second
  SIGTERM pending while the handler's first invocation was inside
  `abort_event.set()` ran the handler again, nested, on the same thread; the
  nested `set()` blocked on the lock its own caller held. Found as a process
  from a crossexam two days earlier, still alive with five invocations
  nested on its main thread; reproduced with three back-to-back signals --
  GNU `timeout` alone sends two. The handler is re-entrancy guarded now, and
  a probe forces the interleaving in the suite.
- **`incomplete` was run-level.** The fix above made a withheld judge count
  as one that never reported -- for every below-quorum claim in the run, so
  one unrelated friend's failure marked claims whose own judges had all
  reported `incomplete` and reset their discard signatures. The judges of
  this run raised it. It is per claim now: a claim is `incomplete` when one
  of *its* judges was silent; the run-level flag stays.
- **`discarded` cleared a gate.** The spec says everything but
  `settled-refuted` needs a Resolution; the comment above the set said only
  `settled-refuted` clears; the set also cleared `superseded` and
  `discarded` (settled-upheld by both judges). A discarded claim is one
  nobody could check, and a gate passing on that is the failure the tool
  exists to prevent -- it blocks now. `superseded` is exempt rather than
  clearing: its successor carries the question.
- **The late-amendment note fired for any downgraded amendment**
  (settled-upheld by both judges): the evidence rule rewrites `amended` to
  `unproven` in any round, and the detector could not tell that from the
  final-round rewrite, so a round-2 amendment with unverifiable evidence was
  reported as "in the final round ... counted as upheld", with advice to
  add rounds that would change nothing.
- **agy's own error message was hidden.** `{"status":"ERROR","response":"",
  "error":"timeout waiting for response"}` was reported as "the adapter may
  need an envelope path". A json_path envelope can now name an
  `error_path`, read only after normalizing has failed, so the failure
  leads with what the CLI said. agy then stayed alive until the runner's
  900 s ceiling and left orphans -- its problem, but a fifteen-minute round
  is the cost.

### What the third crossexam found

Run again after those fixes, same roster, same file. Every friend succeeded
in every round; nine claims, twenty verdicts, seven settled-upheld, none
garbage, none discarded. Two of the upheld claims changed rules that were in
the spec.

- **A final-round amendment was rewritten to `upheld`.** The rule existed so
  no successor could be created with no round left to judge it. On this run
  both judges of one claim said its headline was false, amended it in the
  final round, and the rule turned their rewrites into `settled-upheld` --
  "judges unanimously agreed the claim stands". It was also wrong in loop
  mode (claims carry into the next iteration) and for a lone judge (whose
  amendment could never produce a successor). Gone: an amendment is a
  rewrite in any round, a lone judge's included; a successor created by the
  last round stays `incomplete`, is named in the report, and blocks a gate.
- **The ledger identity dropped the model.** `codex:ops:gpt-5` and
  `codex:ops:gpt-5-mini` shared `codex/ops`: quorum counted two judges,
  one verdict survived, and which one depended on `--friend` flag order --
  flag order could clear a gate. The identity is the roster unit now
  (`cli/lens`, then `@model` and `+effort` when set; existing ledgers are
  unchanged), a repeated entry is refused up front in any mode that judges,
  and `judges_for` counts each identity once.
- **A claim nobody could judge was `discarded` after two rounds**, because
  its verdict signature was `()` both times and `() == ()`. "Judges looked
  twice and could not verify" was being said of a claim no judge was shown.
  An empty signature never discards.
- `gate_blocked` and `summarize` had no callers -- the gate is
  `resolutions.blocking_claims`, whose docstring still said `discarded`
  clears. Both deleted, docstring fixed. `loop_should_terminate` now states
  the precondition its caller meets, and the filter that meets it has a
  test. The judge prompt says an amendment must leave the claim's evidence
  standing, since a successor inherits it.

### What a review of that batch found

The amendment and identity changes above were right about `crossexam` and
wrong about `loop`, where claims carry from one iteration to the next.
Reproduced by running the tool, all three:

- **A superseded claim was re-judged every iteration.** Each iteration
  re-seeded every claim `contested`, so a claim an earlier iteration had
  already settled was judged again -- and an amended one produced a
  successor under the same id each time, since claim ids count versions
  rather than records. A three-iteration loop wrote `c-0002@2` into the
  ledger three times. Terminal is terminal across iterations now.
- **A claim no friend could judge held the loop open forever.** An amended
  claim's successor inherits both the author's and the amenders' origins,
  which on a two-friend roster is the whole roster: no independent judge,
  `unproven` for good. Since the empty-signature fix above (correctly)
  stopped discarding it, the loop waited for it and ran to its iteration
  ceiling -- twelve judging rounds where three would do. A loop no longer
  waits on what no further iteration could change; the claim is still
  reported and still blocks a gate.
- **"No round was left to judge it" was told to the operator once per
  iteration**, for a successor the next iteration went on to carry. That
  ceiling is per iteration; the message now waits for the last one.

Three more from the same review, none loop-specific:

- The run-level `incomplete` flag was being set for an unjudgeable
  successor. It means "a required friend failed" (§7.2 M12) and the report
  says so in those words; no friend had failed.
- The duplicate-identity guard ran before the preset filled efforts and
  before `--model`/`--effort` (§10.1 layer 4), so it missed the collisions
  those create -- `--friend codex:ops:gpt-5 --friend codex:ops --model
  gpt-5` resolves to two friends with one identity -- and it refused
  rosters whose duplicate entry `--max-friends` would have dropped. It runs
  last now, on the roster the run will actually use.
- **`--model` and `--effort` were not restored on resume.** Now that they
  are part of the ledger identity, a run resumed without them re-resolved
  its friends under identities the ledger did not hold, and a claim whose
  author no longer matched its origin was handed its own claim to judge.

Also: an unsettled claim with no verdicts says why instead of sitting under
a heading promising both sides quoted, and `Rounds run:` counts the highest
round the run reached rather than the last iteration's -- which, once a
final iteration could legitimately run no judging round, read "1" for a run
that had just spent eight.

### What the fourth crossexam found

Pointed at `commands/crossexam.py` -- the file the last two commits
changed, and the first target that was not `verdicts.py`. Nine claims,
eight settled-upheld, one settled-refuted. Almost all of them were about
the loop carry-over those commits had just introduced.

**A loop block carried states and nothing else**, and four claims followed
from that one omission. Each iteration built a fresh outcome, so a claim
deadlocked in iteration 1 was printed under "Unsettled" with "No verdict
was cast on this claim" -- the line added one commit earlier -- while both
judges' reasoning sat in the ledger; later blocks' judges never saw earlier
arguments; a required friend's failure in an earlier iteration was
forgotten, so a run that lost a judge reported itself complete; and the
discard rule, which needs two consecutive rounds, could never fire in a
loop whose blocks hold one judging round each. A block now inherits the
previous one's verdicts, notes, discard signatures and `incomplete` flag.

**Carried states were not tied to the artifact.** A loop re-reads the
artifact precisely to pick up a revision, and a claim settled against the
old text is not settled against the new one -- carried across an edit, the
report goes on naming a defect the edit may have removed. The carry now
stops at any change to the artifact, and the run says it re-opened those
claims.

**A friend the repeat tracker disabled was still counted as a judge.**
`RepeatTracker` never clears a disabled friend, so it was recorded as
"missing" every round for the rest of the run: its claims were pinned at
`incomplete`, never `unproven`, so never discardable, so a loop could not
converge on them. It leaves the judging roster now -- quorum counts who can
still vote -- and the shrunken roster is reported rather than implied. The
judges refuted the claim's headline (it does not pin *every* claim, and
disabled friends were never re-dispatched) and upheld the narrower defect.

Three smaller ones from the same run:

- `_prior_verdicts_by_claim` never reduced to one verdict per judge, so
  from round 4 a judge's prompt showed one judge's round-2 and round-3
  verdicts as two anonymous reviewers -- §5.1 strips the judge and carries
  no round. A manufactured consensus, in the prompt the next judge reads.
  The file's own comment listed three sites where this accumulation bug had
  been fixed; this was the fourth.
- The call-budget precheck counted judges the repeat tracker would drop, so
  a run could stop `budget-exhausted` with room for the one judge it would
  actually have dispatched.
- A successor created at the last round of a *non-final* loop block was
  left `contested` with no note, on the assumption the next iteration would
  judge it. The loop can stop first, and such a successor cannot even hold
  it open, so the report said "judges disagreed" about a rewrite no judge
  had seen.

### What the fifth crossexam found

Pointed at `commands/run.py`. Thirteen claims, twelve settled-upheld. Two
of them are the worst kind this tool can find: a run record that asserts a
protection that did not happen, and a gate that cannot gate exiting 0.

- **`env_withheld` described a filter that had not run.** It is the run's
  record that secrets were kept from confined friends, and it was computed
  by passing `--pass-env` into `childenv.withheld`'s *adapter* slot -- so
  the adapter's own pass list was never consulted. opencode declares six
  API keys in its `pass` list, dispatch hands all six to the child, and all
  six were reported as withheld. Nothing checked whether a confinement
  mechanism existed either, so an unsandboxed run that filtered nothing
  still produced a full withheld list. Both fixed: the list is computed per
  friend from the same inputs dispatch uses, only when a mechanism exists,
  and a name counts as withheld only if no confined friend received it. A
  run with no mechanism now says the environment was NOT filtered.
- **§8.3 was a comment, not a rule.** One friend plus `crossexam`, `gate`
  or `loop` must hard-error (exit 3); the code appended a downgrade and
  ran. With one friend no judge is independent of any claim, so a `gate`
  run settles nothing, blocks on nothing, and exits 0 -- CI reads "gate
  clear" from a run that structurally could not check anything. The
  `DEGRADED_MODES` constant that encodes the rule existed and was wired to
  nothing.
- **A loop could review two revisions at once.** The snapshot was taken
  once before the loop, so re-reading the artifact each iteration asked
  friends to judge new wording while repo-scope friends were checked out at
  the old commit: claim and evidence from different revisions, in one
  verdict. The repository is re-snapshotted when the artifact changes.
- **Resume re-resolved the roster.** "A resumed run rebuilds its whole
  configuration from run.json" was not true: `resolve_friends` ran
  unconditionally, the recorded roster was never consumed, and
  `max_friends`, `pass_env`, `unsafe_extra_args`, `i_accept_unsandboxed`
  and `keep` were not restored either. A roster file edited between halt
  and resume, or a CLI installed in the meantime, could change quorum.
- **A test passed by construction**: `test_a_friend_that_recovers_is_not_
  disabled` used two friends that never failed, so the tracker it meant to
  exercise was never engaged.

Two existing tests had encoded the pre-§8.3 behaviour -- a single-friend
gate exiting 1, and the preset test running one friend -- and were changed
to two friends. `cmd_run` crossed the then-current line cap with the refusal in it,
so which friends a run dispatches now lives in one place,
`friends.roster_for_run`, including both rules that can stop a run before
anything is spent.

A duplicated block in `cmd_run` also ran the resolve/validate/downgrade
sequence three times over, calling `resolve_friends` three times and
reassigning `specs` *after* confinement had been computed from an earlier
copy. Visible in any real report as the same downgrade printed twice.

## 0.1.1

**Upgrade from 0.1.0 if you use `codex` or `agy`.** Both shipped schemas were
rejected by every schema-enforcing CLI, so cross-examination could not work
with either friend. Found by pointing the tool at its own source with a real
roster — the first thing it did was fail two of its three friends.

- **codex had never produced output under a schema.** OpenAI's strict
  structured-output mode requires `additionalProperties: false` on every
  object and `required` naming every property; neither schema had them, so
  the API rejected the request before the model saw the prompt.
- **agy failed every judging round.** The verdict schema's
  `evidence_assessment` enum contained `null`, which it rejects outright.
- The friend prompt contradicted the fixed schemas, telling friends to send
  one of `findings`/`no_findings` when strict mode requires both.

None of this was caught by 700 tests, because every test used the fake friend
(no schema) or ollama (`schema=False`).

### Confinement

Two holes straight through the middle of the sandbox, from the same review:

- **The environment was not filtered.** A confined friend inherited every
  secret exported in the runner's shell — 61 variables on the machine this
  was found on, four of them API tokens for unrelated services — readable
  without touching a single forbidden path. It now receives an allowlist,
  and the run records how many names were withheld (names only, never
  values).
- **Host-local networking is denied on macOS.** `127.0.0.1` was reachable, so
  a local database or another dev server was one request away.

Still open, and stated rather than implied: SBPL cannot filter numeric IPs, so
cloud metadata stays reachable on macOS; `bwrap` has no selective filtering at
all, so Linux keeps shared networking. Both need an egress proxy, which was
investigated and deliberately not built -- the macOS half is viable
(`localhost:PORT` does parse, and codex and agy both honor `HTTPS_PROXY`), the
Linux half has no stdlib answer, and the whole thing stops lateral movement
rather than exfiltration, since a friend must reach its own model to work.
`sandbox.py` records the measurements so the next attempt starts from them.

- The binary allowlist assumed a CLI's libraries sit beside its executable.
  They do not for any package-manager layout — `opencode` keeps a 61MB
  `node_modules/` beside `bin/`.

## 0.1.0

First release. Dispatches a spec, plan, or review to other agent CLIs as
independent adversarial reviewers, then makes them argue about what they
found.

### Modes

- **`report`** — one round, every friend critiques in parallel, claims merge
  into one ranked report.
- **`crossexam`** — friends then judge the claims they did not write, blind,
  until each settles, deadlocks, or hits a ceiling.
- **`gate`** — every non-advisory claim that did not clear needs an explicit
  resolution. This is the mode that fails a build.
- **`loop`** — repeats until two consecutive rounds surface nothing new.

`afriend resolve` records a resolution and re-reports the gate. `afriend
init` writes a roster from what is installed. `afriend doctor` reports what
each friend can actually enforce, with `--json` and `--gc`.

### Friends

`claude`, `codex`, `agy`, `opencode`, and local models over `ollama`'s HTTP
API. Adapters declare what each CLI can enforce rather than assuming: schema
support, read-only mode, whether its effort level can be verified at all.

### What it refuses to fake

Most of the design work went into *not* claiming more than is true.

- **Blind presentation.** A judge is never told who wrote a claim — not the
  friend, and not the lens either, since round-robin assignment makes a lens
  identify its author just as surely.
- **Deadlocks are reported, never resolved.** Two judges who disagree leave
  the claim `deadlocked` with both sides quoted verbatim. Nothing here is
  entitled to break the tie by majority.
- **A judge that could not check the evidence settles nothing.** A verdict
  carrying `unverifiable` is downgraded before anything counts it, so no
  claim is ever dismissed on the strength of nobody having looked.
- **A resolution is an attestation.** The runner cannot know a defect is
  gone; it checks whether the location you named changed, and says which of
  three things it found. The one thing it refuses is `fixed` at an unchanged
  location.
- **Deduplication is judgment.** `--merge exact` under-merges on purpose;
  `--merge orchestrator` halts with exit 10 and asks.
- **No `--max-spend-usd`.** A dollar cap needs per-CLI cost reporting nobody
  has captured, and a flag that silently never fires is worse than none.
  `--max-calls` is derived from your roster and actually enforced.

### Containment

A CLI with no read-only mode of its own runs under `sandbox-exec` (macOS) or
`bwrap` (Linux), or it is refused. The macOS profile was built by
measurement, not documentation. What it removes is other repositories, SSH
and cloud keys, and the rest of your home directory; what it cannot remove is
network access and the friend's own credentials, which it needs to work at
all — stated plainly rather than implied away.

Rosters supply values only. There is no mechanism for a file to inject a
flag, and a repo-local roster is never loaded automatically: a cloned
repository does not get to choose who reviews it.

### Known gaps

- **claude and agy are still not OS-confined**, and each for a stated reason
  rather than for want of effort. claude keeps its credentials in the macOS
  Keychain and reports `Not logged in` under any profile that does not grant
  `~/Library/Keychains`; granting it would hand a friend every credential the
  operator has, which is worse than the gap. agy is left untested on purpose,
  because provoking its re-authentication has already cost one login. Both
  still engage their own read-only modes in every scope, so neither is
  unrestrained — what they lack is read protection.
- `quorum_partial` (spec §7.2) is not emitted, and will not be: the
  per-claim state and the run-level `incomplete` flag already say it, and a
  third spelling is one more thing to keep true.

See `docs/design-spec.md` for the design and its recorded divergences.
