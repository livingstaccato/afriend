# Installation and plugin troubleshooting

Choose what you need in each terminal.

- `uv tool install afriend` installs the `afriend` command-line tool.
- A host plugin or skill folder installs the `review`, `status`,
  `configure`, `resolve`, and `chat` skills.
- `afriend chat setup --install` adds chat receivers for supported CLIs on
  PATH. You can use chat without installing the full plugin.

## Other ways to install the CLI

```bash
# Directly from git
uv tool install git+https://github.com/livingstaccato/afriend

# From a local checkout
git clone https://github.com/livingstaccato/afriend
cd afriend
uv tool install .
```

## Optional telemetry

Base `afriend` has zero runtime dependencies and emits no telemetry. If you
want structured events, spans, and metrics for runs, rounds, friend dispatches,
and local chat operations via `provide-telemetry`, install the optional extra:

```bash
uv tool install "afriend[telemetry]"
```

Telemetry stays off even when installed unless you opt in via the environment:

- `AFRIEND_TELEMETRY=1` (or `true` / `yes` / `on`) enables collection; set
  `AFRIEND_TELEMETRY=0` to force it off even if other variables are set.
- Any non-empty `PROVIDE_TELEMETRY_*`, `PROVIDE_OTLP_*`,
  `OTEL_EXPORTER_OTLP_*`, or `OPENOBSERVE_URL` variable also activates
  collection automatically. When `OPENOBSERVE_URL` is set (optionally with
  `OPENOBSERVE_USER` / `OPENOBSERVE_PASSWORD` / `OPENOBSERVE_ORG` /
  `OPENOBSERVE_STREAM`) and `OTEL_EXPORTER_OTLP_ENDPOINT` is unset, `afriend`
  derives the OpenObserve OTLP endpoint and Basic auth header automatically.

Spans nest as `afriend.run` -> `afriend.round` -> `afriend.friend.dispatch`, so
one trace shows a whole review with each friend's call under its round.
Metrics and events cover run and round outcomes (status, gate decision,
ceiling hit, claims by severity and cross-examination state), each friend
dispatch (duration, prompt and response size, a bounded failure category,
whether it ran OS-confined), declared token usage and reported model, claim
resolutions (`afriend resolve`) and exports (`afriend export`). A
`doctor --probe` run is tagged `kind=probe` so it stays out of review totals.

All telemetry hooks are best-effort and never block, abort, or alter `--json`
stdout output.

## Check that a friend can start

`afriend doctor` gives the full detail for each provider: its readiness and the
controls it can enforce. `ready` is only a lookup. `afriend doctor --probe` runs
one small test review through each friend, confined as a real run confines it,
so a CLI that cannot start under the sandbox shows up before a review does. The
probe makes real model calls on your own logins. Each friend's line reports how
long it took; a friend the runner refused before launch has no duration.

## Add the skills to a host

The Python wheel carries the whole skill payload, host manifests included.
`afriend skills update` writes it to `$XDG_DATA_HOME/afriend/plugins/current`
(default `~/.local/share/afriend/plugins/current`), a complete marketplace
directory. Run it once so that directory exists, then install from there:

```bash
afriend skills update

# Claude Code
claude plugin marketplace add ~/.local/share/afriend/plugins/current
claude plugin install afriend@afriend

# Codex
codex plugin marketplace add ~/.local/share/afriend/plugins/current
codex plugin add afriend@afriend

# Antigravity CLI
agy plugin install ~/.local/share/afriend/plugins/current/afriend

# Kimi Code, inside its terminal UI (then /reload or /new)
/plugins install ~/.local/share/afriend/plugins/current/afriend
```

A checkout's `plugins/` directory also works as a marketplace. To confirm what
is active, run `afriend skills`.

## Chat receivers

Run `afriend chat setup` to see which files or registrations each host needs.
Use `--host NAME` to select one or repeat the flag to select several. Without
host flags, installation and repair skip missing CLIs. Uninstall also looks
for generated files left behind by removed hosts.

