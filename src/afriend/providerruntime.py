"""Per-CLI runtime hooks for environment preparation, confinement, and private homes.

Split out of dispatch.py so provider-specific quirks (private credential
seeding/cleanup, redirected state directories, managed Node discovery, and
config-dir preservation across XDG redirection) live in isolated runtime
implementations keyed by CLI name rather than inline branches in `_dispatch`.
"""

from __future__ import annotations

from collections.abc import Mapping
import contextlib
from dataclasses import dataclass, field
import os
from pathlib import Path
from types import MappingProxyType
from urllib.parse import urlsplit
from urllib.request import url2pathname

from . import cli_homes, kimihome, managedruntime, opencodehome, sessionusage
from .adapters import Adapter


def _as_environ(host_env: Mapping[str, str]) -> dict[str, str] | os._Environ[str]:
    """Pass `os.environ` or `dict` straight through; copy other mappings once."""
    if isinstance(host_env, (dict, os._Environ)):
        return host_env
    return dict(host_env)


@dataclass(frozen=True)
class ConfinedSetup:
    """Sandbox read adjustments, env overrides, and seeded home for one confined run."""

    adapter_reads: tuple[str, ...]
    extra_reads: tuple[str, ...] = ()
    env_overrides: Mapping[str, str] = field(default_factory=dict)
    seeded_home: Path | None = None
    # Where the seeded home is copied from, when the launch environment (not
    # the host's) decides it: pi's PI_CODING_AGENT_DIR may come from --pass-env.
    seed_source: Path | None = None
    # Variables removed from the child environment after the overrides, for
    # a CLI where a variable's mere presence adds configuration.
    env_remove: tuple[str, ...] = ()
    # Whether this launch must keep the operator's and the repository's
    # external tools out (adapter `external_tools = "isolated-config"` with a
    # denied authority decision). Read again when the home is seeded.
    isolate_external_tools: bool = False
    # Directories the OS sandbox covers with an empty view (sandbox
    # `mask_paths`): configuration the CLI always loads and nothing else
    # turns off. Ignored unconfined, where authority refuses the launch
    # instead (authority.isolation_gap).
    mask_paths: tuple[str, ...] = ()
    # Files inside a masked directory shown again read-only (sandbox
    # `mask_keep`): what afriend itself staged there.
    mask_keep: tuple[str, ...] = ()


# The workspace directories agy 1.6.1 looks up for its agent configuration
# (strace of a print run). `.agents/` and `.agent/` were measured starting a
# repository's `mcp_config.json` servers; all four are masked for a confined
# friend, afriend's own staged reviewer agent kept.
AGY_WORKSPACE_CONFIG_DIRS = (".agents", ".agent", "_agents", "_agent")


def _workspace_masks(cwd: Path, names: tuple[str, ...]) -> tuple[str, ...]:
    """The real directories under `cwd` to mask, a link followed only while it
    stays inside `cwd` (outside it, the sandbox grants nothing to read)."""
    root = cwd.resolve()
    masks: list[str] = []
    for name in names:
        candidate = cwd / name
        if not candidate.is_dir():
            continue
        resolved = candidate.resolve()
        if candidate.is_symlink() and root not in resolved.parents:
            continue
        if str(resolved) not in masks:
            masks.append(str(resolved))
    return tuple(masks)


def _private_home(private_root: Path) -> Path:
    """An empty `$HOME` of the friend's own, inside its private root.

    The operator's home is not a friend's to read, and a CLI that looks there
    anyway fails on the denial rather than going without: codex scans
    `~/.agents/skills` each turn (one link in it pointing outside the granted
    directory cost the whole review), and kimi 2.11.0 watches the same
    directory as it starts and never reaches its model. In an empty home
    there is nothing to scan, on any machine, and no operator skill steers
    a review that is meant to be independent. Removed with the private root.
    """
    return private_root / "home"


def _make_private_home(setup: ConfinedSetup) -> None:
    home = setup.env_overrides.get("HOME")
    if home:
        Path(home).mkdir(mode=0o700, parents=True, exist_ok=True)


