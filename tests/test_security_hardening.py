"""Targeted security and confinement regression tests."""

import argparse
import contextlib
import errno
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from afriend import (
    adapters,
    childenv,
    execresolve,
    gitproc,
    http_transport,
    isolation,
    kimihome,
    managedruntime,
    procgroup,
    procio,
    sandbox,
    secureio,
    snapshots,
    spawn,
    trust,
)
from afriend.commands import confinement, runs
from afriend.errors import UsageError

# ---------------------------------------------------------------------------
# 1 & 2. sandbox.py: macOS Seatbelt, Linux bwrap, _is_install_root, safe_which
# ---------------------------------------------------------------------------


def test_darwin_profile_restricts_mach_network_and_drops_ipc_shm(tmp_path):
    workdir = tmp_path / "iso"
    workdir.mkdir()
    profile = sandbox.darwin_profile(sandbox.SandboxPolicy(workdir=workdir))

    assert "(allow mach-lookup)" not in profile
    assert '(global-name "com.apple.system.logger")' in profile
    assert '(global-name "com.apple.system.opendirectoryd.libinfo")' in profile
    assert '(global-name "com.apple.SystemConfiguration.configd")' in profile
    assert '(global-name "com.apple.trustd.agent")' in profile
    assert '(global-name "com.apple.SecurityServer")' in profile
    assert '(global-name "com.apple.distributed_notifications@Uv3")' in profile

    assert "(allow ipc-posix-shm)" not in profile
    assert "(allow network*)" not in profile
    # Per-port allows, never a blanket "*:*": cloud metadata is on port 80.
    allow = '(allow network-outbound (remote ip "*:53") (remote ip "*:443"))'
    assert allow in profile
    assert '"*:*"' not in profile
    assert '(deny network-outbound (remote ip "localhost:*"))' in profile
    assert profile.index(allow) < profile.index('(deny network-outbound (remote ip "localhost:*"))')


def test_linux_argv_unshares_ipc_uts_and_drops_all_caps(tmp_path):
    workdir = tmp_path / "iso"
    workdir.mkdir()
    argv = sandbox.linux_argv(sandbox.SandboxPolicy(workdir=workdir))

    assert "--unshare-pid" in argv
    assert "--unshare-ipc" in argv
    assert "--unshare-uts" in argv
    cap_idx = argv.index("--cap-drop")
    assert argv[cap_idx + 1] == "ALL"


@pytest.mark.skipif(
    not sys.platform.startswith("linux") or shutil.which(sandbox.BWRAP) is None,
    reason="requires Linux with bubblewrap installed",
)
@pytest.mark.sandbox
def test_real_bwrap_accepts_hardened_namespace_and_cap_flags(tmp_path):
    workdir = tmp_path / "iso"
    workdir.mkdir()
    policy = sandbox.policy_for(workdir, "true", ())
    argv = sandbox.wrap([shutil.which("true") or "/bin/true"], sandbox.BWRAP, policy)
    result = subprocess.run(argv, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


@pytest.mark.posix_only(reason="uses symlinks to test resolved home and XDG roots")
def test_is_install_root_rejects_resolved_home_xdg_and_system_roots(tmp_path, monkeypatch):
    real_home = tmp_path / "real-home"
    (real_home / "lib").mkdir(parents=True)
    (real_home / ".local" / "lib").mkdir(parents=True)
    link_home = tmp_path / "link-home"
    link_home.symlink_to(real_home, target_is_directory=True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: link_home))

    assert sandbox._is_install_root(link_home) is False
    assert sandbox._is_install_root(real_home) is False
    assert sandbox._is_install_root(link_home / ".local") is False
    assert sandbox._is_install_root(real_home / ".local") is False
    for sys_root in ("/", "/usr", "/var", "/tmp", "/private/tmp"):
        assert sandbox._is_install_root(Path(sys_root)) is False


def test_sandbox_detect_and_policy_for_use_safe_which(tmp_path, monkeypatch):
    monkeypatch.setattr(execresolve.shutil, "which", lambda _name: "relative/bwrap")
    assert sandbox.detect(platform="linux") is None
    policy = sandbox.policy_for(tmp_path / "iso", "relative-tool", ())
    assert policy.read_paths == ()


