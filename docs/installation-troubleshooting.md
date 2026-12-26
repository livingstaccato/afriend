# Installation and plugin troubleshooting

Choose what you need in each terminal.

- `uv tool install afriend` installs the `afriend` command-line tool.
- A host plugin or skill folder installs the `review`, `status`,
  `configure`, `resolve`, and `chat` skills.
- `afriend chat setup --install` adds chat receivers for supported CLIs on
  PATH. You can use chat without installing the full plugin.

The Python wheel carries the whole skill payload, host manifests included.
`afriend skills update` writes it to `$XDG_DATA_HOME/afriend/plugins/current`
(default `~/.local/share/afriend/plugins/current`), a complete marketplace
directory for Claude Code and Codex, so a host no longer needs a Git checkout.
A checkout's `plugins/` directory still works as a marketplace too.

## Chat receivers

Run `afriend chat setup` to see which files or registrations each host needs.
Use `--host NAME` to select one or repeat the flag to select several. Without
host flags, installation and repair skip missing CLIs. Uninstall also looks
for generated files left behind by removed hosts.

| Symptom | What to do |
|---|---|
| You upgraded afriend | Refresh any full plugins with `afriend skills update`, run `afriend chat setup --install`, then reload the hosts. Standalone chat skills appear in chat setup and can be absent from `afriend skills`. |
| You moved the CLI | Run `afriend chat setup --repair` from the permanent installation. This updates generated paths and a plain Codex registration. |
| You set a host's folder with a relative path | A variable such as `CODEX_HOME=rel` means a different folder in each directory you start the host from. Setup uses the one below the directory you run it in. An absolute path avoids the difference. |
| Setup says conflict | Inspect the listed file or `codex mcp get afriend-chat`. Move a custom file aside only if you intend to replace it. Custom MCP settings need manual review. |
| Setup says unavailable | A linked configuration directory such as `~/.pi` works, but setup never writes through a link below it. Replace a linked `skills` or `extensions` folder with a real one, or manage that file yourself. For Codex, check that `codex mcp list` works. |
| A tool is missing | Start a new session. Check `afriend doctor --chat`. The Pi and OpenCode extensions require POSIX pipes. Use manual pickup or `chat wait` when tools are unavailable. |
| Nothing scrolls in the watcher | A room shows broadcasts. For direct messages, open `afriend chat watch --session ID` with your participating ID. Ask the sender to broadcast only if everyone in the room should see the text. |
| A notice never arrived | Check the intended room, listener window, sender filter and the host's tool permissions. Read the inbox before retrying. A previous notice may already have been delivered. |
| Delivery says `delivery_unconfirmed` | The host did not answer in time and may still show the notice. It is not sent again, because that could start a second paid turn. Read the inbox, then listen again for later mail. |
| You want to remove a receiver | Stop the listener, run `afriend chat setup --uninstall --host pi` for example, then reload the host. This preserves plugins, edited files and chat history. Codex needs its CLI to remove the MCP registration. If `codex` is not on `PATH`, setup says `left behind` and names the file: run `codex mcp remove afriend-chat` later, or delete that section yourself. |

