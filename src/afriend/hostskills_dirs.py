"""Kimi Code and the skill-folder hosts (OpenCode, pi, omp).

None has a command that installs or updates a plugin without its TUI, so
afriend changes directories the host loads from, never anything else:

- Kimi Code copies an installed plugin into `<KIMI_CODE_HOME>/plugins/
  managed/<id>/` and lists it in `plugins/installed.json`. The copy is
  replaced whole (a new directory renamed into place), and the entry's
  `originalSource` and `updatedAt` are rewritten so a later `/plugins`
  update in Kimi reads the CLI's copy too. Other fields are kept as found.
- OpenCode, pi and omp load each skill from `<dir>/<name>/SKILL.md`. An
  afriend skill there is either a symlink or a copy. A symlink is pointed
  at the data root's `current` (so later payloads need no change here); a
  copy is replaced by a fresh copy. A folder holding a skill of the same
  name that is not afriend's is reported and left alone.
"""

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
import functools
import json
from pathlib import Path
import shutil
import tempfile
from typing import Any

from .cli_homes import omp_source_home
from .hostskills import (
    Context,
    HostPlan,
    HostStatus,
    Install,
    Step,
    classify,
    foreign_message,
    manifest_version,
    read_json_file,
    resolved,
    same_path,
)
from .kimihome import source_home as kimi_home
from .pluginpayload import (
    PLUGIN_NAME,
    SKILL_NAMES,
    aside,
    digest,
    payload_files,
    replace_entry,
)


def _payload_subtree(ctx: Context, prefix: str) -> dict[str, bytes]:
    files = ctx.extra.get("payload_files")
    if files is None:
        files = ctx.extra["payload_files"] = payload_files()
    return {
        name[len(prefix) :]: content for name, content in files.items() if name.startswith(prefix)
    }


def _tree(root: Path) -> dict[str, bytes]:
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def _sweep(dest: Path) -> None:
    """Drop what an interrupted earlier update left beside `dest`.

    Every caller holds the update lock (`skillsync.update`), so a sibling
    with afriend's staging prefix belongs to a run that is no longer going.
    Left in place, a hidden copy of a skill could be loaded beside the real one.
    """
    for leftover in dest.parent.glob(f".{dest.name}.afriend-*"):
        _remove(leftover)


def replace_tree(target: Path, files: Mapping[str, bytes]) -> None:
    """Write `files` beside `target`, then swap it in and drop the old copy;
    on failure the old copy is put back."""
    target.parent.mkdir(parents=True, exist_ok=True)
    _sweep(target)
    staging = Path(tempfile.mkdtemp(prefix=f".{target.name}.afriend-new-", dir=target.parent))
    try:
        for name, content in files.items():
            path = staging / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        replace_entry(staging, target)
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)


def _remove(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)


def relink(entry: Path, target: Path, fallback: Mapping[str, bytes]) -> bool:
    """Point `entry` at `target` with a symlink swapped in (`replace_entry`,
    which also covers Windows); copy where symlinks are unavailable. True
    when it copied."""
    entry.parent.mkdir(parents=True, exist_ok=True)
    _sweep(entry)
    staging = aside(entry, "link")
    try:
        staging.symlink_to(target, target_is_directory=True)
    except OSError:
        replace_tree(entry, fallback)
        return True
    try:
        replace_entry(staging, entry)
    except OSError:
        if staging.is_symlink():
            staging.unlink()
        raise
    return False


# A copied skill folder names no version, so each copy afriend writes is
# recorded here (path -> version and digest of what was written). A later
# survey that finds the same bytes knows which version they are; a copy that
# matches neither its record nor this CLI's payload is reported as unknown,
# which `skillsync.behind` counts as behind.


def _copies_file(ctx: Context) -> Path:
    return ctx.payload.root / "copies.json"


def _copies(ctx: Context) -> dict[str, Any]:
    data = read_json_file(_copies_file(ctx))
    return data if isinstance(data, dict) else {}


def _record_copy(ctx: Context, entry: Path, files: Mapping[str, bytes]) -> None:
    data = _copies(ctx)
    data[str(entry)] = {"version": ctx.payload.version, "digest": digest(files)}
    path = _copies_file(ctx)
    path.parent.mkdir(parents=True, exist_ok=True)
    staged = aside(path, "new")
    staged.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    staged.replace(path)


# ── Kimi Code ────────────────────────────────────────────────────────────────


