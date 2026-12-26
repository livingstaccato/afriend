import contextlib
import dataclasses
import os
import signal
import sys
import time

import pytest

from afriend import readiness as readiness_module
from afriend.adapters import FriendSpec, load_adapters
from afriend.authority import DENY_ALL, AuthorityPolicy
from afriend.cliargs import build_parser
from afriend.commands import friends as friends_module
from afriend.commands.friends import validate_resume_capabilities
from afriend.errors import UsageError
from afriend.paths import ADAPTER_DIR
from afriend.providerconfig import ProviderPolicy
from afriend.readiness import (
    DenyProbeResult,
    ReadinessState,
    assess_all,
    probe_deny_argv,
)


@pytest.fixture
def registry():
    return load_adapters(ADAPTER_DIR)


def _probe_adapter(registry, name="codex"):
    return dataclasses.replace(
        registry[name],
        deny_external_tools_probe_argv=("--deny", "--help"),
        deny_external_tools_probe_markers=("--deny",),
    )


def _shim(path, body):
    path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def test_frozen_resume_skips_fresh_resolution_but_reprobes_capability(monkeypatch):
    frozen = FriendSpec(
        name="codex-ops",
        cli="codex",
        lens="ops",
        model="gpt-5",
        effort="high",
        scope="repo",
        timeout=900,
    )
    args = build_parser().parse_args(["run", "spec.md", "--mode", "report"])
    args._resume_roster = [frozen]
    args._resume_meta = {"roster_source": None}

    def fresh_resolution_would_probe(*_args, **_kwargs):
        raise AssertionError("resume attempted fresh provider resolution")

    capability_checks = []
    monkeypatch.setattr(friends_module, "resolve_friends", fresh_resolution_would_probe)
    monkeypatch.setattr(
        friends_module,
        "validate_resume_capabilities",
        lambda specs, registry, policy: capability_checks.append((specs, registry, policy)),
    )

    resolved, specs = friends_module.roster_for_run(args, {}, None, [])

    assert specs == [frozen]
    assert resolved.specs == [frozen]
    assert capability_checks == [([frozen], {}, DENY_ALL)]


@pytest.mark.parametrize(
    "probe",
    [
        '["--deny", "run"]',
        '["--deny", "--help\\nmodel prompt"]',
        "[" + ", ".join(['"x"'] * 33) + "]",
        '["' + "x" * 257 + '", "--help"]',
    ],
)
def test_deny_capability_probe_is_bounded_and_cannot_invoke_a_model(tmp_path, probe):
    (tmp_path / "bad.toml").write_text(
        "\n".join(
            [
                'name = "bad"',
                'external_tools = "deny-argv"',
                'deny_external_tools_argv = ["--deny"]',
                f"deny_external_tools_probe_argv = {probe}",
                'deny_external_tools_probe_markers = ["--deny"]',
            ]
        ),
        encoding="utf-8",
    )

    with pytest.raises(UsageError, match="capability probe"):
        load_adapters(tmp_path)


def test_deny_capability_probe_markers_are_bounded(tmp_path):
    (tmp_path / "bad.toml").write_text(
        "\n".join(
            [
                'name = "bad"',
                'external_tools = "deny-argv"',
                'deny_external_tools_argv = ["--deny"]',
                'deny_external_tools_probe_argv = ["--deny", "--help"]',
                f'deny_external_tools_probe_markers = ["{"x" * 257}"]',
            ]
        ),
        encoding="utf-8",
    )

    with pytest.raises(UsageError, match="capability probe markers"):
        load_adapters(tmp_path)


@pytest.mark.posix_only(
    reason="starts a #!/bin/sh script as the executable, which Windows cannot run"
)
def test_deny_argv_probe_accepts_only_a_successful_bounded_marker_match(tmp_path, registry):
    adapter = _probe_adapter(registry)
    supported = _shim(tmp_path / "supported", 'printf "%s\\n" "--deny supported"')
    rejected = _shim(tmp_path / "rejected", 'printf "%s\\n" "unknown option" >&2; exit 2')
    hostile = _shim(tmp_path / "hostile", 'printf "%070000d" 0')

    assert probe_deny_argv(adapter, str(supported)).supported
    assert not probe_deny_argv(adapter, str(rejected)).supported
    result = probe_deny_argv(adapter, str(hostile))
    assert not result.supported
    assert len(result.reason) <= 300


