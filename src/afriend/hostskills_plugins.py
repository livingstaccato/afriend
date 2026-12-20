"""Claude Code and Codex: hosts with their own plugin CLI.

Both are refreshed only through that CLI; afriend never edits their state
files. What each CLI does was measured against throwaway config homes
(`CLAUDE_CONFIG_DIR`, `CODEX_HOME`) on Claude Code 2.1.353 and Codex 0.179.0:

- Claude Code keeps a directory marketplace's path as given, so a marketplace
  added at the data root's `current` follows it: `plugin marketplace update`
  then `plugin update` reinstall the new version. `plugin marketplace remove`
  also uninstalls that marketplace's plugins and deletes their data, so a
  switch uninstalls with `--keep-data` first.
- Codex resolves a local marketplace path through symlinks when it is added,
  so it records one `versions/...` directory; after a new payload the
  marketplace is removed and added again. `plugin add` on an installed plugin
  reinstalls it from the marketplace's current content. `plugin marketplace
  upgrade` only refreshes Git marketplaces, so it is not used.
"""

from pathlib import Path
import shlex
from typing import Any

from .execresolve import safe_which
from .hostskills import (
    Context,
    HostPlan,
    HostStatus,
    Install,
    ProbeError,
    Step,
    classify,
    foreign_message,
    read_json_file,
    run_json,
    same_path,
)
from .pluginpayload import CODEX_MARKETPLACE, MARKETPLACE_NAME, PLUGIN_NAME

PLUGIN_ID = f"{PLUGIN_NAME}@{MARKETPLACE_NAME}"
# Scopes `claude plugin update` can reach from any directory. A project or
# local install belongs to one project and is updated from inside it.
_CLAUDE_GLOBAL_SCOPES = ("user",)


def _command(executable: str, display: str, *args: str) -> Step:
    return Step(text=shlex.join([display, *args]), argv=(executable, *args))


class ClaudeHost:
    name = "claude"
    label = "Claude Code"

    def _source(self, marketplace: dict[str, Any], ctx: Context) -> tuple[str | None, str]:
        source = str(marketplace.get("source") or "")
        if source in ("directory", "file"):
            path = marketplace.get("path") or marketplace.get("installLocation")
            return (str(path) if path else None), classify(str(path or ""), ctx.payload)
        for key in ("repo", "url"):
            if marketplace.get(key):
                return str(marketplace[key]), "git"
        return None, "unknown"

    def probe(self, ctx: Context) -> HostStatus:
        executable = safe_which("claude")
        if executable is None:
            return HostStatus(self.name, self.label, note="claude is not on PATH")
        try:
            plugins = run_json([executable, "plugin", "list", "--json"])
            entries = [
                entry
                for entry in (plugins if isinstance(plugins, list) else [])
                if isinstance(entry, dict)
                and str(entry.get("id", "")).partition("@")[0] == PLUGIN_NAME
            ]
            markets = (
                run_json([executable, "plugin", "marketplace", "list", "--json"]) if entries else []
            )
        except ProbeError as exc:
            return HostStatus(self.name, self.label, problem=str(exc), executable=executable)
        by_name = {
            str(m.get("name")): m
            for m in (markets if isinstance(markets, list) else [])
            if isinstance(m, dict)
        }
        installs = []
        for entry in entries:
            market = str(entry["id"]).partition("@")[2]
            source, kind = self._source(by_name.get(market, {}), ctx)
            installs.append(
                Install(
                    version=str(entry["version"]) if entry.get("version") else None,
                    kind=kind,
                    source=source,
                    ident=market,
                    scope=str(entry.get("scope") or "user"),
                    current=kind == "managed"
                    and source is not None
                    and same_path(source, ctx.payload.current),
                )
            )
        return HostStatus(self.name, self.label, tuple(installs), executable=executable)

    def plan(self, status: HostStatus, ctx: Context, migrate: bool) -> HostPlan:
        executable = status.executable or "claude"
        steps: list[Step] = []
        notes: list[str] = []
        for market in dict.fromkeys(install.ident for install in status.installs):
            group = [install for install in status.installs if install.ident == market]
            first = group[0]
            if first.kind != "managed" and not migrate:
                return HostPlan(skip=foreign_message(first))
            scopes = [i.scope or "user" for i in group]
            notes += [
                f"{scope}-scope install of {PLUGIN_NAME}@{market}: run `claude plugin update "
                f"{PLUGIN_NAME}@{market} --scope {scope}` inside that project"
                for scope in scopes
                if scope not in _CLAUDE_GLOBAL_SCOPES
            ]
            scopes = [scope for scope in scopes if scope in _CLAUDE_GLOBAL_SCOPES]
            if not scopes:
                continue
            if first.current:
                steps.append(
                    _command(executable, "claude", "plugin", "marketplace", "update", market)
                )
                steps += [
                    _command(
                        executable,
                        "claude",
                        "plugin",
                        "update",
                        f"{PLUGIN_NAME}@{market}",
                        "--scope",
                        scope,
                    )
                    for scope in scopes
                ]
                continue
            steps += [
                _command(
                    executable,
                    "claude",
                    "plugin",
                    "uninstall",
                    f"{PLUGIN_NAME}@{market}",
                    "--scope",
                    scope,
                    "--keep-data",
                )
                for scope in scopes
            ]
            steps.append(_command(executable, "claude", "plugin", "marketplace", "remove", market))
            steps.append(
                _command(
                    executable, "claude", "plugin", "marketplace", "add", str(ctx.payload.current)
                )
            )
            steps += [
                _command(executable, "claude", "plugin", "install", PLUGIN_ID, "--scope", scope)
                for scope in scopes
            ]
        if not steps:
            return HostPlan(skip="; ".join(notes) or "nothing this command can update", notes=())
        return HostPlan(tuple(steps), notes=tuple(notes), restart="restart Claude Code to load it")


