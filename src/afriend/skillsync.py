"""`afriend skills` and `afriend skills update`, as data.

`survey` probes every host in parallel (each probe is one or two short host
CLI calls or a directory read). `update` refreshes only hosts that already
have afriend: it writes the CLI's payload to the data root, runs each host's
plan step by step, stops a host at its first failed step and runs the done
steps' undos, and probes it again, failed or not, so the reported version is
what the host now says, not what the steps were meant to do. The whole of it
runs under one lock in the data root, and a host whose update is cut off
part way is repaired by the next one (see `_pending_file`). With `dry_run`
nothing is written or run.

`behind` backs the one line `afriend doctor` and bare `afriend` show when a
host's skills are older than the CLI, or are a copy whose version cannot be
told. `AFRIEND_SKILLS_CHECK=0` turns that line, and the host CLI calls
behind it, off.
"""

from collections.abc import Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
import contextlib
from dataclasses import asdict, replace
import hashlib
import json
from pathlib import Path
from typing import Any

from . import __version__, pluginpayload
from .filelock import lock_exclusive, unlock
from .hostskills import (
    UPDATE_TIMEOUT_S,
    Context,
    Host,
    HostPlan,
    HostStatus,
    Install,
    Step,
    is_behind,
    matches,
    resolved,
    run_cli,
    tail,
)
from .hostskills_dirs import HOSTS_DIRS
from .hostskills_plugins import AgyHost, ClaudeHost, CodexHost

HOSTS: tuple[Host, ...] = (ClaudeHost(), CodexHost(), AgyHost(), *HOSTS_DIRS)
_OFF = ("0", "false", "no", "off")


def _context(environ: Mapping[str, str]) -> Context:
    return Context(environ, pluginpayload.describe(environ))


def _probe(host: Host, ctx: Context) -> HostStatus:
    try:
        return host.probe(ctx)
    except Exception as exc:  # a host's odd state must not hide the others
        return HostStatus(host.name, host.label, problem=f"{type(exc).__name__}: {exc}")


def probe_all(hosts: Sequence[Host], ctx: Context) -> list[HostStatus]:
    with ThreadPoolExecutor(max_workers=max(1, len(hosts))) as pool:
        return list(pool.map(lambda host: _probe(host, ctx), hosts))


def _install_row(install: Install, cli: str) -> dict[str, Any]:
    row = asdict(install)
    row["matches"] = matches(install.version, cli)
    return row


def status_rows(statuses: Sequence[HostStatus], cli: str = __version__) -> list[dict[str, Any]]:
    """One entry per host, with each place it loads afriend from."""
    return [
        {
            "host": status.host,
            "label": status.label,
            "installed": None if status.problem else status.installed,
            "problem": status.problem,
            "note": status.note,
            "installs": [_install_row(install, cli) for install in status.installs],
        }
        for status in statuses
    ]


def survey(
    environ: Mapping[str, str], hosts: Sequence[Host] = HOSTS
) -> tuple[pluginpayload.Payload, list[HostStatus]]:
    ctx = _context(environ)
    return ctx.payload, probe_all(hosts, ctx)


def check_enabled(environ: Mapping[str, str]) -> bool:
    return environ.get("AFRIEND_SKILLS_CHECK", "").strip().lower() not in _OFF


def behind(statuses: Sequence[HostStatus], cli: str = __version__) -> list[dict[str, Any]]:
    """Installs older than the CLI, and copied skill folders whose version
    cannot be told (neither afriend's record of the copy nor this CLI's
    payload matches them), which are as likely stale as not."""
    return [
        {"host": status.host, "version": install.version, "kind": install.kind}
        for status in statuses
        for install in status.installs
        if is_behind(install.version, cli) or (install.kind == "copy" and install.version is None)
    ]


def behind_line(found: Sequence[dict[str, Any]], cli: str = __version__) -> str | None:
    """The doctor/home line, or None when no installed host is behind."""
    if not found:
        return None
    hosts = ", ".join(
        dict.fromkeys(
            f"{item['host']} {item['version'] or 'copy of unknown version'}" for item in found
        )
    )
    line = f"skills: {hosts} behind afriend {cli}; run `afriend skills update`"
    foreign = {
        item["host"]
        for item in found
        if item["kind"] != "copy" and (item["kind"] != "managed" or item["host"] == "agy")
    }
    if foreign - {"agy"}:
        line += " (add --migrate for hosts loading from a checkout)"
    if "agy" in foreign:  # the update skips it, with or without --migrate
        line += " (move Antigravity's link or checkout away first)"
    return line