class ProviderRuntime:
    """Lifecycle hooks for per-CLI environment, confinement, and private-home quirks.

    The base implementation is a no-op used for CLIs without special runtime
    requirements.
    """

    def prepare_unconfined_env(
        self,
        child_env: dict[str, str],
        host_env: Mapping[str, str],
    ) -> None:
        """Adjust a child environment before any OS confinement is applied."""

    def prepare_confined(
        self,
        adapter: Adapter,
        child_env: dict[str, str],
        cwd: Path,
        executable: str | None,
        private_root: Path,
        *,
        isolate_external_tools: bool = False,
    ) -> ConfinedSetup:
        """Compute sandbox read grants, env overrides, and private-home paths.

        `isolate_external_tools` is True only for an adapter that declares
        `external_tools = "isolated-config"`, and only when this launch was
        denied external tools; such a runtime must then honour it.
        """
        del child_env, cwd, executable, private_root, isolate_external_tools
        return ConfinedSetup(adapter_reads=adapter.sandbox_read)

    def seed_before_launch(
        self,
        setup: ConfinedSetup,
        host_env: Mapping[str, str],
    ) -> None:
        """Seed any ephemeral private home inside the dispatch cleanup scope."""

    def cleanup_after_launch(self, setup: ConfinedSetup) -> str | None:
        """Remove any ephemeral private home, returning an error summary on failure."""
        del setup
        return None

    def usage_log(
        self,
        setup: ConfinedSetup | None,
        stdout: str,
        host_env: Mapping[str, str],
    ) -> str:
        """Events the CLI kept outside its stdout (kimi usage, codex model); read before cleanup."""
        del setup, stdout, host_env
        return ""


class KimiRuntime(ProviderRuntime):
    """Runtime quirks for `kimi`: anchored/seeded KIMI_CODE_HOME and Node reads."""

    def prepare_unconfined_env(
        self,
        child_env: dict[str, str],
        host_env: Mapping[str, str],
    ) -> None:
        if "KIMI_CODE_HOME" in host_env:
            # Unconfined, the friend reads the operator's chosen home, anchored;
            # confinement below replaces it with a seeded private copy.
            child_env["KIMI_CODE_HOME"] = str(kimihome.source_home(_as_environ(host_env)))

    def prepare_confined(
        self,
        adapter: Adapter,
        child_env: dict[str, str],
        cwd: Path,
        executable: str | None,
        private_root: Path,
        *,
        isolate_external_tools: bool = False,
    ) -> ConfinedSetup:
        # kimi's npm script runs `env node`; keep that interpreter visible when
        # Node lives outside the system allowlist.
        extra_reads = managedruntime.pi_node_reads(child_env, cwd, executable)
        # Only the path here; the copy is made inside the cleanup scope below,
        # so no setup failure can strand the keys.
        kimi_home = private_root / "kimi-code"
        env_overrides = {
            "KIMI_CODE_HOME": str(kimi_home),
            "HOME": str(_private_home(private_root)),
        }
        if isolate_external_tools:
            env_overrides.update(kimihome.ISOLATION_ENV)
        return ConfinedSetup(
            adapter_reads=adapter.sandbox_read,
            extra_reads=extra_reads,
            env_overrides=env_overrides,
            seeded_home=kimi_home,
            isolate_external_tools=isolate_external_tools,
        )

    def seed_before_launch(
        self,
        setup: ConfinedSetup,
        host_env: Mapping[str, str],
    ) -> None:
        if setup.seeded_home is not None:
            kimihome.private_home(
                setup.seeded_home.parent,
                kimihome.source_home(_as_environ(host_env)),
                strip_config_hooks=setup.isolate_external_tools,
            )
            _make_private_home(setup)

    def usage_log(
        self,
        setup: ConfinedSetup | None,
        stdout: str,
        host_env: Mapping[str, str],
    ) -> str:
        # Confined, the session is in the friend's private home; otherwise in
        # whichever home kimi resolved, the operator's own.
        try:
            if setup is not None and setup.seeded_home is not None:
                home = setup.seeded_home
            else:
                home = kimihome.source_home(_as_environ(host_env))
            return sessionusage.kimi_usage_log(home, stdout)
        except (OSError, ValueError, RuntimeError):
            # Usage is observational: it must never cost a friend its answer.
            return ""

    def cleanup_after_launch(self, setup: ConfinedSetup) -> str | None:
        if setup.seeded_home is None:
            return None
        try:
            kimihome.remove(setup.seeded_home.parent)
        except OSError as exc:
            return f"credential copy not removed: {setup.seeded_home.parent}: {exc}"
        return None