| Symptom | What to do |
|---|---|
| You upgraded afriend | Refresh any full plugins with `afriend skills update`, run `afriend chat setup --install`, then reload the hosts. Standalone chat skills appear in chat setup and can be absent from `afriend skills`. |
| You moved the CLI | Run `afriend chat setup --repair` from the permanent installation. This updates generated paths, the unread-mail hooks and a plain Codex registration. |
| You set a host's folder with a relative path | A variable such as `CODEX_HOME=rel` means a different folder in each directory you start the host from. Setup uses the one below the directory you run it in. An absolute path avoids the difference. |
| Setup says conflict | Inspect the listed file or `codex mcp get afriend-chat`. Move a custom file aside only if you intend to replace it. Custom MCP settings need manual review. |
| Setup says unavailable | A linked configuration directory such as `~/.pi` works, but setup never writes through a link below it. Replace a linked `skills` or `extensions` folder with a real one, or manage that file yourself. For Codex, check that `codex mcp list` works. |
| Chat says `unsupported_schema` | The store was written by a different afriend version. Update every installed copy, then delete the `afriend/chat` directory in your state home to start a new store. That removes its messages. |
| Chat says `join_required` | This host does not identify its conversation. Run `afriend chat join` and pass the returned ID with `--session`. An agent started inside another agent also needs this. |
| A tool is missing | Start a new session. Check `afriend doctor --chat`. The Pi and OpenCode extensions require POSIX pipes. Use manual pickup or `chat wait` when tools are unavailable. |
| Nothing scrolls in the watcher | A room shows broadcasts. For direct messages, open `afriend chat watch --session ID` with your participating ID. Ask the sender to broadcast only if everyone in the room should see the text. |
| An agent never mentions new mail | Claude Code, Codex, Antigravity and Kimi have hooks for it. Run `afriend chat setup` to see their status and `--install` to add them, then reload the host. Codex skips a new or changed hook until you trust it in `/hooks`. Kimi announces mail between steps from version 2.12. Each message is announced once. |
| An agent says `already_claimed` | Another session has that work, or finished it in the last day. Run `afriend chat claims` to see who. If that session is gone, ask the agent to take it over. |
| A notice never arrived | Check the intended room, listener window, sender filter and the host's tool permissions. Read the inbox before retrying. A previous notice may already have been delivered. |
| Delivery says `delivery_unconfirmed` | The host did not answer in time and may still show the notice. It is not sent again, because that could start a second paid turn. Read the inbox, then listen again for later mail. |
| You want to remove a receiver | Stop the listener, run `afriend chat setup --uninstall --host pi` for example, then reload the host. This preserves plugins, edited files and chat history. For Claude Code, Codex, Antigravity and Kimi it also removes the unread-mail hooks and leaves your other hooks alone. Codex needs its CLI to remove the MCP registration. If `codex` is not on `PATH`, setup says `left behind` and names the file: run `codex mcp remove afriend-chat` later, or delete that section yourself. |

