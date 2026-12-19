---
name: status
description: 'Use only through direct qualified selection (/afriend:status in Claude Code, $afriend:status in Codex) or an explicit afriend request to report on provider readiness or on a named existing run. This is read-only: it never starts, resumes, or changes a run, so "afriend resume <run-id>" is not a status request and belongs to afriend:review.'
---

# afriend status

Check provider readiness with the stable command:

```bash
afriend doctor
```

Explain effective provider states such as `ready`, `reachable-unconfigured`,
`unavailable`, `disabled`, and `policy-blocked`. Disabled providers are not
probed. `afriend doctor` is readiness only, not run inspection; doctor is
readiness only. When the user supplies a named run ID or path, inspect it with:

```bash
afriend status <run-id-or-path>
afriend status <run-id-or-path> --watch
afriend status <run-id-or-path> --json
```

The default run root is
`${XDG_STATE_HOME:-~/.local/state}/afriend/runs/<run-id>`; use
`--out` for a run written elsewhere. Status reports lifecycle state, mode,
scope, profile, per-friend completion/failure, current round, claims,
downgrades, and a next action. `--watch` renders only new lifecycle events
until the terminal event and tolerates a partially written final event.
A run whose writer died before its terminal event (nothing holds its
`.lock`) is reported `interrupted` with next action `resume`, and `--watch`
on it exits 1 instead of waiting forever. It
falls back to `run.json` and `claims.jsonl` for what can still be
summarized when a run has no events; it never invents a run identity or
reads a report as lifecycle evidence.

This skill is read-only: it never dispatches friends and never changes
configuration. The host, whichever harness it is, remains an advisory
orchestrator. A past run's
authority record is descriptive only: external tools are denied for a new
`afriend run --resume` invocation unless the same normalized grant is supplied
again on that command line.
