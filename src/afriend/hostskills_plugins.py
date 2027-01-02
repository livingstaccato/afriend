"""Claude Code, Codex and Antigravity: hosts with their own plugin CLI.

All are refreshed only through that CLI; afriend never edits their state
files. What each CLI does was measured against throwaway config homes
(`CLAUDE_CONFIG_DIR`, `CODEX_HOME`) on Claude Code 2.1.354 and Codex 0.179.0:

- Claude Code keeps a directory marketplace's path as given, so a marketplace
  added at the data root's `current` follows it: `plugin marketplace update`
  then `plugin update` reinstall the new version. `plugin marketplace add`
  of a new source under a name already configured repoints that marketplace
  in place, and its installed plugins then update from the new source.
  `plugin marketplace remove` uninstalls that marketplace's plugins and
  deletes their data, at every scope, so afriend runs it only on a
  marketplace with nothing else installed from it and no other plugin listed.
  The same plugin from two marketplaces can be installed side by side.
- Codex resolves a local marketplace path through symlinks when it is added,
  so it records one `versions/...` directory; after a new payload the
  marketplace is removed and added again (Codex refuses to add a different
  source under a configured name). Removing a marketplace leaves its
  plugins' install records. `plugin add` on an installed plugin reinstalls
  it from the marketplace's current content. `plugin marketplace upgrade`
  only refreshes Git marketplaces, so it is not used.
- Antigravity (agy 1.6.7, in a throwaway `$HOME`) copies a plugin directory to
  `~/.gemini/config/plugins/<name>`. `plugin install` converts the Claude Code
  layout, replaces an earlier copy whole, keeps a disabled plugin disabled, and
  refuses a symlinked one. The copy keeps the source manifests and adds a
  `plugin.json` at its root; `plugin disable` is recorded in
  `~/.gemini/config/config.json`. Which version is there is read from that copy, so a
  routine check never starts agy.

A marketplace that serves any other plugin is never removed or repointed:
that would take the other plugins' source away. afriend's install from it
is replaced by one from the managed marketplace (installed first, the old
one uninstalled after), or, when the two share a name, the host is skipped
with the reason. Every removal or repoint carries its undo, run if a later
step fails.
"""

from collections.abc import Callable, Mapping
import functools
from pathlib import Path
import shlex
from typing import Any

from .cli_homes import agy_source_home, codex_source_home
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
    manifest_version,
    read_json_file,
    run_json,
    same_path,
)
from .pluginpayload import CODEX_MARKETPLACE, MARKETPLACE_NAME, PLUGIN_NAME, SKILL_NAMES

PLUGIN_ID = f"{PLUGIN_NAME}@{MARKETPLACE_NAME}"
# Scopes `claude plugin update` can reach from any directory. A project or
# local install belongs to one project and is updated from inside it.
_CLAUDE_GLOBAL_SCOPES = ("user",)


def _command(executable: str, display: str, *args: str, undo: tuple[Step, ...] = ()) -> Step:
    return Step(text=shlex.join([display, *args]), argv=(executable, *args), undo=undo)


def _listed(manifest: Path) -> list[str] | None:
    """Plugin names a marketplace file lists; None when it cannot be read."""
    data = read_json_file(manifest)
    plugins = data.get("plugins") if isinstance(data, dict) else None
    if not isinstance(plugins, list):
        return None
    return [str(entry.get("name")) for entry in plugins if isinstance(entry, dict)]


def _others(listed: list[str] | None, installed: list[str]) -> list[str]:
    """Every plugin other than afriend a marketplace lists or has installed."""
    names = [name for name in listed or [] if name != PLUGIN_NAME]
    return list(dict.fromkeys([*installed, *names]))


def _shared(market: str, source: str | None, others: list[str], why: str = "") -> str:
    where = f" at {source}" if source else ""
    return (
        f"the {market} marketplace{where} also serves {', '.join(others)}; switching or "
        f"removing it would take their source away{why}, so it is left alone. Install "
        f"afriend from the CLI's copy yourself once nothing else needs `{market}`"
    )


_CLAUDE_REMOVE = " (Claude Code's `marketplace remove` also uninstalls them and deletes their data)"