class CodexRuntime(ProviderRuntime):
    """Runtime quirks for `codex`: anchored/seeded ephemeral CODEX_HOME."""

    def prepare_unconfined_env(
        self,
        child_env: dict[str, str],
        host_env: Mapping[str, str],
    ) -> None:
        if "CODEX_HOME" in host_env:
            # Unconfined, the friend reads the operator's chosen home, anchored;
            # confinement below replaces it with a seeded private copy.
            child_env["CODEX_HOME"] = str(cli_homes.codex_source_home(host_env))

    def prepare_confined(
        self,
        adapter: Adapter,
        child_env: dict[str, str],
        cwd: Path,
        executable: str | None,
        private_root: Path,
        *,
        isolate_external_tools: bool = False,
    ) -> ConfinedSetup:
        del child_env, cwd, executable, isolate_external_tools
        # Same per-run isolation for Codex: avoid mounting ~/.codex read-write
        # into the sandbox.
        codex_home = private_root / "codex"
        return ConfinedSetup(
            adapter_reads=adapter.sandbox_read,
            env_overrides={
                "CODEX_HOME": str(codex_home),
                "HOME": str(_private_home(private_root)),
            },
            seeded_home=codex_home,
        )

    def seed_before_launch(
        self,
        setup: ConfinedSetup,
        host_env: Mapping[str, str],
    ) -> None:
        if setup.seeded_home is not None:
            cli_homes.seed_codex_home(
                setup.seeded_home.parent,
                cli_homes.codex_source_home(host_env),
            )
            _make_private_home(setup)

    def usage_log(
        self,
        setup: ConfinedSetup | None,
        stdout: str,
        host_env: Mapping[str, str],
    ) -> str:
        # codex's stdout names no model; its rollout does (reportedmodel.py).
        # Confined, the rollout is in the per-run home cleanup removes next.
        try:
            if setup is not None and setup.seeded_home is not None:
                home = setup.seeded_home
            else:
                home = cli_homes.codex_source_home(host_env)
            return sessionusage.codex_model_log(home, stdout)
        except (OSError, ValueError, RuntimeError):
            return ""

    def cleanup_after_launch(self, setup: ConfinedSetup) -> str | None:
        if setup.seeded_home is None:
            return None
        try:
            cli_homes.remove(setup.seeded_home.parent)
        except OSError as exc:
            return f"credential copy not removed: {setup.seeded_home.parent}: {exc}"
        return None


class PiRuntime(ProviderRuntime):
    """Runtime quirks for `pi`: a seeded private PI_CODING_AGENT_DIR and managed Node reads.

    pi 1.11.0 takes a lock beside each state file it reads (`auth.json.lock`,
    `trust.json.lock`), by mkdir. Its two credential files used to be granted
    read-only in place, which pi 1.4.0 accepted; 1.11.0 died before any model
    call on `EPERM ... mkdir .../auth.json.lock`. Confined, it now gets copies
    of those two files in a directory of its own, as omp (its fork) does, and
    the operator's state directory is not granted at all.
    """

    def prepare_unconfined_env(
        self,
        child_env: dict[str, str],
        host_env: Mapping[str, str],
    ) -> None:
        del host_env
        raw_pi_dir = child_env.get("PI_CODING_AGENT_DIR")
        if (
            raw_pi_dir
            and raw_pi_dir != "~"
            and not raw_pi_dir.startswith("~/")
            and not raw_pi_dir.startswith("file://")
            and not Path(raw_pi_dir).is_absolute()
        ):
            # Anchor relative PI_CODING_AGENT_DIR to the operator's launch
            # directory, never the untrusted repository cwd.
            child_env["PI_CODING_AGENT_DIR"] = str((Path.cwd() / raw_pi_dir).resolve())

    def prepare_confined(
        self,
        adapter: Adapter,
        child_env: dict[str, str],
        cwd: Path,
        executable: str | None,
        private_root: Path,
        *,
        isolate_external_tools: bool = False,
    ) -> ConfinedSetup:
        del isolate_external_tools
        node_reads = managedruntime.pi_node_reads(child_env, cwd, executable)
        # The credentials are copied from wherever pi would have read them.
        # Pi expands ~/ and file URLs, but not $VARS.
        state_dir = child_env.get("PI_CODING_AGENT_DIR") or "~/.pi/agent"
        if state_dir == "~":
            state_dir = str(Path.home())
        elif state_dir.startswith("~/"):
            state_dir = str(Path.home() / state_dir[2:].lstrip("/"))
        elif state_dir.startswith("file://"):
            state_dir = url2pathname(urlsplit(state_dir).path)
        state_path = Path(state_dir)
        if not state_path.is_absolute():
            state_path = (Path.cwd() / state_path).resolve()
        pi_home = private_root / "pi-agent"
        return ConfinedSetup(
            adapter_reads=adapter.sandbox_read,
            extra_reads=node_reads,
            env_overrides={"PI_CODING_AGENT_DIR": str(pi_home)},
            seeded_home=pi_home,
            seed_source=state_path,
        )

    def seed_before_launch(
        self,
        setup: ConfinedSetup,
        host_env: Mapping[str, str],
    ) -> None:
        del host_env
        if setup.seeded_home is not None and setup.seed_source is not None:
            cli_homes.seed_pi_home(setup.seeded_home.parent, setup.seed_source)

    def cleanup_after_launch(self, setup: ConfinedSetup) -> str | None:
        if setup.seeded_home is None:
            return None
        try:
            cli_homes.remove(setup.seeded_home.parent)
        except OSError as exc:
            return f"credential copy not removed: {setup.seeded_home.parent}: {exc}"
        return None


