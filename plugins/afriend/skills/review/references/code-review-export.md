# Posting a finished review to a pull or merge request

`afriend export` turns a finished run into data a host can post on a pull or
merge request. afriend itself never talks to GitHub, GitLab or any other
hosting service and never runs `git` for this: the host posts, with its own
tools (`gh`, `glab`, an MCP server), only if they are available and
authenticated. Everything here works the same under every host (Claude Code,
Codex, OpenCode, oh-my-pi, Kimi Code, Antigravity).

Posting is an outward-facing write, so it is an **option the host offers**,
never a default. The rule is in the review skill's "Posting to a pull or merge
request" section; the short form:

- It applies only in a PR/MR context: the user referenced one, the host is
  reviewing one it fetched, or the reviewed branch has an open PR/MR that the
  host found with its own tools.
- Ask once, name the PR/MR and how many comments go where, and post only on an
  explicit yes for that PR/MR and that run. Silence, a no, or an unrelated
  reply posts nothing.
- Outside a PR/MR context, do not raise it.

## The command

```bash
afriend export <run-id-or-path>                    # JSON on stdout
afriend export <run-id-or-path> --output export.json   # same JSON, to a new file
afriend export <run-id-or-path> --out <run-root>   # run root, if not the default
```

- Read-only: it reads `run.json` and `claims.jsonl` (when present), runs no git and no
  subprocess, makes no network or model call, and never writes inside the run
  directory. `--output` creates one new file, refuses to overwrite an existing
  one, and refuses a place inside the run directory.
- Works for every mode: `report`, `crossexam`, `gate` and `loop`.
- The run must have finished (`lifecycle_state` `terminal` in `run.json`).
  A run with no `claims.jsonl` is a finished run in which no friend raised
  anything: it exports with an empty `findings` and a "No findings" summary
  (naming any friend that failed). An unknown, running or half-written run, or
  one without `run.json`, exits 2 and names what is missing.
  A halted run can be resumed first (`afriend run --resume <run-id>`).

## The document (`afriend.review-export/1`)

Top level:

| Field | Meaning |
|---|---|
| `schema` | `afriend.review-export/1` |
| `run`, `mode`, `afriend_version` | The run id, its mode (`report`, `crossexam`, `gate`, `loop`) and the afriend that wrote it. |
| `scope` | `repo` when any friend read a repository snapshot, else `doc`. |
| `snapshot` | `{commit, base_commit, base_dirty}` of the reviewed repository snapshot, or `null` for a document-scope run. |
| `snapshots` | Every distinct revision reviewed, in order (a `loop` run has one per iteration; a document-scope iteration of a repository run has a null-commit entry), each with `commit`, `base_commit`, `base_dirty` and `first_round` (the first round that reviewed it, or `null` on older runs). |
| `artifact` | The reviewed file as the repository names it, else its bare file name; never an absolute path; `null` when unknown. |
| `counts` | `total`, `by_state` and `by_severity`. They include `discarded` claims, which `findings` leaves out, so nothing disappears silently. |
| `friends` | One row per friend: `label` (`cli · lens`), `provider`, `model`, `reported_models` (every model name the friend's CLI printed in its own output across the rounds it was dispatched in; `[]` when every such round was recorded and named none; `null` when any of them was recorded before afriend kept the field, or the friend was never dispatched, since a partial list would read as complete; what the CLI said, not proof of the backend model), `lens`, `status` (`ok`, `skipped` or `failed`, the worst across rounds), `failed_rounds`, `independent`, `host_family`. |
| `summary_markdown` | The whole review as one comment: counts, a table of every finding, the findings not placed on a line, and a footer naming the run, the snapshot and each friend, including any that failed. |
| `findings` | One entry per final claim, ordered high to low severity, then by state, then by id. |

Each entry of `findings`:

| Field | Meaning |
|---|---|
| `id` | The claim id, for example `c-0001@1`. |
| `friends` | Who raised it, as `cli · lens` labels. A finding two friends raised separately lists both, which is the corroboration signal. |
| `friend_models` | `{label: [model, ...]}` for each label in `friends` whose CLI reported a model; the comment shows it as `cli · lens (model)`. |
| `amended_by` | Judges that rewrote it; they are not counted as having raised it. |
| `round` | The round that raised it. |
| `snapshot_index` | Index into `snapshots` of the revision that round reviewed (`0` when the run reviewed a single revision), or `null` when it cannot be told. |
| `lens`, `severity`, `advisory` | The lens, `high`, `medium` or `low`, and whether it is advisory feedback (the `scope` lens). |
| `state` | `settled-upheld`, `unproven`, `deadlocked`, `contested`, `incomplete`, `settled-refuted`, `unassessed` (judging mode with no recorded state), or `reported` (report mode, not judged). |
| `judges` | `{upheld, refuted, unproven}` for the final version, or `null` outside judging modes. |
| `resolution` | A `gate` resolution `{disposition, evidence, verified}`, else `null`. `evidence` is raw user text, not safe to post. |
| `title` | The claim text, raw friend text: not safe to post (see below). |
| `path`, `line`, `end_line` | The parsed location; `null` when it could not be parsed safely. |
| `location_raw` | The location exactly as the friend wrote it; raw friend text, not safe to post. |
| `placement` | `inline` or `summary`; see below. |
| `body_markdown` | The finished comment for this finding. |

Fields a run did not record are `null`, never absent, so an old run still
exports.

## Posting

1. Post `summary_markdown` first, as one review comment on the PR/MR. It
   already lists every finding, so the PR/MR carries the full result even if
   no inline comment lands.
2. Then post each finding with `placement: "inline"` as a comment on
   `path` at `line` (through `end_line` when it is set), using its
   `body_markdown`, when that line is in the PR/MR diff.
3. A finding that is `placement: "summary"` stays in the summary, where its
   body is in a collapsible block (if the summary outgrew its length limit those
   blocks were dropped first; the table row and the finding's `body_markdown`
   remain). Do not post it a second time.
4. An `inline` finding that you cannot place (its path is not in the PR/MR
   diff, its line is not in the diff, or the base-commit check below fails)
   has only a table row in the summary, not its body. Post its `body_markdown`
   as a general comment on the PR/MR, one comment collecting all of them, or
   tell the user it was left out. Never drop it silently.
5. Say what was posted and what was left out: how many inline comments, which
   findings went into a general comment and which stayed in the summary, and
   why.

`placement` is a hint, not an instruction. It is `inline` when `path` and
`line` parsed, the path is a safe relative path, and the state is
`settled-upheld`, `reported`, `unproven` or `deadlocked`. A `settled-refuted`,
`contested`, `incomplete` or `unassessed` finding is `summary`. Check the path
against the PR/MR's changed files yourself; the export has no file list.

### Check the base commit before placing a line comment

Line numbers refer to the **reviewed snapshot**, not to whatever the PR/MR
head is now.

- `snapshot.base_commit` is the commit the snapshot was taken on top of, and
  `base_dirty` is true when the working tree had uncommitted changes then. For
  a `loop` run, use the entry of `snapshots` that a finding's `snapshot_index`
  names.
- If `base_commit` is the PR/MR head and `base_dirty` is false, the lines
  match and inline placement is safe.
- If the base is not the PR/MR head, `base_dirty` is true, or either is
  `null` (an older run, or a document-scope run), check that the cited lines
  in the PR/MR head still say what the finding quotes before placing it. If
  they do not, or you cannot tell, do not place it on a line: follow step 4.
- A `loop` run can move from repository scope to document scope (the reviewed
  file left the repository between iterations). Such an iteration appears in
  `snapshots` as an entry with `commit`, `base_commit` and `base_dirty` all
  `null`, and a finding raised in it has that entry's `snapshot_index` (or
  `null`) and `placement: "summary"`. Its lines refer to a document, not to a
  repository revision: never place it on a line, whatever the PR/MR head is.

`base_dirty` records whether the working tree had uncommitted changes when the
snapshot was taken, judged by Git. In a repository that uses Git LFS or
line-ending filters it is effectively always `true`, because those filters make
the tree look modified. That errs toward not placing line comments, never
toward misplacing them; do not treat a `true` there as evidence of real local
edits.

### Post only the markdown fields

`title`, `location_raw` and `resolution.evidence` are raw model or user text:
they are not escaped and not safe to post. They are there so a host can reason
about a finding, not to be pasted into a comment. Post only `body_markdown` and
`summary_markdown`.

### Never rewrite the bodies

`summary_markdown` and every `body_markdown` are already safe and uniform:
text the friends wrote is escaped so it cannot mention a user, link an issue,
inject HTML or an image, or break out of the template, and each part is capped
to fit a comment on either platform. Post them as they are. Do not edit,
shorten, re-render or "improve" them, and do not splice text from
`report.md` or `claims.jsonl` into a comment; that text has not been made
safe. If a body looks wrong, say so to the user instead of fixing it in the
posted comment.