class KimiHost:
    name = "kimi"
    label = "Kimi Code"

    def homes(self, environ: Mapping[str, str]) -> list[Path]:
        return [kimi_home(dict(environ))]

    def _registry(self, ctx: Context) -> Path:
        return kimi_home(dict(ctx.environ)) / "plugins" / "installed.json"

    def probe(self, ctx: Context) -> HostStatus:
        registry = self._registry(ctx)
        if not registry.exists():
            return HostStatus(self.name, self.label, note=f"no {registry}")
        data = read_json_file(registry)
        if not isinstance(data, dict) or not isinstance(data.get("plugins"), list):
            return HostStatus(self.name, self.label, problem=f"cannot read {registry}")
        installs = []
        for entry in data["plugins"]:
            if not isinstance(entry, dict) or entry.get("id") != PLUGIN_NAME:
                continue
            root = str(entry.get("root") or "")
            source = str(entry.get("originalSource") or root) or None
            kind = classify(source, ctx.payload)
            installs.append(
                Install(
                    version=manifest_version(Path(root)) if root else None,
                    kind=kind,
                    source=source,
                    ident=root,
                    current=kind == "managed"
                    and source is not None
                    and same_path(source, ctx.payload.plugin_dir),
                )
            )
        return HostStatus(self.name, self.label, tuple(installs))

    def _record(self, ctx: Context, root: str) -> Callable[[], None]:
        registry = self._registry(ctx)
        plugin_dir = str(ctx.payload.plugin_dir)

        def apply() -> None:
            data: Any = json.loads(registry.read_text(encoding="utf-8"))
            stamp = datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
            for entry in data["plugins"]:
                if (
                    isinstance(entry, dict)
                    and entry.get("id") == PLUGIN_NAME
                    and entry.get("root") == root
                ):
                    entry["originalSource"] = plugin_dir
                    entry["updatedAt"] = stamp
            staged = aside(registry, "new")
            staged.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
            staged.replace(registry)

        return apply

    def plan(self, status: HostStatus, ctx: Context, migrate: bool) -> HostPlan:
        managed_root = kimi_home(dict(ctx.environ)) / "plugins"
        steps: list[Step] = []
        files = _payload_subtree(ctx, f"{PLUGIN_NAME}/")
        for install in status.installs:
            root = Path(install.ident)
            if not install.ident or managed_root not in root.parents:
                return HostPlan(
                    skip=f"Kimi Code loads afriend from {install.ident or 'an unknown place'} "
                    f"directly; reinstall it with `/plugins install {ctx.payload.plugin_dir}`"
                )
            if install.kind != "managed" and not migrate:
                return HostPlan(skip=foreign_message(install))
            steps.append(
                Step(
                    f"replace {root} with a copy of {ctx.payload.plugin_dir}",
                    apply=functools.partial(replace_tree, root, files),
                )
            )
            steps.append(
                Step(
                    f"record {ctx.payload.plugin_dir} as the source in {self._registry(ctx)}",
                    apply=self._record(ctx, install.ident),
                )
            )
        return HostPlan(tuple(steps), restart="run /reload or start a new Kimi Code session")


# ── Skill-folder hosts ───────────────────────────────────────────────────────


def _frontmatter(skill_md: Path) -> dict[str, str]:
    try:
        text = skill_md.read_text(encoding="utf-8", errors="replace")
        # A standalone receiver skill is refreshed by chat setup. A full
        # plugin update must not replace its directory or claim user files.
        if skill_md.parent.name == "chat" and text.rstrip().rpartition("\n")[2].startswith(
            "<!-- afriend chat setup "
        ):
            return {}
        text = text[:8192]
    except OSError:
        return {}
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    fields: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            break
        key, sep, value = line.partition(":")
        if sep and not key.startswith((" ", "\t")):
            fields[key.strip()] = value.strip().strip("'\"")
    return fields


def is_afriend_skill(entry: Path, name: str) -> bool:
    fields = _frontmatter(entry / "SKILL.md")
    return fields.get("name") == name and "afriend" in fields.get("description", "").lower()


def _agent_dir(raw: str | None, default: Path) -> Path:
    if not raw:
        return default
    if raw == "~" or raw.startswith("~/"):
        return Path(raw).expanduser()
    return Path(raw).absolute()


def pi_skill_dirs(environ: Mapping[str, str]) -> list[Path]:
    agent = _agent_dir(environ.get("PI_CODING_AGENT_DIR"), Path.home() / ".pi" / "agent")
    return [agent / "skills"]


def omp_skill_dirs(environ: Mapping[str, str]) -> list[Path]:
    return [omp_source_home(environ) / "skills"]


def opencode_skill_dirs(environ: Mapping[str, str]) -> list[Path]:
    xdg = environ.get("XDG_CONFIG_HOME")
    base = (Path(xdg).expanduser() if xdg else Path.home() / ".config") / "opencode"
    return [base / "skills", base / "skill"]