class ClaudeHost:
    name = "claude"
    label = "Claude Code"

    def homes(self, environ: Mapping[str, str]) -> list[Path]:
        raw = environ.get("CLAUDE_CONFIG_DIR")
        return [Path(raw).expanduser() if raw else Path.home() / ".claude"]

    def _source(self, marketplace: dict[str, Any], ctx: Context) -> tuple[str | None, str]:
        source = str(marketplace.get("source") or "")
        if source in ("directory", "file"):
            path = marketplace.get("path") or marketplace.get("installLocation")
            return (str(path) if path else None), classify(str(path or ""), ctx.payload)
        for key in ("repo", "url"):
            if marketplace.get(key):
                return str(marketplace[key]), "git"
        return None, "unknown"

    def _markets(self, raw: Any, plugins: list[dict[str, Any]], ctx: Context) -> dict[str, Any]:
        markets: dict[str, Any] = {}
        for market in raw if isinstance(raw, list) else []:
            if not isinstance(market, dict) or not market.get("name"):
                continue
            name = str(market["name"])
            source, kind = self._source(market, ctx)
            location = market.get("installLocation") or market.get("path")
            listed = _listed(Path(str(location)) / ".claude-plugin" / "marketplace.json")
            installed = [
                f"{entry['id']} ({entry.get('scope') or 'user'})"
                for entry in plugins
                if str(entry.get("id", "")).partition("@")[2] == name
                and str(entry.get("id", "")).partition("@")[0] != PLUGIN_NAME
            ]
            markets[name] = {
                "source": source,
                "kind": kind,
                "current": kind == "managed"
                and source is not None
                and same_path(source, ctx.payload.current),
                "others": _others(listed if location else None, installed),
            }
        return markets

    def probe(self, ctx: Context) -> HostStatus:
        executable = safe_which("claude")
        if executable is None:
            return HostStatus(self.name, self.label, note="claude is not on PATH")
        pending = self.name in ctx.extra.get("pending", {})
        try:
            listing = run_json([executable, "plugin", "list", "--json"])
            plugins = (
                [e for e in listing if isinstance(e, dict)] if isinstance(listing, list) else []
            )
            entries = [e for e in plugins if str(e.get("id", "")).partition("@")[0] == PLUGIN_NAME]
            raw = (
                run_json([executable, "plugin", "marketplace", "list", "--json"])
                if entries or pending
                else []
            )
        except ProbeError as exc:
            return HostStatus(self.name, self.label, problem=str(exc), executable=executable)
        markets = self._markets(raw, plugins, ctx)
        installs = []
        for entry in entries:
            market = str(entry["id"]).partition("@")[2]
            found = markets.get(market, {})
            installs.append(
                Install(
                    version=str(entry["version"]) if entry.get("version") else None,
                    kind=str(found.get("kind", "unknown")),
                    source=found.get("source"),
                    ident=market,
                    scope=str(entry.get("scope") or "user"),
                    current=bool(found.get("current")),
                )
            )
        facts = {"markets": markets}
        return HostStatus(
            self.name, self.label, tuple(installs), executable=executable, facts=facts
        )

    def _managed(
        self, status: HostStatus, ctx: Context, scopes: list[str]
    ) -> tuple[list[Step], str | None]:
        """Steps that leave the `afriend` marketplace reading `current`."""
        cmd = functools.partial(_command, status.executable or "claude", "claude")
        current = str(ctx.payload.current)
        market = status.facts.get("markets", {}).get(MARKETPLACE_NAME)
        if market is None:
            drop = (cmd("plugin", "marketplace", "remove", MARKETPLACE_NAME),)
            return [cmd("plugin", "marketplace", "add", current, undo=drop)], None
        if market["current"]:
            return [cmd("plugin", "marketplace", "update", MARKETPLACE_NAME)], None
        if market["others"]:
            others = market["others"]
            return [], _shared(MARKETPLACE_NAME, market["source"], others, _CLAUDE_REMOVE)
        # Repointed in place: its installs, at every scope, are kept.
        undo: tuple[Step, ...] = ()
        if market["source"]:
            undo = (
                cmd("plugin", "marketplace", "add", market["source"]),
                *(cmd("plugin", "update", PLUGIN_ID, "--scope", scope) for scope in scopes),
            )
        return [cmd("plugin", "marketplace", "add", current, undo=undo)], None

    def plan(self, status: HostStatus, ctx: Context, migrate: bool) -> HostPlan:
        cmd = functools.partial(_command, status.executable or "claude", "claude")
        notes: list[str] = []
        left: list[tuple[str, str | None]] = []
        user: dict[str, list[str]] = {}
        for install in status.installs:
            if install.kind != "managed" and not migrate:
                return HostPlan(skip=foreign_message(install))
            scope = install.scope or "user"
            if scope in _CLAUDE_GLOBAL_SCOPES:
                user.setdefault(install.ident, []).append(scope)
                continue
            left.append((install.ident, install.scope))
            notes.append(
                f"{scope}-scope install of {PLUGIN_NAME}@{install.ident}: run `claude plugin "
                f"update {PLUGIN_NAME}@{install.ident} --scope {scope}` inside that project"
            )
        if not user:
            return HostPlan(skip="; ".join(notes) or "nothing this command can update")
        direct = user.get(MARKETPLACE_NAME, [])
        steps, refused = self._managed(status, ctx, direct)
        if refused is not None:
            return HostPlan(skip=refused, notes=tuple(notes))
        steps += [cmd("plugin", "update", PLUGIN_ID, "--scope", scope) for scope in direct]
        added = set(direct)
        for market, scopes in user.items():
            if market == MARKETPLACE_NAME:
                continue
            old_id = f"{PLUGIN_NAME}@{market}"
            for scope in scopes:
                if scope not in added:
                    added.add(scope)
                    undo = (cmd("plugin", "uninstall", PLUGIN_ID, "--scope", scope, "--keep-data"),)
                    steps.append(cmd("plugin", "install", PLUGIN_ID, "--scope", scope, undo=undo))
                restore = (cmd("plugin", "install", old_id, "--scope", scope),)
                steps.append(
                    cmd(
                        "plugin", "uninstall", old_id, "--scope", scope, "--keep-data", undo=restore
                    )
                )
            steps += self._retire(status, market, cmd, notes)
        restart = "restart Claude Code to load it"
        return HostPlan(tuple(steps), notes=tuple(notes), restart=restart, left=tuple(left))

    def _retire(
        self, status: HostStatus, market: str, cmd: Callable[..., Step], notes: list[str]
    ) -> list[Step]:
        """Remove an old marketplace only when afriend was all it held."""
        found = status.facts.get("markets", {}).get(market, {})
        others = list(found.get("others", []))
        left = [
            f"{PLUGIN_NAME}@{market} ({i.scope})"
            for i in status.installs
            if i.ident == market and (i.scope or "user") not in _CLAUDE_GLOBAL_SCOPES
        ]
        if others or left or not found.get("source"):
            notes.append(
                f"marketplace {market} left configured: it still serves "
                f"{', '.join([*left, *others]) or 'an unknown set of plugins'}"
            )
            return []
        undo = (cmd("plugin", "marketplace", "add", found["source"]),)
        return [cmd("plugin", "marketplace", "remove", market, undo=undo)]

    def repair(self, status: HostStatus, ctx: Context, record: dict[str, Any]) -> HostPlan:
        """Reinstall afriend after an update that was cut off left none."""
        scopes = [
            str(i.get("scope") or "user")
            for i in record.get("installs", [])
            if str(i.get("scope") or "user") in _CLAUDE_GLOBAL_SCOPES
        ]
        steps, refused = self._managed(status, ctx, [])
        if refused is not None:
            return HostPlan(skip=refused)
        cmd = functools.partial(_command, status.executable or "claude", "claude")
        steps += [cmd("plugin", "install", PLUGIN_ID, "--scope", s) for s in dict.fromkeys(scopes)]
        return HostPlan(tuple(steps), restart="restart Claude Code to load it")