@pytest.mark.posix_only(reason="tests symlink refusal on POSIX write_path creation")
def test_linux_argv_does_not_create_through_symlinked_write_path(tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    link = tmp_path / "symlink-write"
    link.symlink_to(outside, target_is_directory=True)
    target = link / "nested"
    workdir = tmp_path / "iso"
    workdir.mkdir()

    sandbox.linux_argv(sandbox.SandboxPolicy(workdir=workdir, write_paths=(target,)))
    assert not (outside / "nested").exists()


# ---------------------------------------------------------------------------
# 3. kimihome.py: nested 0o500/0o000 removal & Windows reparse rejection
# ---------------------------------------------------------------------------


@pytest.mark.posix_only(reason="POSIX mode bits and symlinks")
def test_kimihome_remove_handles_nested_0o500_and_0o000_without_touching_parent(tmp_path):
    parent = tmp_path / "parent"
    parent.mkdir(mode=0o750)
    parent.chmod(0o750)
    home = parent / "kimi-code"
    deep = home / "a" / "b" / "c"
    deep.mkdir(parents=True)
    secret = deep / "token.json"
    secret.write_text("secret", encoding="utf-8")
    secret.chmod(0o000)

    outside = tmp_path / "outside"
    outside.mkdir()
    outside_file = outside / "keep.txt"
    outside_file.write_text("safe", encoding="utf-8")
    (home / "escape").symlink_to(outside, target_is_directory=True)

    deep.chmod(0o000)
    (home / "a" / "b").chmod(0o500)
    (home / "a").chmod(0o000)
    home.chmod(0o500)

    kimihome.remove(home)

    assert not home.exists()
    assert stat.S_IMODE(parent.stat().st_mode) == 0o750
    assert outside_file.read_text(encoding="utf-8") == "safe"


def test_kimihome_remove_windows_rejects_junction_without_following(tmp_path, monkeypatch):
    home = tmp_path / "kimi-code"
    junction = home / "creds"
    junction.mkdir(parents=True)
    victim = junction / "keep.txt"
    victim.write_text("safe", encoding="utf-8")

    real_scandir = os.scandir

    class _FakeEntry:
        def __init__(self, wrapped):
            self._wrapped = wrapped
            self.path = wrapped.path
            self.name = wrapped.name

        def stat(self, *, follow_symlinks=True):
            real = self._wrapped.stat(follow_symlinks=follow_symlinks)
            if Path(self.path) == junction:
                return SimpleNamespace(st_mode=real.st_mode, st_reparse_tag=0xA0000003)
            return SimpleNamespace(st_mode=real.st_mode, st_reparse_tag=0)

    @contextlib.contextmanager
    def fake_scandir(path):
        with real_scandir(path) as entries:
            yield [_FakeEntry(e) for e in entries]

    monkeypatch.setattr(kimihome.os, "scandir", fake_scandir)
    with pytest.raises(OSError) as exc_info:
        kimihome._remove_windows(home)

    assert exc_info.value.errno == errno.ELOOP
    assert victim.read_text(encoding="utf-8") == "safe"


# ---------------------------------------------------------------------------
# 4. managedruntime.py: ignore relative XDG_DATA_HOME per XDG spec
# ---------------------------------------------------------------------------


@pytest.mark.posix_only(reason="managed POSIX Pi launcher contract")
def test_managedruntime_ignores_relative_xdg_data_home_and_falls_back_to_home(tmp_path):
    launcher = Path(__file__).parent / "fixtures/pi/managed-launcher.sh"

    # Hostile relative XDG_DATA_HOME pointing inside repo cwd must be ignored.
    hostile_node = tmp_path / "rel-data/pi-node/current/bin/node"
    hostile_node.parent.mkdir(parents=True)
    hostile_node.write_text("#!/bin/sh\nexit 0\n")
    hostile_node.chmod(0o755)

    real_home = tmp_path / "home"
    home_node = real_home / ".local/share/pi-node/current/bin/node"
    home_node.parent.mkdir(parents=True)
    home_node.write_text("#!/bin/sh\nexit 0\n")
    home_node.chmod(0o755)

    env = {"HOME": str(real_home), "XDG_DATA_HOME": "rel-data", "PATH": ""}
    reads = managedruntime.pi_node_reads(env, tmp_path, str(launcher))
    assert str(home_node) in reads
    assert str(hostile_node) not in reads

    # With relative HOME as well, neither cwd nor relative HOME is consulted.
    env_rel_home = {"HOME": "rel-home", "XDG_DATA_HOME": "rel-data", "PATH": ""}
    assert managedruntime.pi_node_reads(env_rel_home, tmp_path, str(launcher)) == ()


# ---------------------------------------------------------------------------
# 5. childenv.py: scrub empty and relative PATH, PYTHONPATH, NODE_PATH entries
# ---------------------------------------------------------------------------


def test_childenv_build_scrubs_relative_and_empty_search_paths():
    abs_a = str(Path("/usr/bin").resolve()) if sys.platform != "win32" else "C:\\Tools"
    abs_b = str(Path("/usr/local/bin").resolve()) if sys.platform != "win32" else "C:\\Libs"
    sep = os.pathsep
    source = {
        "PATH": f".{sep}{sep}relative/bin{sep}{abs_a}",
        "PYTHONPATH": f"{sep}.{sep}./src{sep}{abs_b}",
        "NODE_PATH": f".{sep}node_modules",
    }
    kept = childenv.build(environ=source)
    assert kept["PATH"] == abs_a
    assert kept["PYTHONPATH"] == abs_b
    assert "NODE_PATH" not in kept


@pytest.mark.posix_only(reason="POSIX empty PATH falls back to os.devnull")
def test_childenv_build_sets_devnull_when_all_path_entries_are_relative():
    kept = childenv.build(environ={"PATH": ".:bin:", "PYTHONPATH": ".:", "NODE_PATH": ""})
    assert kept["PATH"] == os.devnull
    assert "PYTHONPATH" not in kept
    assert "NODE_PATH" not in kept


# ---------------------------------------------------------------------------
# 6. execresolve.py: Windows dummy CWD exe + quote stripping + taskkill
# ---------------------------------------------------------------------------


def test_windows_safe_which_ignores_cwd_dummy_and_strips_quotes(tmp_path, monkeypatch):
    cwd_dir = tmp_path / "repo"
    cwd_dir.mkdir()
    (cwd_dir / "git.exe").write_bytes(b"hostile")

    trusted = tmp_path / "Git Cmd"
    trusted.mkdir()
    real_git = trusted / "git.exe"
    real_git.write_bytes(b"real")
    real_git.chmod(0o755)
    # Also ensure an extensionless POSIX script beside git.exe is never chosen
    # over a PATHEXT executable on Windows (Python 3.11 WinError 193 regression).
    extensionless = trusted / "git"
    extensionless.write_text("#!/bin/sh\n", encoding="utf-8")
    extensionless.chmod(0o755)

    monkeypatch.chdir(cwd_dir)
    monkeypatch.setattr(execresolve, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setenv("PATH", f'.{os.pathsep}"{trusted}"')

    def fake_which(cmd: str) -> str | None:
        if cmd == "git":
            return str(cwd_dir / "git.exe")
        if Path(cmd) == trusted / "git":
            return str(real_git)
        return None

    monkeypatch.setattr(execresolve.shutil, "which", fake_which)
    resolved = execresolve.safe_which("git")
    assert resolved is not None and Path(resolved).samefile(real_git)


def test_taskkill_executable_raises_instead_of_bare_fallback(monkeypatch):
    monkeypatch.delenv("SYSTEMROOT", raising=False)
    monkeypatch.delenv("WINDIR", raising=False)
    monkeypatch.setattr(execresolve, "safe_which", lambda _name: None)
    with pytest.raises(FileNotFoundError, match="taskkill"):
        execresolve.taskkill_executable()


# ---------------------------------------------------------------------------
# 7. isolation.py & snapshots.py: hardened git flags & secure artifact reads
# ---------------------------------------------------------------------------


def test_isolation_and_snapshots_pass_hardened_git_flags(tmp_path, monkeypatch):
    recorded: list[list[str]] = []

    def fake_run(cmd, **_kwargs):
        recorded.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, stdout=str(tmp_path.resolve()) + "\n", stderr="")

    class FakePopen:
        """isolation's git calls go through gitproc's bounded runner."""

        returncode = 0

        def __init__(self, cmd, **_kwargs):
            recorded.append(list(cmd))

        def communicate(self, timeout=None):
            return (str(tmp_path.resolve()) + "\n").encode(), b""

    monkeypatch.setattr(gitproc.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(snapshots.subprocess, "run", fake_run)
    monkeypatch.setattr(gitproc.execresolve, "git_executable", lambda: "/usr/bin/git")
    monkeypatch.setattr(snapshots, "git_executable", lambda: "/usr/bin/git")

    isolation._git(tmp_path, "status")
    isolation._resolve_head(tmp_path)
    isolation._require_repo_root(tmp_path)
    isolation.remove_worktree(tmp_path, tmp_path / "wt")
    snapshots._git(tmp_path, "status")
    snapshots._commit_blob(tmp_path, "a" * 40, Path("doc.md"))
    snapshots._resume_commit_blob(tmp_path, "a" * 40, "doc.md")

    assert len(recorded) == 7
    for cmd in recorded:
        assert "core.fsmonitor=false" in cmd
        assert "protocol.ext.allow=never" in cmd
        assert "filter.lfs.smudge=" in cmd
        assert "filter.lfs.clean=" in cmd
        assert "filter.lfs.process=" in cmd
        assert any(arg.startswith("core.hooksPath=") for arg in cmd)


@pytest.mark.posix_only(reason="tests symlinked artifact dir and FIFO rejection")
def test_snapshots_reject_symlinked_artifact_dir_and_oversized_file(tmp_path, monkeypatch):
    run_dir = tmp_path / "run"
    run_dir.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    file_outside = outside / "doc.md"
    file_outside.write_text("hello", encoding="utf-8")
    (run_dir / "artifact").symlink_to(outside, target_is_directory=True)

    with pytest.raises(UsageError, match="unavailable"):
        snapshots.resume_frozen_artifact(run_dir)

    digest = "sha256:" + hashlib.sha256(b"hello").hexdigest()
    with pytest.raises(UsageError, match="unreadable"):
        snapshots.SnapshotIdentity.create(None, run_dir / "artifact" / "doc.md", digest)

    identity = snapshots.SnapshotIdentity(
        repo_root=None,
        commit=None,
        tree=None,
        artifact_path=str(run_dir / "artifact" / "doc.md"),
        artifact_hash=digest,
    )
    with pytest.raises(UsageError, match="missing or unreadable"):
        identity.verify(run_dir / "artifact" / "doc.md")

    # Bounded size check on streaming digest
    real_dir = tmp_path / "real-artifact"
    real_dir.mkdir()
    big = real_dir / "big.md"
    big.write_bytes(b"a" * 128)
    with pytest.raises(OSError) as exc_info:
        snapshots._stream_sha256(big, max_bytes=64)
    assert exc_info.value.errno == errno.EFBIG


# ---------------------------------------------------------------------------
# 8. http_transport.py: wall-clock deadline, redirects, loopback proxy, redaction
# ---------------------------------------------------------------------------


def _http_adapter(endpoint: str) -> adapters.Adapter:
    return adapters.Adapter(
        name="ollama",
        binary="",
        base_argv=[],
        prompt_mode="stdin",
        prompt_flag="",
        readonly_argv=[],
        schema_flag="",
        model_flag="",
        internal_timeout_flag="",
        effort_kind="none",
        transport="http",
        endpoint=endpoint,
    )


def _http_spec() -> adapters.FriendSpec:
    return adapters.FriendSpec(
        name="ollama-ops-0",
        cli="ollama",
        lens="ops",
        model="qwen3:0.6b",
        effort=None,
        scope="doc",
        timeout=2,
    )


def test_http_transport_enforces_wall_clock_deadline_on_trickle_server(tmp_path):
    stop_server = threading.Event()

    class _TrickleHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", 0))
            _ = self.rfile.read(length)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "10000")
            self.end_headers()
            for _ in range(100):
                if stop_server.is_set():
                    break
                try:
                    self.wfile.write(b"x")
                    self.wfile.flush()
                except OSError:
                    break
                time.sleep(0.1)

        def log_message(self, *_args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), _TrickleHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    prompt = tmp_path / "p.txt"
    prompt.write_text("review", encoding="utf-8")
    started = time.monotonic()
    try:
        result = http_transport.run_request(
            _http_adapter(f"http://127.0.0.1:{server.server_port}/api/generate"),
            _http_spec(),
            prompt,
            timeout_s=1,
        )
    finally:
        stop_server.set()
        server.shutdown()
        server.server_close()

    assert result.timed_out is True
    assert result.failure_reason == "timeout"
    assert time.monotonic() - started < 4.0


def test_http_transport_refuses_redirects_and_bypasses_loopback_proxy(tmp_path, monkeypatch):
    hit_target = threading.Event()

    class _RedirectHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            if self.path == "/target":
                hit_target.set()
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")
                return
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/target")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), _RedirectHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    prompt = tmp_path / "p.txt"
    prompt.write_text("review", encoding="utf-8")
    # Set a broken ambient proxy; loopback must bypass it and reach the local server directly.
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
    try:
        result = http_transport.run_request(
            _http_adapter(f"http://127.0.0.1:{server.server_port}/api/generate"),
            _http_spec(),
            prompt,
            timeout_s=5,
        )
    finally:
        server.shutdown()
        server.server_close()

    assert not hit_target.is_set()
    assert result.exit_code == 302
    assert result.failure_reason == "http 302"


def test_http_transport_strips_userinfo_and_query_from_argv_and_diagnostics(tmp_path):
    prompt = tmp_path / "p.txt"
    prompt.write_text("review", encoding="utf-8")
    result = http_transport.run_request(
        _http_adapter("http://alice:supersecret@127.0.0.1:1/api/generate?api_key=tok123"),
        _http_spec(),
        prompt,
        timeout_s=2,
    )
    assert result.argv[1] == "http://127.0.0.1:1/api/generate"
    assert "supersecret" not in " ".join(result.argv)
    assert "tok123" not in " ".join(result.argv)
    assert "supersecret" not in result.stderr
    assert "tok123" not in result.stderr


def test_http_stop_worker_returns_orphans_suspected_instead_of_raising():
    class _ImmortalWorker:
        def terminate(self):
            pass

        def kill(self):
            pass

        def join(self, _timeout=None):
            pass

        def is_alive(self):
            return True

    assert http_transport._stop_worker(_ImmortalWorker()) is True  # type: ignore[arg-type]


# ---------------------------------------------------------------------------
# 9. secureio.py: Linux fchmod, O_NONBLOCK FIFO rejection, Windows reparse order
# ---------------------------------------------------------------------------


@pytest.mark.posix_only(reason="tests POSIX fchmod and FIFO O_NONBLOCK handling")
def test_secureio_fchmod_and_fifo_rejection_work_on_posix(tmp_path):
    created = secureio.secure_mkdir(tmp_path / "owned")
    assert stat.S_IMODE(created.stat().st_mode) == 0o700

    regular = created / "file.txt"
    regular.write_text("ok", encoding="utf-8")
    regular.chmod(0o644)
    secureio.repair_private(regular, directory=False)
    assert stat.S_IMODE(regular.stat().st_mode) == 0o600

    created.chmod(0o755)
    secureio.repair_private(created, directory=True)
    assert stat.S_IMODE(created.stat().st_mode) == 0o700

    link = tmp_path / "link-file"
    link.symlink_to(regular)
    with pytest.raises(OSError) as exc_info:
        secureio.repair_private(link, directory=False)
    assert exc_info.value.errno == errno.ELOOP

    fifo = created / "pipe"
    os.mkfifo(fifo, 0o600)
    with pytest.raises(OSError):
        secureio.secure_open_read(fifo, root=created)
    with pytest.raises(OSError):
        secureio.secure_write_bytes(fifo, b"hi", root=created)


def test_secureio_win_walk_rejects_dangling_reparse_before_exists(tmp_path, monkeypatch):
    # Simulate a dangling junction: exists() is False, lstat() reports st_reparse_tag != 0.
    dangling = tmp_path / "dangling"
    real_lstat = os.lstat

    def fake_lstat(path):
        if Path(path) == dangling:
            return SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_reparse_tag=0xA0000003)
        return real_lstat(path)

    monkeypatch.setattr(secureio.os, "lstat", fake_lstat)
    with pytest.raises(OSError) as exc_info:
        secureio._win_walk(tmp_path, dangling, create=False)
    assert exc_info.value.errno == errno.ELOOP


