"""Terminal contracts for local chat, including hostile peer content."""

import io
import json
from pathlib import Path
import re

from chat_support import address
import pytest

from afriend.cli import main


def test_chat_help_shows_how_to_start(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["chat", "--help"])
    out = capsys.readouterr().out
    assert exc.value.code == 0
    assert "afriend chat join --name" in out
    assert "afriend chat send --to @codex" in out
    assert "manual" in out


def test_chat_help_groups_every_operation_by_workflow(capsys):
    from afriend import cliargs

    parser = cliargs.build_parser()
    top_sub = next(
        action
        for action in parser._actions
        if isinstance(action, cliargs.argparse._SubParsersAction)
    )
    chat_parser = top_sub.choices["chat"]
    chat_sub = next(
        action
        for action in chat_parser._actions
        if isinstance(action, cliargs.argparse._SubParsersAction)
    )

    with pytest.raises(SystemExit) as exc:
        main(["chat", "--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out

    assert "Operations by workflow:" in out
    overview = out.split("Operations by workflow:", 1)[1].split("\n\n", 1)[0]
    for heading in ("Setup:", "Messaging:", "Task handoffs:", "Peer review:"):
        assert heading in overview
    for operation_name in chat_sub.choices:
        assert re.search(rf"\b{re.escape(operation_name)}\b", overview), operation_name


@pytest.mark.parametrize(
    "source", [["--stdin", "SECRET"], ["--file", "PATH", "SECRET"], ["SECRET", "EXTRA"]]
)
def test_bad_sources_are_usage_errors_and_never_quoted(capsys, source):
    with pytest.raises(SystemExit) as exc:
        main(["chat", "send", "--session", "id", "--to", "peer", *source])
    assert exc.value.code == 2
    assert "SECRET" not in capsys.readouterr().err


@pytest.fixture
def pair(tmp_path, monkeypatch):
    from chat_support import local

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    call = local(tmp_path)
    return [
        call("join", room="demo", name=name, harness=name, now=2_000_000_000)["session"]
        for name in ("codex", "claude")
    ]


def _json(capsys, *args, exit_code=0):
    assert main(["chat", *args, "--json"]) == exit_code
    result = capsys.readouterr()
    assert result.err == ""
    return json.loads(result.out)["error" if exit_code else "data"]


def test_plain_and_tty_views_of_sensitive_multiline_text(pair, capsys, monkeypatch):
    sender, reader = pair
    body = "First\n\n  indented \x1b[2J\r\x07\u202e\x9b"
    event = _json(capsys, "send", "--session", sender, "--to", "claude", body)
    assert event["body"] == body
    inbox = ["chat", "inbox", "--session", reader]
    assert main(inbox) == 0
    plain = capsys.readouterr().out
    assert plain.count(event["message"]) == 1
    assert "codex → claude" in plain
    assert "│ First\n  │ \n  │   indented " in plain
    assert r"\x1b[2J\r\x07\u202e\x9b" in plain
    assert all(c.isprintable() or c == "\n" for c in plain)

    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.delenv("NO_COLOR", raising=False)
    for color in (True, False):
        tty = io.StringIO()
        monkeypatch.setattr(tty, "isatty", lambda: True)
        monkeypatch.setattr("sys.stdout", tty)
        if not color:
            monkeypatch.setenv("NO_COLOR", "1")
        assert main(inbox) == 0
        text = tty.getvalue()
        assert ("\x1b[" in text) == color
        assert re.sub(r"\x1b\[\d+(?:;\d+)*m", "", text) == plain


def test_send_exact_file_and_bound_stdin(pair, tmp_path, capsys, monkeypatch):
    sender, reader = pair
    path = tmp_path / "draft"
    raw = b"\xce\xbb\r\n" * 4096
    path.write_bytes(raw)
    send = ("send", "--session", sender, "--to", address(tmp_path, reader))
    assert _json(capsys, *send, "--file", str(path))["body"].encode() == raw
    path.write_bytes(raw + b"x")
    assert _json(capsys, *send, "--file", str(path), exit_code=1)["code"] == "too_large"
    for content, code in ((raw * 3, "too_large"), (b"secret\xff", "invalid_utf8")):
        stdin = io.TextIOWrapper(io.BytesIO(content))
        monkeypatch.setattr("sys.stdin", stdin)
        failure = _json(capsys, *send, "--stdin", exit_code=1)
        assert failure["code"] == code
        assert "secret" not in failure["message"]
        assert stdin.buffer.tell() <= len(raw) + 1
    inbox = _json(capsys, "inbox", "--session", reader)
    assert len(inbox["items"]) == 1


@pytest.mark.posix_only(reason="unprivileged symlinks are not portable on Windows")
def test_input_paths_must_be_regular_without_linked_ancestors(pair, tmp_path, capsys):
    sender, reader = pair
    source = tmp_path / "draft"
    source.write_text("secret")
    link = tmp_path / "link"
    link.symlink_to(source)
    directory = tmp_path / "directory"
    directory.symlink_to(tmp_path, target_is_directory=True)
    for target in (tmp_path, link, directory / "draft"):
        result = _json(
            capsys,
            "send",
            "--session",
            sender,
            "--to",
            address(tmp_path, reader),
            "--file",
            str(target),
            exit_code=1,
        )
        assert result["code"] == "unreadable_file"
    assert _json(capsys, "inbox", "--session", reader)["items"] == []


def _system_link() -> "tuple[str, str] | None":
    """A link only root can place, as (its spelling, where it leads)."""
    import os

    for name in ("/var", "/tmp", "/bin"):
        if Path(name).is_symlink():
            return name, os.path.realpath(name)
    return None


@pytest.mark.posix_only(reason="the rule reads POSIX ownership")
def test_an_input_path_may_cross_a_link_only_root_could_place(pair, tmp_path, capsys):
    from afriend.commands.chat import _system_spelling

    found = _system_link()
    if found is None:
        pytest.skip("this system reaches no top-level directory through a link")
    spelled, real = found
    assert _system_spelling(Path(spelled) / "afriend-absent" / "x") == (
        Path(real) / "afriend-absent" / "x"
    )
    # macOS keeps its temp directory under /var, so the same file has a
    # spelling through that link. Elsewhere the rule above is the whole check.
    if not str(tmp_path).startswith(real + "/"):
        return
    sender, reader = pair
    source = tmp_path / "draft"
    source.write_text("through the system link")
    through = spelled + str(source)[len(real) :]
    sent = _json(
        capsys, "send", "--session", sender, "--to", address(tmp_path, reader), "--file", through
    )
    assert sent["body"] == "through the system link"


@pytest.mark.posix_only(reason="unprivileged symlinks are not portable on Windows")
def test_a_link_a_user_could_place_is_never_followed_for_input(tmp_path):
    from afriend.commands.chat import _system_spelling

    (tmp_path / "real").mkdir()
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "real", target_is_directory=True)
    assert _system_spelling(link / "draft") == link / "draft"


@pytest.mark.parametrize("width", [48, 80])
def test_peer_layout_keeps_full_ids_and_avoids_duplicate_names(
    pair, tmp_path, capsys, monkeypatch, width
):
    sender, reader = pair
    monkeypatch.setenv("COLUMNS", str(width))
    assert main(["chat", "peers", "--session", reader]) == 0
    view = capsys.readouterr().out
    assert view.count("codex") == 1
    assert address(tmp_path, sender) in view and address(tmp_path, reader) not in view
    assert sender not in view
    assert "manual" in view
    assert all(len(line) <= width for line in view.splitlines())


def test_no_answer_means_no_coverage(pair, tmp_path, capsys):
    sender, _ = pair
    path = tmp_path / "review"
    path.write_text("proposal")
    result = _json(capsys, "review", "--session", sender, str(path), "--peer", "claude:ops")
    assert main(["chat", "result", "--session", sender, result["group"]]) == 0
    view = capsys.readouterr().out
    assert "Advisory" in view and "0/1 answered" in view
    assert "No answers" in view and "no findings" not in view
    assert result["requests"][0] in view


def test_usage_errors_hide_extra_text_even_with_global_flags(capsys):
    for argv in (
        ["--json", "chat", "send", "--session", "id", "--to", "peer", "EXTRA", "SECRET"],
        ["chat", "offer", "--session", "id", "--to", "peer", "--deadline", "SECRET"],
    ):
        with pytest.raises(SystemExit) as exc:
            main(argv)
        assert exc.value.code == 2
        assert "SECRET" not in capsys.readouterr().err


def test_truncated_preview_and_ascii_fallback(pair, tmp_path, capsys, monkeypatch):
    sender, reader = pair
    event = _json(
        capsys, "send", "--session", sender, "--to", address(tmp_path, reader), "λ\n" * 300
    )
    raw = io.BytesIO()
    out = io.TextIOWrapper(raw, encoding="ascii", write_through=True)
    monkeypatch.setattr("sys.stdout", out)
    assert main(["chat", "inbox", "--session", reader]) == 0
    view = raw.getvalue().decode("ascii")
    assert "codex -> claude" in view
    assert "| " in view and "preview limited" in view and "--json" in view
    assert event["message"] in view


def test_partial_replies_and_task_wait_show_unfinished_work(pair, tmp_path, capsys):
    sender, reader = pair
    sent = _json(
        capsys, "send", "--session", sender, "--to", address(tmp_path, reader), "How are the tests?"
    )
    wait = ["chat", "wait", "--session", sender, "--timeout", "0"]
    assert main([*wait, "--thread", sent["thread"]]) == 0
    text = capsys.readouterr().out
    assert "Wait timed out" in text and "Pending" in text and "claude" in text
    task = _json(
        capsys, "offer", "--session", sender, "--to", address(tmp_path, reader), "Run the suite"
    )
    assert main([*wait, "--request", task["request"]]) == 0
    text = capsys.readouterr().out
    assert "remains open" in text and task["request"] in text and "pending" in text
