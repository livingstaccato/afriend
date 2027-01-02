"""Fake `claude`, `codex` and `agy` plugin CLIs for the `afriend skills` tests.

`install(bin_dir, state_file)` writes both executables. They keep their
state in one JSON file and append every argv to its `log`, and they do what
the real CLIs were measured to do (see src/afriend/hostskills_plugins.py):
Claude keeps a marketplace path as given and removing a marketplace
uninstalls its plugins; Codex resolves a marketplace path through symlinks
and `plugin add` reinstalls from the marketplace's content. A command whose
text starts with an entry of the host's `fail` list exits 1; one matching
`fail_once` exits 1 the first time only. Claude repoints a marketplace added
again under its name; Codex refuses a second source under a configured name.
A host's `others` (marketplace -> plugin names) are other installed plugins.
"""

import json
from pathlib import Path
import shutil
import stat
import sys

SCRIPT = r"""
import fcntl, json, os, sys
from pathlib import Path

state_path = Path(os.environ["FAKE_HOST_STATE"])
# Hosts are probed in parallel; one fake at a time reads and writes the state.
lock = open(str(state_path) + ".lock", "a")
fcntl.flock(lock, fcntl.LOCK_EX)
state = json.loads(state_path.read_text())
host = Path(sys.argv[0]).name
args = sys.argv[1:]
mine = state.setdefault(host, {})
state.setdefault("log", []).append([host, *args])
text = " ".join(args)


def save():
    state_path.write_text(json.dumps(state, indent=1))


def version(plugin_dir, manifest):
    return json.loads((Path(plugin_dir) / manifest / "plugin.json").read_text())["version"]


for prefix in mine.get("fail", []):
    if text.startswith(prefix):
        save()
        print(f"boom: {text}", file=sys.stderr)
        sys.exit(1)
for prefix in list(mine.get("fail_once", [])):
    if text.startswith(prefix):
        mine["fail_once"].remove(prefix)
        save()
        print(f"boom: {text}", file=sys.stderr)
        sys.exit(1)

markets = mine.setdefault("marketplaces", {})
if host == "claude":
    plugins = mine.setdefault("plugins", [])
    if text == "plugin list --json":
        print(json.dumps(plugins))
    elif text == "plugin marketplace list --json":
        print(json.dumps([{"name": n, **m} for n, m in markets.items()]))
    elif args[:3] == ["plugin", "marketplace", "update"]:
        pass
    elif args[:3] == ["plugin", "marketplace", "remove"]:
        markets.pop(args[3], None)
        mine["plugins"] = [p for p in plugins if not p["id"].endswith("@" + args[3])]
    elif args[:3] == ["plugin", "marketplace", "add"]:
        path = args[3]
        name = json.loads((Path(path) / ".claude-plugin/marketplace.json").read_text())["name"]
        markets[name] = {"source": "directory", "path": path, "installLocation": path}
    elif args[:2] in (["plugin", "update"], ["plugin", "install"]):
        plugin_id, scope = args[2], args[args.index("--scope") + 1]
        market = markets[plugin_id.partition("@")[2]]
        found = version(Path(market["path"]) / "afriend", ".claude-plugin")
        mine["plugins"] = [p for p in plugins if p["id"] != plugin_id or p["scope"] != scope]
        mine["plugins"].append({"id": plugin_id, "version": found, "scope": scope})
    elif args[:2] == ["plugin", "uninstall"]:
        scope = args[args.index("--scope") + 1]
        mine["plugins"] = [p for p in plugins if not (p["id"] == args[2] and p["scope"] == scope)]
    else:
        print(f"fake claude: unknown command {text}", file=sys.stderr)
        sys.exit(2)
elif host == "codex":
    installed = mine.setdefault("installed", {})
    if text == "plugin marketplace list --json":
        print(json.dumps({"marketplaces": [
            {"name": n, "root": m["source"], "marketplaceSource": m} for n, m in markets.items()
        ]}))
    elif args[:2] == ["plugin", "list"]:
        name = args[args.index("--marketplace") + 1]
        rows = []
        if name in installed and name in markets:
            rows.append({"name": "afriend", "version": installed[name], "installed": True,
                         "marketplaceSource": markets[name]})
        for other in mine.get("others", {}).get(name, []) if name in markets else []:
            rows.append({"name": other, "version": "1.0.0", "installed": True})
        print(json.dumps({"installed": rows, "available": []}))
    elif args[:3] == ["plugin", "marketplace", "remove"]:
        markets.pop(args[3], None)
    elif args[:3] == ["plugin", "marketplace", "add"]:
        root = os.path.realpath(args[3])
        name = json.loads((Path(root) / ".agents/plugins/marketplace.json").read_text())["name"]
        if name in markets and markets[name]["source"] != root:
            save()
            print(f"Error: marketplace '{name}' is already added from a different source",
                  file=sys.stderr)
            sys.exit(1)
        markets[name] = {"sourceType": "local", "source": root}
    elif args[:2] == ["plugin", "add"]:
        name = args[2].partition("@")[2]
        installed[name] = version(Path(markets[name]["source"]) / "afriend", ".codex-plugin")
    elif args[:2] == ["plugin", "remove"]:
        installed.pop(args[2].partition("@")[2], None)
    else:
        print(f"fake codex: unknown command {text}", file=sys.stderr)
        sys.exit(2)
elif host == "agy":
    import shutil
    if args[:2] != ["plugin", "install"] or not Path(args[2]).is_dir():
        print(f"fake agy: unknown command {text}", file=sys.stderr)
        sys.exit(2)
    target = Path.home() / ".gemini/config/plugins" / Path(args[2]).name
    if target.is_symlink():
        print("Error: refusing to replace symlinked plugin folder", file=sys.stderr)
        sys.exit(1)
    shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(args[2], target)
    source = json.loads((target / ".claude-plugin/plugin.json").read_text())
    (target / "plugin.json").write_text(
        json.dumps({key: source[key] for key in ("description", "name", "version")}))
save()
"""


def install(bin_dir: Path, state_file: Path, state: dict) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps(state))
    for name in ("claude", "codex", "agy"):
        script = bin_dir / name
        script.write_text(f"#!{sys.executable}\n{SCRIPT}")
        script.chmod(script.stat().st_mode | stat.S_IXUSR)


def agy_convert(plugin: Path, target: Path) -> None:
    """What `agy plugin install` leaves (agy 1.6.7): a copy of the directory,
    source manifests included, and its own `plugin.json` at the root."""
    shutil.copytree(plugin, target)
    source = json.loads((plugin / ".claude-plugin/plugin.json").read_text())
    kept = {key: source[key] for key in ("description", "name", "version")}
    (target / "plugin.json").write_text(json.dumps(kept))


def read(state_file: Path) -> dict:
    return json.loads(state_file.read_text())


def checkout(root: Path, version: str) -> Path:
    """A git checkout's `plugins/` at `version`: what a developer points hosts at."""
    from afriend import pluginpayload

    (root / ".git").mkdir(parents=True, exist_ok=True)
    plugins = root / "plugins"
    for name, content in pluginpayload.payload_files().items():
        path = plugins / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if name.endswith(".json") and b'"version"' in content:
            data = json.loads(content)
            data["version"] = version
            for entry in data.get("plugins", []):
                if "version" in entry:
                    entry["version"] = version
            content = json.dumps(data).encode()
        path.write_bytes(content)
    return plugins