The default listener sends at most one notice over two minutes. Each notice
may start a paid turn. An open session with no listener still receives mail
in its inbox. See [the delivery guide](README.md#automatic-notices).

## Keeping host skills on the CLI's version

Upgrading the CLI does not touch the skills a host loads. Afterwards:

```bash
afriend skills                    # read-only status per host
afriend skills update --dry-run   # each command and file change, none run
afriend skills update             # refresh hosts that already have afriend
afriend skills update --migrate   # also move hosts off a checkout
```

`afriend skills` lists Claude Code, Codex, Kimi Code, OpenCode, pi and omp:
whether afriend is installed, its version, the kind of source (`managed`,
`checkout`, `git`, `copy`, `path`) and where it is, and whether it matches the
CLI. `afriend skills update`:

- writes the CLI's payload to `versions/<version>-<digest>/` under the data
  root (temporary name, then a rename) and points `current` at it. Old
  versions are kept; delete them by hand when no host uses them;
- for Claude Code, runs `claude plugin marketplace update afriend` and
  `claude plugin update afriend@afriend --scope user`. A project- or
  local-scope install is named, not updated: run the printed command inside
  that project;
- for Codex, runs `codex plugin add afriend@afriend`, after removing and
  re-adding the `afriend` marketplace when it names an older payload (Codex
  records the resolved directory, not `current`, and will not add a second
  source under one name);
- for Kimi Code, which has no plugin command outside its TUI, replaces the
  copy under `~/.kimi-code/plugins/managed/afriend` and records the CLI's copy
  as its source in `plugins/installed.json`;
- for OpenCode, pi and omp, points afriend's skill folder links at `current`
  or replaces a copied folder with a fresh copy, and adds any afriend skill
  the folder lacks. A chat-only folder stays chat-only. A folder of the same name that is not afriend's is left
  alone. Each copy it writes is recorded in the data root's `copies.json`, so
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

If Claude reports that `plugins/.claude-plugin/marketplace.json` is missing,
the configured directory is incomplete. This commonly happens when a
scratchpad or copied directory omits hidden files.

Remove the broken marketplace entry, then add the `plugins/` directory from a
full checkout:

```bash
claude plugin marketplace remove afriend

cd /where/you/keep/repos
git clone https://github.com/livingstaccato/afriend.git
claude plugin marketplace add "$PWD/afriend/plugins"
claude plugin install afriend@afriend
```

If the checkout already exists, refresh it and add its exact `plugins/`
directory instead:

```bash
git -C /path/to/afriend pull --ff-only
claude plugin marketplace add /path/to/afriend/plugins
```

Before adding it, this file must exist:

```bash
test -f /path/to/afriend/plugins/.claude-plugin/marketplace.json
```

Use a stable checkout rather than a scratchpad or temporary directory. After
updating that checkout later, run:

```bash
claude plugin marketplace update afriend
```

## Confirm the active installation

```bash
afriend --version
claude plugin marketplace list
claude plugin list
```

The marketplace listing should show a durable directory ending in
`/afriend/plugins`. The command-line version and the plugin version may be
updated independently.

## A provider is `policy-blocked`

`afriend doctor` shows `state=policy-blocked` and `external_tools=uncontrolled`
for a provider whose own MCP servers, plugins or built-in tools afriend cannot
switch off. The reviewed artifact is untrusted text that could steer such a
friend into those tools, with your credentials, and the OS sandbox limits file
reads rather than what a tool does over the network. Today that is `agy`
only. Measured on agy 1.6.1: the MCP servers in `~/.gemini` never reach a
confined friend (its private home is seeded without them), and the reviewed
repository's `.agents/` / `.agent/` directories are masked by the OS sandbox,
so a repository's servers no longer start either -- but agy's own built-in
tools (messaging, scheduling, web and browser automation, image generation)
stay on, and no flag or `--settings` key turns them off.

OpenCode and Kimi Code are no longer in that list. afriend launches each on a
private configuration seeded from yours: OpenCode on its own
`OPENCODE_CONFIG_DIR` (provider, model and auth only) with repository and
Claude Code configuration disabled, Kimi Code on its private `KIMI_CODE_HOME`
with `[[hooks]]` stripped and `KIMI_CODE_TRUST_WORKSPACE=0`, so a repository's
`.mcp.json` servers are skipped. OpenCode's system-wide config directory
(`/etc/opencode`, macOS `/Library/Application Support/opencode`) is always
loaded by OpenCode itself, so a confined friend gets it masked by the OS
sandbox (on macOS it cannot even list that directory; a file afriend stages
under a mask, such as agy's reviewer agent, stays readable, and the macOS CI
job checks both under the real Seatbelt profile); on a machine with no OS sandbox, a non-empty one makes OpenCode
uncontrolled again, and `afriend doctor` says so. Kimi Code's reviewer profile
also keeps a repository's `AGENTS.md` and skills out of the model's
instructions (measured on 2.5.0 with a recording stub endpoint); the friend
can still read those files as part of what it reviews.

To run an uncontrolled provider, grant it yourself:

```bash
afriend run spec.md --allow-external-tools=agy     # this run only
afriend providers allow-external-tools agy         # every run, until you
afriend providers deny-external-tools agy          #   withdraw it
afriend profiles create trusted --base balanced --allow-external-tools agy
```

A grant only ever comes from your own configuration or command line, never
from the reviewed repository, and the host agent never grants it on your
behalf. `afriend doctor` and `afriend providers list` show the effective grant
and its source.

`afriend doctor` exits with the code a plain `afriend run` would: its `run:`
line names the friends that run would dispatch, or the refusal (exit `2` for a
roster naming an ungranted uncontrolled provider, `3` when no usable friend
remains). `afriend doctor --profile NAME --mode MODE` answers for
`afriend run --profile NAME --mode MODE` instead: that profile's grants and
lenses, and that mode's qualification rules (a host-only machine is fine for
`report` and refused for `crossexam`).