class CodexHost:
    name = "codex"
    label = "Codex"

    def homes(self, environ: Mapping[str, str]) -> list[Path]:
        return [codex_source_home(environ)]

    def _markets(self, executable: str, ctx: Context) -> dict[str, Any]:
        listing = run_json([executable, "plugin", "marketplace", "list", "--json"])
        raw = listing.get("marketplaces") if isinstance(listing, dict) else None
        markets: dict[str, Any] = {}
        for market in raw if isinstance(raw, list) else []:
            if not isinstance(market, dict) or not market.get("name"):
                continue
            root = str(market.get("root") or "")
            origin = market.get("marketplaceSource")
            origin = origin if isinstance(origin, dict) else {}
            source = str(origin.get("source") or root) or None
            listed = _listed(Path(root) / CODEX_MARKETPLACE) if root else None
            markets[str(market["name"])] = {
                "source": source,
                "kind": "git"
                if origin.get("sourceType") == "git"
                else classify(source, ctx.payload),
                "current": source is not None and same_path(source, ctx.payload.version_dir),
                "listed": listed,
                "others": _others(listed, []),
            }
        return markets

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
            markets = self._markets(executable, ctx)
            for market, found in markets.items():
                if market != MARKETPLACE_NAME and PLUGIN_NAME not in (found["listed"] or []):
                    continue
                listing = run_json(
                    [executable, "plugin", "list", "--marketplace", market, "--json"]
                )
                entries = listing.get("installed") if isinstance(listing, dict) else None
                for entry in entries if isinstance(entries, list) else []:
                    if not isinstance(entry, dict) or not entry.get("installed", True):
                        continue
                    if entry.get("name") == PLUGIN_NAME:
                        installs.append(self._install(entry, market, ctx))
                    elif entry.get("name"):
                        found["others"] = _others(found["others"], [str(entry["name"])])
        except ProbeError as exc:
            return HostStatus(self.name, self.label, problem=str(exc), executable=executable)
        facts = {"markets": markets}
        return HostStatus(
            self.name, self.label, tuple(installs), executable=executable, facts=facts
        )

    def _managed(self, status: HostStatus, ctx: Context) -> tuple[list[Step], str | None]:
        """Steps that leave the `afriend` marketplace naming this payload."""
        cmd = functools.partial(_command, status.executable or "codex", "codex")
        current = str(ctx.payload.current)
        market = status.facts.get("markets", {}).get(MARKETPLACE_NAME)
        drop = cmd("plugin", "marketplace", "remove", MARKETPLACE_NAME)
        add = cmd("plugin", "marketplace", "add", current, undo=(drop,))
        if market is None:
            return [add], None
        if market["current"]:
            return [], None
        if market["others"]:
            return [], _shared(MARKETPLACE_NAME, market["source"], market["others"])
        if not market["source"]:
            return [], f"cannot tell where the {MARKETPLACE_NAME} marketplace comes from"
        # Codex will not add a second source under the same name: remove the
        # old one first, and add it back if the new one cannot be added.
        restore = (cmd("plugin", "marketplace", "add", market["source"]),)
        remove = cmd("plugin", "marketplace", "remove", MARKETPLACE_NAME, undo=restore)
        return [remove, add], None

    def plan(self, status: HostStatus, ctx: Context, migrate: bool) -> HostPlan:
        cmd = functools.partial(_command, status.executable or "codex", "codex")
        for install in status.installs:
            if install.kind != "managed" and not migrate:
                return HostPlan(skip=foreign_message(install))
        steps, refused = self._managed(status, ctx)
        if refused is not None:
            return HostPlan(skip=refused)
        steps.append(cmd("plugin", "add", PLUGIN_ID))
        notes: list[str] = []
        markets = status.facts.get("markets", {})
        for market in dict.fromkeys(i.ident for i in status.installs):
            if market == MARKETPLACE_NAME:
                continue
            old_id = f"{PLUGIN_NAME}@{market}"
            restore = (cmd("plugin", "add", old_id),)
            steps.append(cmd("plugin", "remove", old_id, undo=restore))
            found = markets.get(market, {})
            if found.get("others") or not found.get("source"):
                served = ", ".join(found.get("others") or []) or "an unknown set of plugins"
                notes.append(f"marketplace {market} left configured: it also serves {served}")
                continue
            back = (cmd("plugin", "marketplace", "add", found["source"]),)
            steps.append(cmd("plugin", "marketplace", "remove", market, undo=back))
        restart = "start a new Codex session to load it"
        return HostPlan(tuple(steps), notes=tuple(notes), restart=restart)

    def repair(self, status: HostStatus, ctx: Context, record: dict[str, Any]) -> HostPlan:
        """Reinstall afriend after an update that was cut off left none."""
        steps, refused = self._managed(status, ctx)
        if refused is not None:
            return HostPlan(skip=refused)
        cmd = functools.partial(_command, status.executable or "codex", "codex")
        steps.append(cmd("plugin", "add", PLUGIN_ID))
        return HostPlan(tuple(steps), restart="start a new Codex session to load it")