The default listener sends at most one notice over two minutes. Each notice
may start a paid turn. An open session with no listener still receives mail
in its inbox. See [the delivery guide](README.md#automatic-notices).

## Keeping host skills on the CLI's version

The CLI and the skills a host loads are installed separately. Upgrade both:

```bash
uv tool upgrade afriend
afriend skills                    # read-only status per host
afriend skills update --dry-run   # each command and file change, none run
afriend skills update             # refresh hosts that already have afriend
afriend skills update --migrate   # also move hosts off a checkout
```

`afriend skills` lists Claude Code, Codex, Antigravity, Kimi Code, OpenCode, pi and omp:
whether afriend is installed, its version, the kind of source (`managed`,
`checkout`, `git`, `copy`, `path`) and where it is, and whether it matches the
CLI. `afriend skills update`:

- writes the CLI's payload to `versions/<version>-<digest>/` under the data
  root and points `current` at it. Old
  versions are kept; delete them by hand when no host uses them;
- for Claude Code, runs `claude plugin marketplace update afriend` and
  `claude plugin update afriend@afriend --scope user`. A project- or
  local-scope install is named, not updated: run the printed command inside
  that project;
- for Codex, runs `codex plugin add afriend@afriend`, after removing and
  re-adding the `afriend` marketplace when it names an older payload (Codex
  records the resolved directory, not `current`, and will not add a second
  source under one name);
- runs `agy plugin install` for Antigravity, which keeps a disabled plugin
  disabled; a plugin folder that is a link or a checkout is left alone, even with
  `--migrate`;
- for Kimi Code, which has no plugin command outside its TUI, replaces the
  copy under `~/.kimi-code/plugins/managed/afriend` and records the CLI's copy
  as its source in `plugins/installed.json`;
- for OpenCode, pi and omp, points afriend's skill folder links at `current`
  or replaces a copied folder with a fresh copy, and adds any afriend skill
  the folder lacks. A chat-only folder stays chat-only. A folder of the same
  name that is not afriend's is left alone. Each copy it writes is recorded in the data root's `copies.json`, so
  a later check can tell its version.

It never installs into a host without afriend. A host loading from a Git
checkout, a Git marketplace or another directory is reported as `skipped`
with the reason, until you pass `--migrate`, which switches it:

- a checkout marketplace named `afriend` (a checkout's `plugins/`) is
  repointed at `current` (Claude Code: `marketplace add` of `current`, which
  keeps its installs at every scope, then `plugin update`) or swapped for it
  (Codex: `marketplace remove`, `marketplace add`, `plugin add`);
- an install from a marketplace with another name (for example
  `afriend-local`) is replaced install-first: the managed marketplace is
  added, `afriend@afriend` installed, and only then the old install removed
  (Claude Code with `--keep-data`). The old marketplace is removed only when
  afriend was all it held.

A marketplace that serves any other plugin, installed or listed, is never
removed or repointed: Claude Code's `marketplace remove` uninstalls every
plugin from it and deletes their data. If the `afriend` marketplace itself is
shared that way, the host is skipped with the reason.

A failed step stops that host only, and the steps already done are undone
(a removed marketplace re-added, a new install removed), last first. The host
is then probed again and the result shows what it now has. If an update is
cut off part way and leaves a host without afriend, a record under the data
root's `pending/` says it had afriend, so the next `afriend skills update`
reinstalls it instead of reporting it as not installed. Only one update runs
at a time. Each host's outcome, failures included, is printed (or `--json`),
and the exit status is 1 when any host failed. Restart the host or start a
new session to load the new skills.

`afriend doctor` and bare `afriend` add one line when an installed host is
behind the CLI. Set `AFRIEND_SKILLS_CHECK=0` to skip that check and the host
CLI calls behind it.

## Claude Code: “Marketplace file not found”

If Claude reports that `.claude-plugin/marketplace.json` is missing, the
directory it was given is incomplete or gone. This commonly happens when a
scratchpad or copied directory omits hidden files. Remove the broken entry with
`claude plugin marketplace remove afriend`, then
[add the CLI's own copy](#add-the-skills-to-a-host).

## Windows notes

- **`codex`, `agy`, `opencode`, `pi`, `kimi`, and `omp` need `--allow-unsandboxed-friend`.**
  Neither `bwrap` nor `sandbox-exec` exists on Windows. Once provider and
  external-tool policy permit a provider, `afriend doctor` can report it as
  `ready` while explaining that OS confinement is unavailable and a run
  without the flag will refuse it. A Linux host without `bwrap` behaves the
  same way. `claude` confines its own writes and needs no sandbox exception.
  See [the risk you accept](../src/afriend/assets/entrypoints/review/references/troubleshooting.md#a-friend-is-refused-no-os-sandbox-is-available).
- **A Kimi Code host is not detected.** Pass `--host-provider kimi`, or its
  own CLI counts as an independent friend.
- **npm `.cmd` shims are resolved through PATH.** `afriend` uses its CWD-safe
  resolver before spawning. Recognized Claude and OpenCode npm shims that target
  native executables are unwrapped to that same executable: otherwise cmd.exe
  reparses arguments and corrupts Claude's quoted inline JSON schema. Custom
  launchers keep their own selection; Node-based shims remain unchanged.
- **Weaker filesystem-race protection.** `secureio.py`'s POSIX path uses
  `dir_fd` to hold an open parent directory across every step of a write,
  so a symlink swapped in mid-operation can't redirect it. Windows has no
  `dir_fd` at all; the equivalent there re-validates each path component by
  name and refuses an existing symlink or NTFS junction/mount point, which
  narrows this race rather than closing it.
- **Run-owned artifacts have no Windows-native privacy control.** On POSIX,
  every run directory and file is forced to `0700`/`0600`, unreadable by
  another local account. Windows has no equivalent mode bits, and afriend sets
  no owner-only ACL: an attempt with `icacls` caused permission errors on
  resume and was withdrawn. A run's prompts (the whole document under review),
  raw model output and claims are only as private as the parent directory's
  inherited permissions. That is usually just your own profile, but weaker
  than POSIX on a shared machine. This is still open.
- **`afriend runs prune` uses name-based reparse-point checks on Windows**
  (POSIX uses `dir_fd`-chained unlinks). It refuses NTFS junctions and
  symlinks and repairs read-only attributes during cleanup.