def check_behind(environ: Mapping[str, str]) -> list[dict[str, Any]] | None:
    """`behind` for doctor and the home screen; None when switched off or the
    check itself failed, so neither ever fails because of it."""
    if not check_enabled(environ):
        return None
    try:
        _payload, statuses = survey(environ)
    except Exception:
        return None
    return behind(statuses)


# ── update ───────────────────────────────────────────────────────────────────


def _payload_state(payload: pluginpayload.Payload, dry_run: bool) -> str:
    # Written even when no host has afriend yet: it is the CLI's own copy,
    # and the directory a first, manual host install points at.
    if dry_run:
        return "in place" if pluginpayload.is_materialized(payload) else "would write"
    return "written" if pluginpayload.materialize(payload) else "in place"


def _execute(step: Step) -> tuple[bool, str | None]:
    if step.argv is not None:
        ran = run_cli(step.argv, timeout=UPDATE_TIMEOUT_S)
        detail = tail(ran.err or ran.out) or None
        if ran.code != 0:
            return False, f"exited {ran.code}: {detail or 'no output'}"
        return True, detail
    try:
        assert step.apply is not None
        step.apply()
    except Exception as exc:  # report it as this host's failure
        return False, f"{type(exc).__name__}: {exc}"
    return True, None


def _row(step: Step, status: str, detail: str | None) -> dict[str, Any]:
    kind = "command" if step.argv is not None else "file"
    return {"text": step.text, "kind": kind, "status": status, "detail": detail}


def _run_plan(plan: HostPlan, dry_run: bool) -> tuple[list[dict[str, Any]], str | None]:
    """Run the steps in order; the first failure stops the rest, and the
    done steps' undos then run, last first, to put the host back."""
    results: list[dict[str, Any]] = []
    failure = None
    done: list[Step] = []
    for step in plan.steps:
        if dry_run or failure is not None:
            results.append(_row(step, "planned" if dry_run else "not run", None))
            continue
        ok, detail = _execute(step)
        results.append(_row(step, "done" if ok else "failed", detail))
        if ok:
            done.append(step)
        else:
            failure = f"`{step.text}` failed: {detail}"
    if failure is not None:
        for step in reversed(done):
            for undo in step.undo:
                ok, detail = _execute(undo)
                results.append(_row(undo, "undone" if ok else "undo failed", detail))
    return results, failure


def _versions(status: HostStatus) -> list[str]:
    return [install.version or "unknown" for install in status.installs]


# A host whose update is under way has a record here until a probe after it
# finds afriend installed again. An update cut off part way (a crash, a
# kill, an undo that failed) can leave a host without afriend, which would
# otherwise read as a host afriend was never installed in and be left
# alone; the record says it had afriend, so the next update reinstalls it.


# Homes can share a data root, so the record is kept per home: another
# home's update must neither repair this one nor clear its record.


def _pending_file(ctx: Context, host: Host) -> Path:
    homes = "\0".join(str(resolved(path)) for path in host.homes(ctx.environ))
    key = hashlib.sha256(homes.encode("utf-8", "surrogateescape")).hexdigest()[:12]
    return ctx.payload.root / "pending" / f"{host.name}-{key}.json"