@pytest.mark.posix_only(
    reason="starts a #!/bin/sh script as the executable, which Windows cannot run"
)
def test_deny_argv_probe_times_out_without_model_or_network_fallback(tmp_path, registry):
    adapter = _probe_adapter(registry)
    slow = _shim(tmp_path / "slow", "sleep 2")

    result = probe_deny_argv(adapter, str(slow), timeout_s=0.02)

    assert not result.supported
    assert "timed out" in result.reason


@pytest.mark.windows_only(
    reason="exercises the Windows-specific taskkill_tree fallback and its "
    "survivor-suspected reason enrichment directly"
)
def test_deny_argv_probe_names_a_suspected_survivor_in_its_reason(tmp_path, registry, monkeypatch):
    """A code review of the readiness probe's Windows timeout path found
    `taskkill_tree`'s return value was discarded entirely -- a survivor
    (taskkill itself refused or timed out) was reported only as a plain
    "timed out", identical to the ordinary case where cleanup succeeded."""
    from afriend import wingroup

    # The probe now runs in a Job Object and falls back to taskkill_tree only
    # when job setup fails; either reporting a survivor must reach the reason.
    monkeypatch.setattr(wingroup, "terminate", lambda *_a, **_k: True)
    monkeypatch.setattr(wingroup, "taskkill_tree", lambda *_a, **_k: True)
    adapter = dataclasses.replace(
        _probe_adapter(registry),
        deny_external_tools_probe_argv=("-c", "import time; time.sleep(60)"),
    )

    # process.kill() (unmocked) still genuinely terminates this real
    # process -- only taskkill_tree's reported outcome is overridden, to
    # check the wiring without actually leaking anything.
    result = probe_deny_argv(adapter, sys.executable, timeout_s=0.2)

    assert not result.supported
    assert "timed out" in result.reason
    assert "may have survived" in result.reason


def _assert_process_dead(pid: int) -> None:
    """See tests/test_spawn.py's identical helper for the Windows-vs-POSIX
    rationale; duplicated rather than imported since test modules in this
    repo do not import fixtures/helpers from one another."""
    if sys.platform == "win32":
        with pytest.raises(OSError):
            os.kill(pid, signal.SIGTERM)
    else:
        with pytest.raises(ProcessLookupError):
            os.kill(pid, signal.SIGTERM)


@pytest.mark.windows_only(
    reason="c-0006: exercises the Windows-specific timeout branch of the "
    "deny-argv capability probe, which needs a real child process tree -- "
    "the POSIX branch already kills the whole process group via os.killpg "
    "and has no equivalent gap"
)
def test_deny_argv_probe_timeout_kills_the_whole_tree_not_just_the_shim(tmp_path, registry):
    """A code review of the Windows port found that this probe's timeout
    branch called process.kill() on only the immediate process. For the
    .cmd-shimmed CLIs this port exists to support, that shim spawns the real
    agent process as a child -- so a slow-starting shim (cold npm cache, an
    on-access AV scan) left the real CLI process running after the probe
    gave up on it, with nothing to report the survivor."""
    pidfile = tmp_path / "child.pid"
    shim_spawns_a_child_then_hangs = (
        "import subprocess, sys, time\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open(r'{pidfile}', 'w').write(str(p.pid))\n"
        "time.sleep(60)\n"
    )
    adapter = dataclasses.replace(
        registry["codex"],
        deny_external_tools_probe_argv=("-c", shim_spawns_a_child_then_hangs),
        deny_external_tools_probe_markers=("unused",),
    )

    result = probe_deny_argv(adapter, sys.executable, timeout_s=2.0)

    assert not result.supported
    assert "timed out" in result.reason
    deadline = time.monotonic() + 5.0
    while not pidfile.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    child_pid = int(pidfile.read_text().strip())
    _assert_process_dead(child_pid)