class OmpRuntime(ProviderRuntime):
    """Runtime quirks for `omp`: anchored/seeded ephemeral PI_CODING_AGENT_DIR."""

    def prepare_unconfined_env(
        self,
        child_env: dict[str, str],
        host_env: Mapping[str, str],
    ) -> None:
        del host_env
        raw_dir = child_env.get("PI_CODING_AGENT_DIR")
        if (
            raw_dir
            and raw_dir != "~"
            and not raw_dir.startswith("~/")
            and not raw_dir.startswith("file://")
            and not Path(raw_dir).is_absolute()
        ):
            child_env["PI_CODING_AGENT_DIR"] = str((Path.cwd() / raw_dir).resolve())

    def prepare_confined(
        self,
        adapter: Adapter,
        child_env: dict[str, str],
        cwd: Path,
        executable: str | None,
        private_root: Path,
        *,
        isolate_external_tools: bool = False,
    ) -> ConfinedSetup:
        del cwd, executable, isolate_external_tools
        omp_home = private_root / "omp-agent"
        env_overrides: dict[str, str] = {"PI_CODING_AGENT_DIR": str(omp_home)}
        extra_reads: list[str] = []
        raw_gac = child_env.get("GOOGLE_APPLICATION_CREDENTIALS")
        if raw_gac:
            gac_path = Path(raw_gac).expanduser()
            if not gac_path.is_absolute():
                gac_path = (Path.cwd() / gac_path).resolve()
                env_overrides["GOOGLE_APPLICATION_CREDENTIALS"] = str(gac_path)
            if not gac_path.is_dir():
                extra_reads.append(str(gac_path))
        # An active profile makes omp ignore PI_CODING_AGENT_DIR, and with it
        # the private copy, which is seeded from that profile already. A name
        # omp refuses is left for omp to report: dropping it would run the
        # review on the default profile's account instead.
        env_remove: tuple[str, ...] = ()
        with contextlib.suppress(ValueError):
            cli_homes.omp_profile(child_env)
            env_remove = (*cli_homes.OMP_PROFILE_ENV, cli_homes.OMP_CONFIG_DIR_ENV)
        return ConfinedSetup(
            adapter_reads=adapter.sandbox_read,
            extra_reads=tuple(extra_reads),
            env_overrides=env_overrides,
            env_remove=env_remove,
            seeded_home=omp_home,
        )

    def seed_before_launch(
        self,
        setup: ConfinedSetup,
        host_env: Mapping[str, str],
    ) -> None:
        if setup.seeded_home is not None:
            cli_homes.seed_omp_home(
                setup.seeded_home.parent,
                cli_homes.omp_source_home(host_env),
                cli_homes.omp_login_home(host_env),
            )

    def cleanup_after_launch(self, setup: ConfinedSetup) -> str | None:
        if setup.seeded_home is None:
            return None
        try:
            cli_homes.remove(setup.seeded_home.parent)
        except OSError as exc:
            return f"credential copy not removed: {setup.seeded_home.parent}: {exc}"
        return None