def _load_pending(ctx: Context, hosts: Sequence[Host]) -> dict[str, Any]:
    found = {}
    for host in hosts:
        try:
            record = json.loads(_pending_file(ctx, host).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(record, dict):
            found[host.name] = record
    return found


def _mark_pending(ctx: Context, host: Host, status: HostStatus) -> None:
    if host.name in ctx.extra.get("pending", {}):
        return  # the first record names what the host had before any of it
    path = _pending_file(ctx, host)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {
        "host": host.name,
        "cli_version": ctx.payload.version,
        "installs": [asdict(install) for install in status.installs],
    }
    staged = pluginpayload.aside(path, "new")
    staged.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    staged.replace(path)


def _clear_pending(ctx: Context, host: Host) -> None:
    with contextlib.suppress(FileNotFoundError):
        _pending_file(ctx, host).unlink()


def _plan(
    host: Host, status: HostStatus, ctx: Context, migrate: bool
) -> tuple[HostPlan | None, str | None]:
    """The host's plan, or a repair of an interrupted update; None (with
    the reason) when afriend is not installed there and never was."""
    if status.installed:
        return host.plan(status, ctx, migrate), None
    record = ctx.extra.get("pending", {}).get(host.name)
    repair = getattr(host, "repair", None)
    if record is None or repair is None:
        return None, status.note or "afriend not found"
    plan: HostPlan = repair(status, ctx, record)
    note = "an earlier `afriend skills update` stopped part way here"
    if plan.skip is None:
        note += "; reinstalling afriend"
    return replace(plan, notes=(note, *plan.notes)), None


def _outcome(
    host: Host, status: HostStatus, ctx: Context, dry_run: bool, migrate: bool
) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "host": host.name,
        "label": host.label,
        "installed": None if status.problem else status.installed,
        "before": _versions(status),
        "after": None,
        "steps": [],
        "notes": [],
        "restart": None,
    }
    if status.problem:
        return entry | {"outcome": "failed", "message": f"could not check: {status.problem}"}
    plan, absent = _plan(host, status, ctx, migrate)
    if plan is None:
        return entry | {"outcome": "not installed", "message": absent}
    entry["notes"] = list(plan.notes)
    if plan.skip is not None:
        if status.installed and not dry_run:
            _clear_pending(ctx, host)
        return entry | {"outcome": "skipped", "message": plan.skip}
    if plan.steps and not dry_run:
        _mark_pending(ctx, host, status)
    steps, failure = _run_plan(plan, dry_run)
    entry["steps"] = steps
    cli = ctx.payload.version
    already = status.installed and all(
        i.current and matches(i.version, cli) for i in status.installs
    )
    if dry_run:
        outcome = "up to date" if already and not steps else "would update"
        return entry | {"outcome": outcome, "message": None}
    # Probed after a failed step too: a step can change the host before it
    # fails, and the result must say what the host now has.
    after = _probe(host, ctx)
    entry["after"] = None if after.problem else _versions(after)
    if after.installed and not after.problem:
        _clear_pending(ctx, host)
    if failure is not None:
        return entry | {"outcome": "failed", "message": failure}
    if after.problem or not after.installed:
        problem = after.problem or "afriend is no longer listed"
        return entry | {"outcome": "failed", "message": f"after the update: {problem}"}
    stale = [
        i.version or "unknown"
        for i in after.installs
        if (i.ident, i.scope) not in plan.left and not matches(i.version, cli)
    ]
    if stale:
        return entry | {
            "outcome": "failed",
            "message": f"the steps ran but {host.label} still reports {', '.join(stale)}",
        }
    if already and not steps:
        return entry | {"outcome": "up to date", "message": None}
    return entry | {"outcome": "updated", "message": None, "restart": plan.restart}


@contextlib.contextmanager
def _update_lock(payload: pluginpayload.Payload, dry_run: bool) -> Iterator[None]:
    """One update at a time per data root, from the first probe to the last.

    Two updates at once would interleave host CLI commands and file swaps
    for the same hosts. A dry run changes nothing and takes no lock.
    """
    if dry_run:
        yield
        return
    payload.root.mkdir(parents=True, exist_ok=True)
    with (payload.root / ".update.lock").open("a+b") as handle:
        lock_exclusive(handle.fileno())
        try:
            yield
        finally:
            unlock(handle.fileno())


def update(
    environ: Mapping[str, str],
    *,
    dry_run: bool,
    migrate: bool,
    hosts: Sequence[Host] = HOSTS,
) -> dict[str, Any]:
    ctx = _context(environ)
    payload = ctx.payload
    with _update_lock(payload, dry_run):
        ctx.extra["pending"] = _load_pending(ctx, hosts)
        statuses = probe_all(hosts, ctx)
        state = _payload_state(payload, dry_run)
        results = [
            # Looked at again just before a change: the hosts before it can take
            # minutes, and what is there may no longer be afriend's to replace.
            _outcome(host, status if dry_run else _probe(host, ctx), ctx, dry_run, migrate)
            for host, status in zip(hosts, statuses, strict=True)
        ]
    return {
        "cli_version": payload.version,
        "dry_run": dry_run,
        "migrate": migrate,
        "payload": {
            "root": str(payload.root),
            "current": str(payload.current),
            "version_dir": str(payload.version_dir),
            "state": state,
        },
        "hosts": results,
        "ok": not any(result["outcome"] == "failed" for result in results),
    }
