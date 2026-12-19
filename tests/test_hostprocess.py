"""Kimi Code is found as the host from the process chain.

Kimi Code exports no environment marker to the commands its agent runs, but
it names its process `kimi-code`. detect_host falls back to the parent chain
only after every marker and never over `--host-provider`.
"""

import os
from pathlib import Path
import subprocess
import sys

import pytest

from afriend import hostprocess, readiness
from afriend.hostprocess import ProcessInfo


def _chain(*rows: tuple[str, str]) -> list[ProcessInfo]:
    return [ProcessInfo(100 + i, 101 + i, name, command) for i, (name, command) in enumerate(rows)]


def test_kimi_is_found_by_its_process_title():
    chain = _chain(("bash", "/bin/bash -c afriend run spec.md"), ("kimi-code", "kimi-code"))
    assert hostprocess.detect(iter(chain)) == "kimi"


def test_an_unrenamed_kimi_is_found_by_its_package_path():
    node = "node /home/u/.local/lib/node_modules/@moonshot-ai/kimi-code/dist/main.mjs"
    assert hostprocess.detect(iter(_chain(("node", node)))) == "kimi"


def test_other_ancestors_are_not_hosts():
    chain = _chain(("zsh", "-zsh"), ("node", "node /usr/lib/server.js"), ("claude", "claude"))
    assert hostprocess.detect(iter(chain)) is None


def _fake_proc(root: Path, pid: int, ppid: int, comm: str, argv: list[str]) -> None:
    entry = root / str(pid)
    entry.mkdir(parents=True)
    (entry / "stat").write_text(f"{pid} ({comm}) S {ppid} 1 1 0 -1\n")
    (entry / "cmdline").write_bytes(b"\0".join(arg.encode() for arg in argv) + b"\0")


def test_the_linux_walk_reads_proc_and_stops_at_init(tmp_path):
    _fake_proc(tmp_path, 30, 20, "sh", ["/bin/sh", "-c", "afriend run x"])
    _fake_proc(tmp_path, 20, 10, "kimi-code", ["kimi-code"])
    _fake_proc(tmp_path, 10, 1, "odd) name (", ["login"])
    walk = list(hostprocess.ancestors(30, lambda pid: hostprocess._linux_info(pid, tmp_path)))
    assert [(p.pid, p.name) for p in walk] == [(30, "sh"), (20, "kimi-code"), (10, "odd) name (")]
    assert walk[0].command == "/bin/sh -c afriend run x"


def test_the_walk_stops_on_a_cycle_or_a_vanished_process(tmp_path):
    _fake_proc(tmp_path, 5, 6, "a", ["a"])
    _fake_proc(tmp_path, 6, 5, "b", ["b"])
    walk = list(hostprocess.ancestors(5, lambda pid: hostprocess._linux_info(pid, tmp_path)))
    assert [p.pid for p in walk] == [5, 6]
    assert list(hostprocess.ancestors(77, lambda pid: hostprocess._linux_info(pid, tmp_path))) == []


def test_ps_output_is_parsed_on_macos(monkeypatch):
    monkeypatch.setattr(hostprocess.execresolve, "safe_which", lambda _name: "/bin/ps")

    def run(argv, **_kwargs):
        field = argv[2]
        out = "  42 /usr/local/bin/kimi-code\n" if field == "ppid=" else "kimi-code --prompt x\n"
        return subprocess.CompletedProcess(argv, 0, out, "")

    monkeypatch.setattr(hostprocess.subprocess, "run", run)
    info = hostprocess._ps_info(7)
    assert info == ProcessInfo(7, 42, "/usr/local/bin/kimi-code", "kimi-code --prompt x")
    assert hostprocess.detect(iter([info])) == "kimi"


def test_windows_has_no_ancestry(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    assert list(hostprocess.ancestors()) == []


def test_detect_host_uses_the_chain_only_after_every_marker():
    def kimi() -> str:
        return "kimi"

    assert readiness.detect_host({}, ancestry=kimi) == "kimi"
    assert readiness.detect_host({"CODEX_THREAD_ID": "t"}, ancestry=kimi) == "codex"
    # An explicit --host-provider is never overridden.
    assert readiness.detect_host({}, host_provider="pi", ancestry=kimi) == "pi"


def test_a_mapping_other_than_the_live_environment_ignores_the_chain(monkeypatch):
    monkeypatch.setattr(hostprocess, "detect", lambda: "kimi")
    assert readiness.detect_host({}) is None
    for marker in readiness.HOST_ENV_MARKERS:
        monkeypatch.delenv(marker, raising=False)
    assert readiness.detect_host(os.environ) == "kimi"


@pytest.mark.posix_only(reason="ancestry is read from /proc or ps; Windows has none")
@pytest.mark.process
def test_the_real_chain_of_this_process_is_readable():
    walk = list(hostprocess.ancestors())
    assert walk and walk[0].pid == os.getppid()