## Windows notes

CI's five **Windows startup** jobs install the real Claude, Codex, Kimi Code,
OpenCode, and Pi npm CLIs and execute them through afriend's resolver and process runner.
Each checks version startup, advertised canonical option names, help startup,
and a deliberately invalid enum value in the full canonical invocation, with
a required nonzero exit and diagnostic. Checking option names separately is
necessary because help and invalid enum values can short-circuit a CLI parser.
Missing binaries, crashes, timeouts, and empty diagnostics fail the job. These
are startup/argument checks with isolated credential-free profiles, not model
calls or authenticated review tests. AGY, oh-my-pi (`omp`), and Ollama are
outside this matrix.

The default selector is `latest` on every run. Set repository Actions variables
`AF_STARTUP_CLAUDE_VERSION`, `AF_STARTUP_CODEX_VERSION`,
`AF_STARTUP_KIMI_VERSION`, `AF_STARTUP_OPENCODE_VERSION`, or
`AF_STARTUP_PI_VERSION` only when an explicit
version/range override is wanted. Remove an override to follow latest again.
Artifacts named `windows-startup-<provider>` record the requested selector,
installed npm versions, Node version, resolved executable, argv, stdout, stderr,
exit status, timing and cleanup results. Installs and failed probes also upload
their diagnostics; the startup jobs have no skip or continue-on-error path.

- **`codex`, `agy`, `opencode`, `pi`, `kimi`, and `omp` need `--allow-unsandboxed-friend`.**
  Neither `bwrap` nor `sandbox-exec` exists on Windows. Once provider and
  external-tool policy permit a provider, `afriend doctor` can report it as
  `ready` while explaining that OS confinement is unavailable and a run
  without the flag will refuse it. This is the same fallback a Linux host
  without `bwrap` installed uses. External-tool denial is a separate check:
  `agy`, for example, remains `policy-blocked` without an
  `--allow-external-tools=agy` or standing grant. `claude` confines its own writes and
  needs no sandbox exception.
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
  narrows this race rather than closing it. Documented, not silent.
- **Run-owned artifacts have no Windows-native privacy control.** On POSIX,
  every run directory and file `secureio.py` creates is forced to `0700`/
  `0600`, unreadable by another local account. Windows has no equivalent
  mode bits, and — unlike the items above — this repository does not yet
  set an owner-only ACL there either: an attempt to do so via `icacls`
  during this port surfaced real permission errors on resume (the ACL
  interfered with a second process's own access to files it had itself
  created) that were not resolved in the time available, so it was backed
  out rather than shipped half-verified. A run's prompts (the whole
  document under review), raw model output, and claims are only as private
  as the parent directory's own inherited permissions — ordinarily just
  the operator's own profile, but explicitly weaker than the POSIX
  guarantee on a shared or multi-user Windows host. Track this as an open
  item rather than a settled trade-off; a correct fix needs more Windows
  ACL/token testing than this port could give it.
- **`afriend runs prune` uses name-based reparse-point checks on Windows**
  (POSIX uses `dir_fd`-chained unlinks). It refuses NTFS junctions and
  symlinks and repairs read-only attributes during cleanup.