class AgyHost:
    name = "agy"
    label = "Antigravity"
    _restart = "start a new Antigravity session to load it"

    def homes(self, environ: Mapping[str, str]) -> list[Path]:
        return [agy_source_home(environ) / "config"]

    def probe(self, ctx: Context) -> HostStatus:
        [config] = self.homes(ctx.environ)
        root = config / "plugins" / PLUGIN_NAME
        executable = safe_which("agy")
        if not root.is_dir():
            return HostStatus(self.name, self.label, note=f"no {root}", executable=executable)
        if _agy_plugin_name(root) != PLUGIN_NAME:
            return HostStatus(
                self.name,
                self.label,
                note=f"{root} is not afriend's",
                executable=executable,
                facts={"occupied": any(root.iterdir())},
            )
        # A link at a parent counts too: agy refuses only one at the plugin
        # itself. `~/.gemini` or the home being a link is fine.
        source = str(root.resolve())
        linked = Path(source) != config.resolve() / "plugins" / PLUGIN_NAME
        if linked:
            kind = classify(source, ctx.payload)
        elif (root / ".git").exists():
            # Only the folder's own `.git`: a copy below a dotfiles repository
            # is still a copy.
            kind = "checkout"
        else:
            kind, source = "copy", str(root)
        missing = [n for n in SKILL_NAMES if not (root / "skills" / n / "SKILL.md").is_file()]
        version = manifest_version(root) or _text(_agy_manifest(root).get("version"))
        install = Install(
            # A copy cut off part way is no version, whatever its manifest says.
            version=None if missing else version,
            kind=kind,
            source=source,
            ident=str(root),
        )
        return HostStatus(
            self.name,
            self.label,
            (install,),
            executable=executable,
            facts={"linked": linked, "no_chat": "chat" in missing or _agy_disabled(config)},
        )

    def _reinstall(self, status: HostStatus, ctx: Context) -> HostPlan:
        target = str(ctx.payload.plugin_dir)
        if status.executable is None:
            return HostPlan(skip=f"agy is not on PATH; run `agy plugin install {target}`")
        step = _command(status.executable, "agy", "plugin", "install", target)
        return HostPlan((step,), restart=self._restart)

    def plan(self, status: HostStatus, ctx: Context, migrate: bool) -> HostPlan:
        # Not even --migrate replaces these: agy refuses a link, and would
        # delete a checkout with whatever was never pushed from it.
        for install in status.installs:
            if install.kind == "copy":
                continue
            what = (
                f"links to {install.source}; remove the link"
                if status.facts.get("linked")
                else "is a checkout; move it away"
            )
            return HostPlan(
                skip=f"{install.ident} {what}, then run "
                f"`agy plugin install {ctx.payload.plugin_dir}` to use the CLI's copy"
            )
        return self._reinstall(status, ctx)

    def repair(self, status: HostStatus, ctx: Context, record: dict[str, Any]) -> HostPlan:
        """Reinstall afriend after an update that was cut off left none."""
        if status.facts.get("occupied"):
            return HostPlan(
                skip=f"{status.note}; move it away, then run "
                f"`agy plugin install {ctx.payload.plugin_dir}`"
            )
        return self._reinstall(status, ctx)


def _agy_manifest(root: Path) -> dict[str, Any]:
    """The `plugin.json` agy writes at the root of what it installs."""
    data = read_json_file(root / "plugin.json")
    return data if isinstance(data, dict) else {}


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _agy_plugin_name(root: Path) -> str | None:
    """Who the folder belongs to; None when its own manifest cannot say."""
    if (root / "plugin.json").exists():
        return _text(_agy_manifest(root).get("name"))
    source = read_json_file(root / ".claude-plugin" / "plugin.json")
    return _text(source.get("name")) if isinstance(source, dict) else None


def _agy_disabled(config: Path) -> bool:
    """Whether `agy plugin disable` turned afriend off, from agy's config.json."""
    data: Any = read_json_file(config / "config.json")
    for key in ("plugins", PLUGIN_NAME):
        data = data.get(key) if isinstance(data, dict) else None
    return isinstance(data, dict) and data.get("enabled") is False