@pytest.mark.posix_only(
    reason="starts a #!/bin/sh script as the executable, which Windows cannot run"
)
def test_readiness_blocks_rejected_deny_flags_and_caches_process_snapshot(tmp_path, registry):
    adapter = _probe_adapter(registry)
    counter = tmp_path / "count"
    shim = _shim(
        tmp_path / "counter",
        f'printf x >> "{counter}"; printf "%s\\n" "unknown option" >&2; exit 2',
    )

    first = assess_all(
        {"codex": adapter},
        ProviderPolicy({}),
        env={},
        which=lambda _binary: str(shim),
        authority_policy=DENY_ALL,
    )
    second = assess_all(
        {"codex": adapter},
        ProviderPolicy({}),
        env={},
        which=lambda _binary: str(shim),
        authority_policy=DENY_ALL,
    )

    assert first["codex"].state is ReadinessState.POLICY_BLOCKED
    assert second["codex"].state is ReadinessState.POLICY_BLOCKED
    assert counter.read_text() == "x"


def test_disabled_and_host_excluded_automatic_providers_are_not_capability_probed(registry):
    adapter = _probe_adapter(registry)
    probes = []
    disabled_policy = ProviderPolicy(
        {"codex": dataclasses.replace(ProviderPolicy({}).setting("codex"), enabled=False)}
    )

    disabled = assess_all(
        {"codex": adapter},
        disabled_policy,
        which=lambda _binary: "/bin/codex",
        authority_policy=DENY_ALL,
        capability_probe=lambda *_args: probes.append("disabled"),
    )
    hosted = assess_all(
        {"codex": adapter},
        ProviderPolicy({}),
        env={"CODEX_SESSION_ID": "present"},
        which=lambda _binary: "/bin/codex",
        authority_policy=DENY_ALL,
        capability_probe=lambda *_args: probes.append("host"),
    )

    assert disabled["codex"].state is ReadinessState.DISABLED
    assert hosted["codex"].state is ReadinessState.HOST_EXCLUDED
    assert probes == []


def test_explicit_provider_override_still_requires_capability_verification(registry):
    adapter = _probe_adapter(registry)
    probes: list[str] = []
    disabled_policy = ProviderPolicy(
        {"codex": dataclasses.replace(ProviderPolicy({}).setting("codex"), enabled=False)}
    )

    rows = assess_all(
        {"codex": adapter},
        disabled_policy,
        env={"CODEX_SESSION_ID": "present"},
        which=lambda _binary: "/bin/codex",
        authority_policy=DENY_ALL,
        selection_policy=False,
        capability_probe=lambda *_args: (
            probes.append("codex") or DenyProbeResult(False, "unsupported explicit provider")
        ),
    )

    assert rows["codex"].state is ReadinessState.POLICY_BLOCKED
    assert probes == ["codex"]


def test_resume_reprobes_frozen_provider_without_discovery_policy(registry, tmp_path):
    adapter = _probe_adapter(registry)
    shim = _shim(tmp_path / "changed-codex", 'printf "%s\\n" "unknown option"; exit 2')
    probes: list[str] = []

    with pytest.raises(UsageError, match=r"saved provider.*policy-blocked"):
        validate_resume_capabilities(
            [FriendSpec("codex-ops-0", "codex", "ops", None, None, "doc", 30)],
            {"codex": adapter},
            AuthorityPolicy.deny_all(),
            which=lambda _binary: str(shim),
            capability_probe=lambda candidate, executable: (
                probes.append(f"{candidate.name}:{executable}")
                or DenyProbeResult(False, "deny flags disappeared")
            ),
        )

    assert probes == [f"codex:{shim}"]


def test_resume_capability_validation_does_not_rediscover_current_host(monkeypatch, registry):
    from afriend import readiness

    def host_detection_is_forbidden(*_args, **_kwargs):
        raise AssertionError("resume capability validation rediscovered the current host")

    monkeypatch.setattr(readiness, "detect_host", host_detection_is_forbidden)

    validate_resume_capabilities(
        [FriendSpec("codex-ops-0", "codex", "ops", None, None, "doc", 30)],
        {"codex": registry["codex"]},
        AuthorityPolicy.deny_all(),
        which=lambda _binary: "/bin/codex",
        capability_probe=lambda *_args: DenyProbeResult(True, "verified"),
    )


def _wait_until_dead(pid: int, *, within_s: float = 5.0) -> bool:
    deadline = time.monotonic() + within_s
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