class SkillDirHost:
    """A host that loads each skill from `<dir>/<name>/SKILL.md`."""

    def __init__(
        self,
        name: str,
        label: str,
        dirs: Callable[[Mapping[str, str]], list[Path]],
        restart: str,
    ) -> None:
        self.name = name
        self.label = label
        self._dirs = dirs
        self._restart = restart

    def homes(self, environ: Mapping[str, str]) -> list[Path]:
        return self._dirs(environ)

    def _install(self, entry: Path, name: str, ctx: Context) -> Install:
        if entry.is_symlink():
            raw = entry.readlink()
            target = raw if raw.is_absolute() else entry.parent / raw
            kind = classify(str(target), ctx.payload)
            return Install(
                version=manifest_version(target.resolve().parent.parent),
                kind=kind,
                source=str(target),
                ident=str(entry),
                current=kind == "managed" and same_path(target, ctx.payload.skill_dir(name)),
            )
        expected = _payload_subtree(ctx, f"{PLUGIN_NAME}/skills/{name}/")
        found = _tree(entry)
        version = ctx.payload.version if found == expected else None
        record = _copies(ctx).get(str(entry))
        if version is None and isinstance(record, dict) and record.get("digest") == digest(found):
            version = str(record.get("version") or "") or None
        return Install(
            version=version,
            kind="copy",
            source=str(entry),
            ident=str(entry),
        )

    def probe(self, ctx: Context) -> HostStatus:
        installs: list[Install] = []
        for directory in self._dirs(ctx.environ):
            for name in SKILL_NAMES:
                entry = directory / name
                if (entry.is_symlink() or entry.is_dir()) and is_afriend_skill(entry, name):
                    installs.append(self._install(entry, name, ctx))
        return HostStatus(self.name, self.label, tuple(installs))

    def _step(self, entry: Path, ctx: Context, copy: bool) -> Step:
        name = entry.name
        files = _payload_subtree(ctx, f"{PLUGIN_NAME}/skills/{name}/")
        target = ctx.payload.skill_dir(name)

        def copy_in() -> None:
            replace_tree(entry, files)
            _record_copy(ctx, entry, files)

        def link_in() -> None:
            if relink(entry, target, files):
                _record_copy(ctx, entry, files)

        if copy:
            return Step(f"replace {entry} with a copy of {target}", apply=copy_in)
        return Step(f"link {entry} -> {target}", apply=link_in)

    def plan(self, status: HostStatus, ctx: Context, migrate: bool) -> HostPlan:
        foreign = [i for i in status.installs if i.kind not in ("managed", "copy")]
        if foreign and not migrate:
            return HostPlan(skip=foreign_message(foreign[0]))
        steps = [
            self._step(Path(i.ident), ctx, copy=i.kind == "copy")
            for i in status.installs
            if not i.current
        ]
        notes: list[str] = []
        copies = any(i.kind == "copy" for i in status.installs)
        for directory in dict.fromkeys(Path(i.ident).parent for i in status.installs):
            # A user may deliberately link just the chat skill into a host.
            if all(
                Path(i.ident).name == "chat"
                for i in status.installs
                if Path(i.ident).parent == directory
            ):
                continue
            for name in SKILL_NAMES:
                entry = directory / name
                if any(Path(i.ident) == entry for i in status.installs):
                    continue
                if entry.is_symlink() or entry.exists():
                    notes.append(f"{entry} is not afriend's {name} skill; left alone")
                    continue
                steps.append(self._step(entry, ctx, copy=copies))
        return HostPlan(tuple(steps), notes=tuple(notes), restart=self._restart)

    def repair(self, status: HostStatus, ctx: Context, record: dict[str, Any]) -> HostPlan:
        """Put back the skill folders an update that was cut off removed;
        a path something else now occupies is left alone."""
        steps = []
        homes = {resolved(directory) for directory in self._dirs(ctx.environ)}
        for install in record.get("installs", []):
            entry = Path(str(install.get("ident") or ""))
            if not install.get("ident") or entry.is_symlink() or entry.exists():
                continue
            if resolved(entry.parent) not in homes:
                continue  # a link on the way there now leads somewhere else
            steps.append(self._step(entry, ctx, copy=install.get("kind") == "copy"))
        return HostPlan(tuple(steps), restart=self._restart)


HOSTS_DIRS = (
    KimiHost(),
    SkillDirHost(
        "opencode", "OpenCode", opencode_skill_dirs, "start a new OpenCode session to load it"
    ),
    SkillDirHost("pi", "pi", pi_skill_dirs, "start a new pi session to load it"),
    SkillDirHost("omp", "omp", omp_skill_dirs, "start a new omp session to load it"),
)
