# afriend

This repository ships a Python package (`afriend`) whose console
script is `afriend`, plus a skill/plugin payload that challenges specs, plans,
and reviews by dispatching them to other agent CLIs as independent adversarial
reviewers.

## Using the tool

Use `/afriend:review` (Claude Code) or `$afriend:review` (Codex) for an
explicit product review;
the five selectable skills are `review`, `status`, `configure`, `resolve`, and
`chat`. Conversational `afriend review` and `afriend status` route to
focused skills and are not executable aliases: use `afriend run <artifact>`
for a review, `afriend status <run-id-or-path>` for a run, and `afriend doctor`
for readiness. Use `afriend init --guided` for a no-write setup preview and
`afriend profiles` for safe named profiles. All four modes -- `report`,
`crossexam`, `gate`, `loop` -- ship; see
`src/afriend/assets/entrypoints/review/references/modes.md`.
`afriend export <run-id-or-path>` prints a finished run as
`afriend.review-export/1` JSON with ready-to-post Markdown; it only reads the
run and knows no hosting service. Posting it to a pull or merge request is an
option the host offers, never a default: see
`src/afriend/assets/entrypoints/review/references/code-review-export.md`.
`afriend resume <run-id>` routes to `afriend run --resume <run-id>`, not to
claim resolution; it requires neither disposition nor evidence.

Use `/afriend:chat` or `$afriend:chat` for explicit messaging between open
sessions. `afriend chat` supports manual pickup, bounded waits and opt-in
host notices with `listen`. Name a peer by selector (`@codex`,
`@role:NAME`, `@task:WORDS` or a `p_` ID). Mail for one who has not arrived
is parked. Claude Code, Codex, Antigravity and Kimi need no join or session ID;
elsewhere keep session IDs in their joining conversations. Peer offers need explicit
acceptance and local authority. `afriend chat review` is advisory and has no
effect on run ledgers, gate decisions, or independent reviewer counts.

## Layout

- `src/afriend/` — the runtime package (stdlib-only, no runtime
  dependencies). `cli.py` is a thin entry point; the work lives in
  `cliargs.py`, `prompt.py`, `dispatch.py`, and `commands/`.
  Platform-specific process/filesystem primitives live behind a shared
  interface: `procgroup.py` (POSIX process groups) and `wingroup.py`
  (Windows Job Objects, via raw `ctypes` calls into `kernel32.dll` rather
  than `pywin32` — no new dependency); `filelock.py` wraps `fcntl.flock`
  (POSIX) vs. `msvcrt.locking` (Windows) behind one API; `secureio.py`
  branches internally between a POSIX `dir_fd`-chained walk and a
  Windows name-based walk with a weaker race guarantee and no owner-only
  privacy control (see [Windows notes](docs/installation-troubleshooting.md#windows-notes)).
  `procio.py`'s pump threads are non-blocking + `selectors`-polled
  on POSIX and plain blocking reads on Windows (no `select()` on pipes
  there), relying on Job Object termination to unblock a stuck read/write
  the way group termination does on POSIX. `execresolve.py` resolves `git`,
  `taskkill`, and every adapter binary through a CWD-safe wrapper around
  `shutil.which` — plain `shutil.which`/bare-name `subprocess` calls search
  the current directory before `PATH` on Windows, which a hostile
  repository checkout could otherwise exploit. `afriend runs prune` keeps
  its own deletion machinery in `commands/runs.py` rather than going through
  `secureio.py`: `dir_fd`-chained unlinks on POSIX, and on Windows a
  name-based walk that never follows a symlink or NTFS junction.
- `src/afriend/chat/` — local, per-user SQLite store and service. Keep SQLite
  imports behind the chat command so ordinary reviews work without SQLite. The
  one exception, the unread line other commands print, loads it only when a
  store exists and ignores every failure. The
  store has one schema and no migrations: changing a table means raising
  `VERSION` in `schema.py`, and older stores are refused, never rewritten. A new
  table that older versions can ignore goes in `EXTRAS` and is created when
  missing. Hosts run `chat/hook.py` after every tool call, so `entry.py` starts it
  without loading the command line: keep its imports small and its output empty
  when there is nothing new.
- `src/afriend/assets/` — canonical package data: runtime
  `adapters/`, `harnesses/`, `lenses/`, five `entrypoints/` skills, and the
  host `manifests/` the plugin projection and `afriend skills update` share.
- `plugins/afriend/skills/` — the composite projection: focused
  skills map directly; shared references and runtime data live below
  `skills/review/`. Never edit it directly; edit `assets/` and re-sync.
- `aliases/` — two metadata-only PyPI distributions that install nothing
  but an exact `afriend` pin: `adversarial-friends`, the former name, and
  `afriends`, a typo reservation. `make version-sync` keeps their versions
  in step with `VERSION`, and the release workflow publishes them after
  `afriend`.
- `docs/` — prose docs and architecture diagrams.

## Working on it

```bash
make install      # uv sync
make test         # pytest
make test-fast    # pytest without the tests marked slow
make quality      # every portable CI gate, wheel checks, and tests
```

`make quality` runs every portable CI gate, including wheel construction and
isolated installation. Linux CI additionally installs bubblewrap and requires
the real OS-confinement tests to execute; macOS cannot reproduce that Linux-
specific assertion locally. The macOS jobs (arm64 and Intel pools) likewise require the Seatbelt tests
in `tests/test_sandbox_darwin.py` to pass, which no Linux machine can run. Use
`make act-ci` for the closest local Linux run.

Tests carry marks for running a subset with `pytest -m`: `slow` (2s or more),
`e2e` (a whole run through the CLI, applied from the file name), `process`,
`git`, `sandbox` and `external`. A platform-specific test takes
`@pytest.mark.posix_only(reason=...)`, `windows_only(reason=...)` or
`darwin_only(reason=...)` instead of a `skipif`. `make test` and CI still run everything; `pyproject.toml` lists the
marks and `tests/markers_support.py` applies the rule-based ones.

Two gates are especially easy to trip:

- **`plugin-sync`** fails if the canonical entrypoint/runtime projection and
  the plugin differ. After editing `assets/`, run `make plugin-sync-copy`.
  It governs `plugins/afriend/skills/` and the host manifests: edit those in
  `src/afriend/assets/manifests/` (the wheel ships them for
  `afriend skills update`), never under `plugins/`.
- **`version-sync`** fails if `VERSION` disagrees with plugin metadata or an
  exact dependency/version in either compatibility distribution. Bump the
  canonical package, the manifests in `assets/manifests/` (then
  `make plugin-sync-copy`), and both compatibility projects together.

Live evals are manual, because each makes real model calls on your own
logins: `make eval-claude` and `make eval-codex` check which skill a host
selects (`evals/skill-selection/README.md`), and `make eval-friends` checks
whether friends find the defects a past review found (`evals/friends/README.md`).
See [chat evals](evals/chat/README.md) for `make eval-chat` (three speakers)
and `make eval-chat-idle` (all seven interactive hosts). The offline tests
run in `make quality`. Live checks use your own logins and run only on request.

`mypy --strict` runs against `src/` only; `tests/` is deliberately exempt.