# ---------------------------------------------------------------------------
# 10. spawn.py, procgroup.py, procio.py
# ---------------------------------------------------------------------------


@pytest.mark.posix_only(reason="POSIX waitid WNOWAIT, killpg, and selector stdin pump")
def test_spawn_child_exited_uses_waitid_without_reaping():
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    try:
        deadline = time.monotonic() + 5.0
        while not spawn._child_exited(proc) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert spawn._child_exited(proc) is True
        if sys.platform.startswith("linux") and hasattr(os, "waitid"):
            assert proc.returncode is None
    finally:
        assert proc.wait(timeout=5) == 0


@pytest.mark.posix_only(reason="POSIX killpg fallback to direct child kill/reap")
def test_terminate_group_kills_live_direct_child_when_killpg_is_gone_or_denied(monkeypatch):
    for exc_factory, expected_orphan in (
        (lambda: ProcessLookupError(3, "ESRCH"), False),
        (lambda: PermissionError(1, "EPERM"), True),
    ):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        try:
            monkeypatch.setattr(
                os, "killpg", lambda _p, _s, f=exc_factory: (_ for _ in ()).throw(f())
            )
            assert procgroup._terminate_group(proc, proc.pid) is expected_orphan
            assert proc.poll() is not None
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


@pytest.mark.posix_only(reason="POSIX non-blocking stdin pump")
def test_pump_stdin_posix_exits_immediately_on_stop_event():
    # Child never reads stdin; large payload fills the pipe buffer and blocks writes.
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(10)"],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    stop = threading.Event()
    thread = threading.Thread(
        target=procio._pump_stdin_posix,
        args=(proc, "x" * (4 * 1024 * 1024), stop),
        daemon=True,
    )
    try:
        thread.start()
        time.sleep(0.1)
        started = time.monotonic()
        stop.set()
        thread.join(timeout=1.0)
        elapsed = time.monotonic() - started
        assert not thread.is_alive()
        assert elapsed < 0.8
    finally:
        proc.kill()
        proc.wait(timeout=5)


