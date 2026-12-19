from __future__ import annotations

import re

from afriend.commands.plan import _code as plan_code
from afriend.reviewmarkdown import code_span, safe_cell, safe_text, truncate

ZWJ = "\u200d"


def test_mentions_and_refs_are_neutralised() -> None:
    out = safe_text("ping @alice and @org/team, see #12 and !34")
    assert f"@{ZWJ}alice" in out
    assert f"@{ZWJ}org" in out
    assert f"#{ZWJ}12" in out
    assert f"!{ZWJ}34" in out
    assert not re.search(r"@\w|[#!]\d", out)


def test_neutralisation_at_string_and_line_start() -> None:
    out = safe_text("@root\n#7\n!9")
    assert not re.search(r"@\w|[#!]\d", out)
    assert out.startswith(f"@{ZWJ}root")


def test_non_mention_characters_are_left_alone() -> None:
    assert safe_text("a @ b # c ! d") == "a @ b # c ! d"
    assert safe_text("wow! 100%") == "wow! 100%"


def test_html_is_escaped() -> None:
    out = safe_text("<script>x</script> <!-- c --> <details>")
    assert "&lt;script&gt;" in out
    assert "<" not in out
    assert ">" not in out


def test_images_and_autolinks_disabled() -> None:
    out = safe_text("![x](http://e/i.png) http://e.com")
    assert "![" not in out
    assert "`http://e/i.png`" in out
    assert "`http://e.com`" in out


def test_links_are_disabled() -> None:
    out = safe_text("[click](http://evil.example/x) and [ref]: http://e.com")
    assert not re.search(r"(?<!\\)\[", out)
    assert "`http://evil.example/x`" in out


def test_backslash_cannot_unescape_a_bracket() -> None:
    assert safe_text("\\![x](y) \\[a](b)") == "\\\\!\\[x](y) \\\\\\[a](b)"


def test_url_in_parentheses_and_trailing_punctuation() -> None:
    assert safe_text("see (http://e.com/a).") == "see (`http://e.com/a`)."
    assert safe_text("www.e.com/x, ok") == "`www.e.com/x`, ok"


def test_url_with_backtick_cannot_break_out() -> None:
    out = safe_text("http://e.com/`<img>`")
    assert out == "`http://e.com/'`&lt;img&gt;\\`"


def test_stray_backticks_are_escaped() -> None:
    assert safe_text("a `b` c") == "a \\`b\\` c"


def test_cell_escapes_pipes_and_newlines() -> None:
    assert safe_cell("a|b\nc") == "a\\|b c"
    assert safe_cell("a\r\nb\rc") == "a b c"


def test_cell_pipe_after_backslash_stays_escaped() -> None:
    assert safe_cell("a\\|b") == "a\\\\\\|b"


def test_cell_still_neutralises_text() -> None:
    out = safe_cell("@bob <b>|</b>")
    assert f"@{ZWJ}bob" in out
    assert "<" not in out
    assert "\\|" in out


def test_code_span_matches_plan_command() -> None:
    assert code_span("a`b\nc") == "`a'b c`"
    assert plan_code("a`b\nc") == code_span("a`b\nc")
    assert code_span("a\rb") == "`a b`"


def test_truncate() -> None:
    note = " [truncated]"
    out = truncate("x" * 5000, 4000, note)
    assert len(out) <= 4000 + len(note)
    assert out.endswith(note)
    assert truncate("short", 4000, note) == "short"
    assert truncate("x" * 4000, 4000, note) == "x" * 4000


def test_autolink_after_emphasis_characters_is_wrapped() -> None:
    assert safe_text("_http://e.com") == "_`http://e.com`"
    assert safe_text("__www.evil.com") == "__`www.evil.com`"
    assert safe_text("*http://e.com*") == "*`http://e.com`*"
    assert safe_text("~http://e.com~") == "~`http://e.com`~"
    assert safe_text("(http://e.com)") == "(`http://e.com`)"


def test_url_inside_a_word_or_path_is_not_a_second_url() -> None:
    assert safe_text("xhttp://e.com") == "xhttp://e.com"


def test_gitlab_quick_actions_are_neutralised() -> None:
    out = safe_text("a\n/close\n  /assign @x\n\t/merge\r/approve")
    for line in re.split(r"[\r\n]", out):
        assert not line.strip().startswith("/")
    assert safe_text("/close").startswith(ZWJ)
    assert safe_text("  /label ~bug") == f"  {ZWJ}/label ~{ZWJ}bug"


def test_slash_inside_a_line_is_left_alone() -> None:
    assert safe_text("see src/a/b.py and /etc/hosts") == "see src/a/b.py and /etc/hosts"
    assert safe_text("http://e.com /close") == "`http://e.com` /close"


def test_gitlab_references_are_neutralised() -> None:
    assert safe_text("~bug") == f"~{ZWJ}bug"
    assert safe_text('~"needs review"') == f'~{ZWJ}"needs review"'
    assert safe_text("%m1") == f"%{ZWJ}m1"
    assert safe_text('%"v 1"') == f'%{ZWJ}"v 1"'
    assert safe_text("&5") == f"&{ZWJ}5"


def test_html_entities_from_escaping_are_untouched() -> None:
    assert safe_text("<b>") == "&lt;b&gt;"
    assert safe_text("a % b ~ c & d ~~ ~") == "a % b ~ c & d ~~ ~"
