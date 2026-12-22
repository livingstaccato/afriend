"""Issue #12: a prompt over the OS's single-argument cap is refused, not sent.

`argv_size_warning` only ever produced a downgrade, so kimi -- the shipped
adapter that still passes its prompt as one argv element -- was dispatched
with a prompt that fails before kimi starts, and again in every later round.
The hard limit is a property of the platform: Linux's MAX_ARG_STRLEN for one
element, the whole command line on Windows, and the whole of ARG_MAX on other
POSIX systems (macOS has no per-element cap).
"""

import errno
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

from afriend import dispatch, spawn
from afriend.adapters import load_adapters
from afriend.dispatch import LINUX_MAX_ARG_STRLEN, argv_size_refusal
from afriend.failures import RepeatTracker
from afriend.normalize import NormalizeResult
from afriend.paths import ADAPTER_DIR


def _platform(monkeypatch, name: str, arg_max: int = 1_048_576) -> None:
    fake_os = SimpleNamespace(sysconf=lambda key: arg_max)
    monkeypatch.setattr(dispatch, "sys", SimpleNamespace(platform=name))
    monkeypatch.setattr(dispatch, "os", fake_os, raising=True)


@pytest.fixture
def kimi():
    return load_adapters(ADAPTER_DIR)["kimi"]


def test_linux_refuses_a_kimi_prompt_over_max_arg_strlen(monkeypatch, kimi):
    _platform(monkeypatch, "linux")
    note = argv_size_refusal("kimi-assumptions-0", kimi, "x" * 201_382)

    assert note is not None
    # The size, the cap and the way out, as the issue asks.
    assert "201382 bytes" in note
    assert str(LINUX_MAX_ARG_STRLEN) in note
    assert "E2BIG" in note
    assert "smaller artifact" in note
    assert "stdin" in note


def test_linux_counts_the_terminating_nul(monkeypatch, kimi):
    """MAX_ARG_STRLEN includes the NUL: 131071 bytes fit, 131072 do not."""
    _platform(monkeypatch, "linux")
    assert argv_size_refusal("kimi-a-0", kimi, "x" * (LINUX_MAX_ARG_STRLEN - 1)) is None
    assert argv_size_refusal("kimi-a-0", kimi, "x" * LINUX_MAX_ARG_STRLEN) is not None


def test_linux_measures_utf8_bytes_not_characters(monkeypatch, kimi):
    _platform(monkeypatch, "linux")
    # 50,000 three-byte characters: 150,000 bytes.
    assert argv_size_refusal("kimi-a-0", kimi, "\u20ac" * 50_000) is not None


def test_macos_has_no_per_element_cap_so_only_arg_max_refuses(monkeypatch, kimi):
    _platform(monkeypatch, "darwin", arg_max=1_048_576)
    assert argv_size_refusal("kimi-a-0", kimi, "x" * 201_382) is None
    note = argv_size_refusal("kimi-a-0", kimi, "x" * 1_048_576)
    assert note is not None
    assert "ARG_MAX" in note


def test_windows_refuses_a_prompt_that_cannot_fit_the_command_line(monkeypatch, kimi):
    _platform(monkeypatch, "win32")
    assert argv_size_refusal("kimi-a-0", kimi, "x" * 30_000) is None
    note = argv_size_refusal("kimi-a-0", kimi, "x" * 40_000)
    assert note is not None
    assert "32767" in note


def test_a_stdin_adapter_is_never_refused(monkeypatch):
    _platform(monkeypatch, "linux")
    pi = load_adapters(ADAPTER_DIR)["pi"]
    assert argv_size_refusal("pi-a-0", pi, "x" * 2_000_000) is None


@pytest.mark.posix_only(reason="exercises the POSIX kernel's E2BIG from execve")
def test_a_real_e2big_launch_is_marked_deterministic(tmp_path):
    """2 MiB in one element exceeds Linux's per-element cap and macOS's
    ARG_MAX alike, so the kernel refuses the exec on both."""
    result = spawn.run_process(["/bin/echo", "x" * (2 * 1024 * 1024)], None, 30, tmp_path)

    assert result.failure_reason is not None
    assert "Argument list too long" in result.failure_reason
    assert result.deterministic == spawn.DETERMINISTIC_ARGV_LIMIT


def test_an_oserror_that_is_not_e2big_is_not_deterministic(monkeypatch, tmp_path):
    def refuse(*_args, **_kwargs):
        raise OSError(errno.ENOEXEC, "Exec format error")

    monkeypatch.setattr(spawn.subprocess, "Popen", refuse)
    result = spawn.run_process([sys.executable, "-c", "pass"], None, 30, tmp_path)

    assert result.failure_reason is not None
    assert result.deterministic is None


def _failed(reason: str, deterministic: str | None) -> spawn.SpawnResult:
    return spawn.SpawnResult(
        argv=["kimi"],
        exit_code=None,
        stdout="",
        stderr="",
        duration_s=0.0,
        timed_out=False,
        result=NormalizeResult(None, [reason], False),
        failure_reason=reason,
        orphans_suspected=False,
        deterministic=deterministic,
    )


def test_one_deterministic_failure_disables_a_friend_at_once():
    """The safety net: E2BIG in round N means no judging prompt in N+1."""
    tracker = RepeatTracker()
    tracker.record("kimi-a-0", _failed("failed to start bwrap: E2BIG", "argv-limit"))

    assert tracker.is_disabled("kimi-a-0")
    note = tracker.note("kimi-a-0")
    assert "failed identically" not in note
    assert "deterministic" in note
    assert "larger" in note


def test_a_deterministic_disable_survives_resume():
    tracker = RepeatTracker()
    tracker.record("kimi-a-0", _failed("E2BIG", "argv-limit"))
    restored = RepeatTracker.restore(tracker.snapshot())

    assert restored.is_disabled("kimi-a-0")
    assert "deterministic" in restored.note("kimi-a-0")


def test_an_ordinary_failure_still_needs_two_rounds():
    tracker = RepeatTracker()
    tracker.record("kimi-a-0", _failed("exit 1", None))
    assert not tracker.is_disabled("kimi-a-0")
    tracker.record("kimi-a-0", _failed("exit 1", None))
    assert "failed identically 2 rounds" in tracker.note("kimi-a-0")


def test_the_kimi_adapter_note_no_longer_says_it_only_warns():
    text = (Path(ADAPTER_DIR) / "kimi.toml").read_text()
    assert "argv_size_refusal" in text