# ---------------------------------------------------------------------------
# 11. confinement.py, commands/runs.py, trust.py
# ---------------------------------------------------------------------------


def test_confinement_emits_explicit_downgrade_note_for_self_confining_friends(monkeypatch):
    monkeypatch.setattr("os.environ", {"PATH": "/usr/bin"})
    claude = adapters.Adapter(
        name="claude",
        binary="claude",
        base_argv=[],
        prompt_mode="stdin",
        prompt_flag="",
        readonly_argv=["--tools", "Read"],
        schema_flag="",
        model_flag="",
        internal_timeout_flag="",
        effort_kind="none",
        readonly=True,
        self_confines=True,
    )
    spec = adapters.FriendSpec(
        name="claude-ops-0",
        cli="claude",
        lens="ops",
        model=None,
        effort=None,
        scope="repo",
        timeout=30,
    )
    args = argparse.Namespace(pass_env=[], allow_unsandboxed_friend=False)
    downgrades: list[str] = []
    confinement.confinement_downgrades(args, [spec], {"claude": claude}, downgrades)
    assert any(
        "claude-ops-0" in note and "without an OS filesystem sandbox" in note for note in downgrades
    )


@pytest.mark.posix_only(reason="tests POSIX dir_fd removal, fchmod, and symlinked root")
def test_runs_hardening_root_resolve_staging_exclusion_fchmod_and_lock_no_trunc(tmp_path):
    real_root = tmp_path / "real-runs"
    real_root.mkdir()
    link_root = tmp_path / "link-runs"
    link_root.symlink_to(real_root, target_is_directory=True)
    assert runs._root(str(link_root)) == real_root.resolve()

    # Staging residue is excluded from inventory without warnings.
    (real_root / ".afriend-prune-deadbeef").mkdir()
    records, warnings = runs._inventory(real_root)
    assert records == []
    assert warnings == []

    # Nested 0o500 and 0o000 dirs inside a terminal run are removed cleanly.
    run_dir = real_root / "old-run"
    nested = run_dir / "deep" / "locked"
    nested.mkdir(parents=True)
    (run_dir / "run.json").write_text(
        json.dumps(
            {
                "lifecycle_state": "terminal",
                "mode": "report",
                "finished_at": "2000-01-01T00:00:00Z",
            }
        ),
        encoding="utf-8",
    )
    (nested / "file.txt").write_text("x", encoding="utf-8")
    nested.chmod(0o000)
    (run_dir / "deep").chmod(0o500)

    # Opening root lock must NOT truncate existing lock file content.
    root_lock = real_root / runs._ROOT_LOCK_NAME
    root_lock.write_text("sentinel-owner", encoding="utf-8")
    with runs._root_prune_lock(real_root) as locked:
        assert locked is True
    assert root_lock.read_text(encoding="utf-8") == "sentinel-owner"

    candidate = runs.prune_candidates(real_root, older_than_days=1)[0]
    assert runs._delete(real_root, candidate, older_than_days=1) is True
    assert not run_dir.exists()