def _lists_afriend(root: str) -> bool:
    data = read_json_file(Path(root) / CODEX_MARKETPLACE)
    plugins = data.get("plugins") if isinstance(data, dict) else None
    return isinstance(plugins, list) and any(
        isinstance(entry, dict) and entry.get("name") == PLUGIN_NAME for entry in plugins
    )


class CodexHost:
    name = "codex"
    label = "Codex"

    def _candidates(self, executable: str) -> list[str]:
        listing = run_json([executable, "plugin", "marketplace", "list", "--json"])
        markets = listing.get("marketplaces") if isinstance(listing, dict) else None
        names = []
        for market in markets if isinstance(markets, list) else []:
            if not isinstance(market, dict) or not market.get("name"):
                continue
            if market["name"] == MARKETPLACE_NAME or _lists_afriend(str(market.get("root") or "")):
                names.append(str(market["name"]))
        return names

    def _install(self, entry: dict[str, Any], market: str, ctx: Context) -> Install:
        origin = entry.get("marketplaceSource")
        origin = origin if isinstance(origin, dict) else {}
        source = str(origin["source"]) if origin.get("source") else None
        kind = "git" if origin.get("sourceType") == "git" else classify(source, ctx.payload)
        # Codex records the resolved path, never `current` itself, so a managed
        # marketplace is up to date when it names the version `current` names.
        current = (
            kind == "managed" and source is not None and same_path(source, ctx.payload.version_dir)
        )
        version = entry.get("version")
        return Install(
            version=str(version) if version else None,
            kind=kind,
            source=source,
            ident=market,
            current=current,
        )

    def probe(self, ctx: Context) -> HostStatus:
        executable = safe_which("codex")
        if executable is None:
            return HostStatus(self.name, self.label, note="codex is not on PATH")
        installs: list[Install] = []
        try:
            for market in self._candidates(executable):
                listing = run_json(
                    [executable, "plugin", "list", "--marketplace", market, "--json"]
                )
                entries = listing.get("installed") if isinstance(listing, dict) else None
                for entry in entries if isinstance(entries, list) else []:
                    if (
                        isinstance(entry, dict)
                        and entry.get("name") == PLUGIN_NAME
                        and entry.get("installed", True)
                    ):
                        installs.append(self._install(entry, market, ctx))
        except ProbeError as exc:
            return HostStatus(self.name, self.label, problem=str(exc), executable=executable)
        return HostStatus(self.name, self.label, tuple(installs), executable=executable)

    def plan(self, status: HostStatus, ctx: Context, migrate: bool) -> HostPlan:
        executable = status.executable or "codex"
        steps: list[Step] = []
        for install in status.installs:
            if install.kind != "managed" and not migrate:
                return HostPlan(skip=foreign_message(install))
        for install in status.installs:
            market = install.ident
            if install.current:
                steps.append(
                    _command(executable, "codex", "plugin", "add", f"{PLUGIN_NAME}@{market}")
                )
                continue
            if install.kind != "managed":
                steps.append(
                    _command(executable, "codex", "plugin", "remove", f"{PLUGIN_NAME}@{market}")
                )
            steps.append(_command(executable, "codex", "plugin", "marketplace", "remove", market))
            steps.append(
                _command(
                    executable, "codex", "plugin", "marketplace", "add", str(ctx.payload.current)
                )
            )
            steps.append(_command(executable, "codex", "plugin", "add", PLUGIN_ID))
        return HostPlan(tuple(dict.fromkeys(steps)), restart="start a new Codex session to load it")