@pytest.mark.posix_only(
    reason="starts a #!/bin/sh script as the executable, which Windows cannot run"
)
def test_deny_argv_probe_sweeps_a_descendant_left_behind_by_a_clean_exit(tmp_path, registry):
    """A provider that exits 0 can leave an updater or MCP helper running in
    its process group; the probe must not report ready while it survives."""
    adapter = _probe_adapter(registry)
    pidfile = tmp_path / "child.pid"
    shim = _shim(
        tmp_path / "leaky",
        f'sleep 60 >/dev/null 2>&1 </dev/null &\necho $! > "{pidfile}"\n'
        'printf "%s\\n" "--deny supported"\nexit 0',
    )

    result = probe_deny_argv(adapter, str(shim))

    child_pid = int(pidfile.read_text().strip())
    try:
        assert _wait_until_dead(child_pid), "probe left its backgrounded child running"
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.kill(child_pid, signal.SIGKILL)
    assert result.supported, result.reason


@pytest.mark.posix_only(
    reason="uses os.setsid to leave the probe's process group, a POSIX-only escape"
)
def test_deny_argv_probe_fails_when_an_escaped_descendant_holds_its_output_open(tmp_path, registry):
    """A setsid() escapee is out of reach of the group sweep; the pipe it still
    holds keeps a pump thread alive, which must fail the probe, not pass it."""
    pidfile = tmp_path / "escapee.pid"
    escapes_with_stdout = (
        "import os, subprocess, sys, time\n"
        "p = subprocess.Popen([sys.executable, '-c', "
        "'import os, time; os.setsid(); time.sleep(30)'])\n"
        f"open(r'{pidfile}', 'w').write(str(p.pid))\n"
        "while os.getsid(p.pid) == os.getsid(0):\n"
        "    time.sleep(0.01)\n"
        "print('--deny supported', flush=True)\n"
    )
    adapter = dataclasses.replace(
        registry["codex"],
        deny_external_tools_probe_argv=("-c", escapes_with_stdout),
        deny_external_tools_probe_markers=("--deny",),
    )

    started = time.monotonic()
    try:
        result = probe_deny_argv(adapter, sys.executable, timeout_s=5.0)
    finally:
        if pidfile.exists():
            with contextlib.suppress(ProcessLookupError):
                os.kill(int(pidfile.read_text().strip()), signal.SIGKILL)

    assert not result.supported
    assert "descendant" in result.reason
    assert time.monotonic() - started < 10.0


@pytest.mark.slow
@pytest.mark.posix_only(
    reason="starts a #!/bin/sh script as the executable, which Windows cannot run"
)
def test_deny_argv_probe_waits_for_a_cli_that_starts_slowly(tmp_path, registry):
    """OMP's `--help` took 1.3-7s on a busy machine and was refused at 2s."""
    slow = _shim(tmp_path / "slow", 'sleep 2.5; printf "%s\\n" "--deny"')

    result = probe_deny_argv(_probe_adapter(registry), str(slow))

    assert result.supported, result.reason


def _refuse_killpg(monkeypatch, times):
    """Make the first `times` group signals fail with EPERM; None means all."""
    real = os.killpg
    refused = []

    def killpg(pgid, sig):
        if times is None or len(refused) < times:
            refused.append((pgid, sig))
            raise PermissionError(1, "Operation not permitted")
        return real(pgid, sig)

    monkeypatch.setattr(os, "killpg", killpg)
    return refused


@pytest.mark.posix_only(reason="process groups and killpg are POSIX-only")
def test_deny_argv_probe_rechecks_a_group_whose_kill_was_refused(monkeypatch, tmp_path, registry):
    """macOS answers EPERM while a group's last member is still exiting, as the
    `security` helper behind `claude --help` often is. That is no survivor."""
    shim = _shim(tmp_path / "ok", 'printf "%s\\n" "--deny"')
    refused = _refuse_killpg(monkeypatch, 3)

    result = probe_deny_argv(_probe_adapter(registry), str(shim))

    assert len(refused) == 3
    assert result.supported, result.reason


@pytest.mark.posix_only(reason="process groups and killpg are POSIX-only")
def test_deny_argv_probe_still_fails_when_a_refused_group_stays(monkeypatch, tmp_path, registry):
    shim = _shim(tmp_path / "ok", 'printf "%s\\n" "--deny"')
    monkeypatch.setattr(readiness_module, "_PROBE_KILL_TIMEOUT_S", 0.2)
    _refuse_killpg(monkeypatch, None)

    result = probe_deny_argv(_probe_adapter(registry), str(shim))

    assert not result.supported
    assert "descendant running after cleanup" in result.reason