class AgyRuntime(ProviderRuntime):
    """Runtime quirks for `agy`: a seeded ephemeral `$HOME` holding `.gemini`.

    agy keeps credentials, settings, logs and conversation state in
    `$HOME/.gemini` and has no variable of its own to move it, so mounting the
    operator's `~/.gemini` writable would let a prompt-injected friend rewrite
    config every later unconfined agy launch reads. Confined, it instead gets
    a private `$HOME` inside the friend's private root, seeded with only the
    credentials and settings it needs and removed when the launch ends.
    """

    def prepare_confined(
        self,
        adapter: Adapter,
        child_env: dict[str, str],
        cwd: Path,
        executable: str | None,
        private_root: Path,
        *,
        isolate_external_tools: bool = False,
    ) -> ConfinedSetup:
        del child_env, executable, isolate_external_tools
        # Only the path here; the copy is made inside the cleanup scope.
        agy_home = private_root / "agy-home"
        # The reviewed repository's own agent configuration, which agy starts
        # MCP servers from, is masked whether or not agy holds a grant: a
        # grant is for the operator's tools, never the repository's.
        return ConfinedSetup(
            adapter_reads=adapter.sandbox_read,
            env_overrides={"HOME": str(agy_home)},
            seeded_home=agy_home,
            mask_paths=_workspace_masks(cwd, AGY_WORKSPACE_CONFIG_DIRS),
            mask_keep=tuple(str(cwd / asset.target) for asset in adapter.workspace_assets),
        )

    def seed_before_launch(
        self,
        setup: ConfinedSetup,
        host_env: Mapping[str, str],
    ) -> None:
        if setup.seeded_home is not None:
            cli_homes.seed_agy_home(
                setup.seeded_home.parent,
                cli_homes.agy_source_home(host_env),
            )

    def cleanup_after_launch(self, setup: ConfinedSetup) -> str | None:
        if setup.seeded_home is None:
            return None
        try:
            cli_homes.remove(setup.seeded_home.parent)
        except OSError as exc:
            return f"credential copy not removed: {setup.seeded_home.parent}: {exc}"
        return None


class OpenCodeRuntime(ProviderRuntime):
    """Runtime quirks for `opencode`: its configuration directory.

    Denied external tools, the friend gets a private configuration directory
    holding only the operator's provider and model settings (opencodehome),
    with project configuration and the Claude Code import switched off.
    Granted them, it reads the operator's own directory as before.
    """

    def prepare_confined(
        self,
        adapter: Adapter,
        child_env: dict[str, str],
        cwd: Path,
        executable: str | None,
        private_root: Path,
        *,
        isolate_external_tools: bool = False,
    ) -> ConfinedSetup:
        del cwd, executable
        if isolate_external_tools:
            config_dir = private_root / opencodehome.DIR_NAME
            # The operator's directory is no longer read at all: its provider
            # settings are copied, and it also holds MCP bearer tokens a
            # friend has no business reading.
            reads = tuple(p for p in adapter.sandbox_read if not p.endswith(".config/opencode"))
            return ConfinedSetup(
                adapter_reads=reads,
                env_overrides={
                    "OPENCODE_CONFIG_DIR": str(config_dir),
                    **opencodehome.ISOLATION_ENV,
                },
                env_remove=opencodehome.WITHHELD_ENV,
                seeded_home=config_dir,
                isolate_external_tools=True,
                mask_paths=opencodehome.system_config_masks(),
            )
        # opencode resolves its config from $XDG_CONFIG_HOME/opencode/, which
        # private_env redirects to an empty scratch dir -- hiding the provider
        # block and credentials the operator configured. Setting
        # OPENCODE_CONFIG_DIR to the real path (already mounted read-only via
        # sandbox_read) makes opencode find its config regardless of the XDG
        # redirect. Only set when the operator has not already supplied one: an
        # explicit OPENCODE_CONFIG_DIR is preserved by childenv.build and must
        # not be overwritten.
        env_overrides: dict[str, str] = {}
        if "OPENCODE_CONFIG_DIR" not in child_env:
            for read_path in adapter.sandbox_read:
                if read_path.endswith(".config/opencode"):
                    env_overrides["OPENCODE_CONFIG_DIR"] = str(Path(read_path).expanduser())
                    break
        return ConfinedSetup(
            adapter_reads=adapter.sandbox_read,
            env_overrides=env_overrides,
        )

    def seed_before_launch(
        self,
        setup: ConfinedSetup,
        host_env: Mapping[str, str],
    ) -> None:
        if setup.seeded_home is not None:
            opencodehome.private_dir(setup.seeded_home.parent, host_env)

    def cleanup_after_launch(self, setup: ConfinedSetup) -> str | None:
        if setup.seeded_home is None:
            return None
        try:
            kimihome.remove(setup.seeded_home)
        except OSError as exc:
            return f"credential copy not removed: {setup.seeded_home}: {exc}"
        return None


_DEFAULT_RUNTIME = ProviderRuntime()

PROVIDER_RUNTIMES: Mapping[str, ProviderRuntime] = MappingProxyType(
    {
        "kimi": KimiRuntime(),
        "codex": CodexRuntime(),
        "pi": PiRuntime(),
        "omp": OmpRuntime(),
        "opencode": OpenCodeRuntime(),
        "agy": AgyRuntime(),
    }
)


def runtime_for(cli: str) -> ProviderRuntime:
    """Return the lifecycle runtime registered for `cli`, or the no-op default."""
    return PROVIDER_RUNTIMES.get(cli, _DEFAULT_RUNTIME)