def test_runs_windows_fallback_lists_and_prunes_without_enosys(tmp_path, monkeypatch):
    root = tmp_path / "runs"
    run_dir = root / "old-win-run"
    run_dir.mkdir(parents=True)
    (run_dir / "run.json").write_text(
        json.dumps(
            {
                "lifecycle_state": "terminal",
                "mode": "report",
                "finished_at": "2000-01-01T00:00:00Z",
            }
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(runs, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(secureio, "_WINDOWS", True)

    names, warnings = runs._directory_names(root)
    assert names == ["old-win-run"]
    assert warnings == []

    candidates = runs.prune_candidates(root, older_than_days=1)
    assert [c["id"] for c in candidates] == ["old-win-run"]
    assert runs._delete(root, candidates[0], older_than_days=1) is True
    assert not run_dir.exists()


@pytest.mark.parametrize(
    "raw",
    [
        "--dangerously-skip-permissions=true",
        "--full-auto",
        "--full-auto=true",
        "-sdanger-full-access",
        "-sworkspace-write",
        "-c sandbox_mode=danger-full-access",
        '-c sandbox_mode="workspace-write"',
        "--config=sandbox_mode=danger-full-access",
        "-csandbox_mode=workspace-write",
        "-c approval_policy=never",
        "--config approval_policy=on-failure",
        '-c profiles.dev.approval_policy="on-request"',
    ],
)
def test_trust_rejects_bypass_spellings_in_unsafe_extra_args_and_argv(raw):
    with pytest.raises(UsageError):
        trust.parse_unsafe_extra_args(raw, accepted=True)
    with pytest.raises(UsageError):
        trust.check_denied_values(["codex", *raw.split()])


def test_trust_still_permits_safe_config_and_sandbox_values():
    parsed = trust.parse_unsafe_extra_args(
        "-c model=gpt-5 -c sandbox_mode=read-only --config=approval_policy=untrusted -sread-only",
        accepted=True,
    )
    assert "-c" in parsed
    trust.check_denied_values(["codex", *parsed])
    assert trust.strip_outer_readonly_argv(["codex", "-sdanger-full-access", "exec"]) == [
        "codex",
        "exec",
    ]


@pytest.mark.posix_only(reason="chained symlinked binaries under bwrap are POSIX-specific")
def test_multi_hop_symlinked_binary_grants_intermediate_symlink_without_exposing_parent(
    monkeypatch, tmp_path
):
    fake_home = tmp_path / "home"
    local_bin = fake_home / ".local" / "bin"
    codex_dir = fake_home / ".codex"
    release_bin = codex_dir / "packages" / "standalone" / "releases" / "0.179.0" / "bin"
    local_bin.mkdir(parents=True)
    release_bin.mkdir(parents=True)
    secret = codex_dir / "auth.json"
    secret.write_text('{"token":"secret"}', encoding="utf-8")
    real_bin = release_bin / "codex"
    real_bin.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    real_bin.chmod(0o755)
    current = codex_dir / "packages" / "standalone" / "current"
    current.symlink_to(codex_dir / "packages" / "standalone" / "releases" / "0.179.0")
    shim = local_bin / "codex"
    shim.symlink_to(current / "bin" / "codex")

    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setattr(sandbox.execresolve, "safe_which", lambda _name: str(shim))

    workdir = tmp_path / "work"
    workdir.mkdir()
    policy = sandbox.policy_for(workdir, "codex", adapter_read=(), adapter_write=())
    assert current in policy.read_paths
    assert codex_dir not in policy.read_paths
    assert fake_home not in policy.read_paths

    if sandbox.detect() == sandbox.BWRAP:
        argv = sandbox.wrap([str(shim)], sandbox.BWRAP, policy, tmp_path / "p.sb")
        proc = subprocess.run(argv, capture_output=True, text=True, check=False)
        assert proc.returncode == 0, proc.stderr
        assert proc.stdout.strip() == "ok"
        probe = sandbox.wrap(
            ["/bin/sh", "-c", f"test ! -e {secret}"], sandbox.BWRAP, policy, tmp_path / "p2.sb"
        )
        assert subprocess.run(probe, check=False).returncode == 0
