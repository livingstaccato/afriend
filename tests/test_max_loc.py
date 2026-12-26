"""Contract tests for the repository SLOC and function-ratchet gate."""

from __future__ import annotations

import importlib.util
from pathlib import Path


def load_check_max_loc():
    path = Path(__file__).resolve().parents[1] / "scripts" / "check_max_loc.py"
    spec = importlib.util.spec_from_file_location("check_max_loc", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_caps_and_exempt_directories():
    module = load_check_max_loc()
    assert module.MAX_FILE_SLOC == 1111
    assert module.MAX_FUNC_LINES == 150
    assert module.DIRS == ["src", "scripts", "ci"]
    assert "tests" not in module.DIRS
    assert module.FUNC_DIRS == ["src"]
    assert module.FILE_SLOC_ALLOWLIST == {}
    assert module.FUNCTION_LINE_ALLOWLIST == {}


def test_sloc_excludes_comments_docstrings_and_blank_lines(tmp_path):
    module = load_check_max_loc()
    sample = tmp_path / "sample.py"
    sample.write_text(
        '"""Module docstring.\n'
        "\n"
        "Spans multiple lines.\n"
        '"""\n'
        "\n"
        "# Full-line comment\n"
        "\n"
        "class Box:\n"
        '    """Class docstring."""\n'
        "\n"
        "    def run(self):\n"
        '        """Function docstring\n'
        "        spanning two lines.\n"
        '        """\n'
        "        # Comment inside body\n"
        "        value = 1  # Trailing comment still counts as code\n"
        '        text = """\n'
        "        not a docstring\n"
        '        """\n'
        "        return value, text\n",
        encoding="utf-8",
    )
    # Counted code lines: class Box, def run, value = 1, 3 lines of text, return = 7 SLOC.
    assert module.count_sloc(sample) == 7


def test_single_line_docstring_on_def_line_still_counts_def(tmp_path):
    module = load_check_max_loc()
    sample = tmp_path / "inline.py"
    sample.write_text('def noop(): "inline doc"\n', encoding="utf-8")
    assert module.count_sloc(sample) == 1


def test_file_sloc_boundary_and_tests_exemption(tmp_path):
    module = load_check_max_loc()
    src_dir = tmp_path / "src"
    tests_dir = tmp_path / "tests"
    src_dir.mkdir()
    tests_dir.mkdir()

    allowed = src_dir / "allowed.py"
    rejected = src_dir / "rejected.py"
    huge_test = tests_dir / "test_huge.py"

    allowed.write_text("# comment\n\n" + "x = 1\n" * 1111, encoding="utf-8")
    rejected.write_text("x = 1\n" * 1112, encoding="utf-8")
    huge_test.write_text("x = 1\n" * 2000, encoding="utf-8")

    dirs = [tmp_path / name for name in module.DIRS]
    violations = module.find_file_violations(dirs, allowlist={}, root=tmp_path)
    assert violations == [("src/rejected.py", 1112, 1111)]


def test_new_oversized_function_fails_at_151_sloc(tmp_path):
    module = load_check_max_loc()
    src_dir = tmp_path / "src"
    src_dir.mkdir()

    ok_file = src_dir / "ok.py"
    bad_file = src_dir / "bad.py"
    # 1 line for `def` + 149 body lines = 150 SLOC (allowed), plus comments/docstrings.
    ok_file.write_text(
        'def fits():\n    """Docstring."""\n    # Comment\n' + "    x = 1\n" * 149,
        encoding="utf-8",
    )
    # 1 line for `def` + 150 body lines = 151 SLOC (rejected).
    bad_file.write_text(
        "def too_big():\n" + "    x = 1\n" * 150,
        encoding="utf-8",
    )

    violations = module.find_function_violations([src_dir], allowlist={}, root=tmp_path)
    assert violations == [("src/bad.py", "too_big", 151, 150)]


def test_allowlisted_function_cannot_grow_and_may_shrink(tmp_path):
    module = load_check_max_loc()
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    target = src_dir / "legacy.py"
    allowlist = {("src/legacy.py", "legacy_fn"): 160}

    # Shrinking below the allowlisted ceiling passes.
    target.write_text("def legacy_fn():\n" + "    x = 1\n" * 155, encoding="utf-8")
    assert module.find_function_violations([src_dir], allowlist=allowlist, root=tmp_path) == []

    # At the exact allowlisted ceiling passes.
    target.write_text("def legacy_fn():\n" + "    x = 1\n" * 159, encoding="utf-8")
    assert module.find_function_violations([src_dir], allowlist=allowlist, root=tmp_path) == []

    # Growing past the allowlisted ceiling fails.
    target.write_text("def legacy_fn():\n" + "    x = 1\n" * 160, encoding="utf-8")
    assert module.find_function_violations([src_dir], allowlist=allowlist, root=tmp_path) == [
        ("src/legacy.py", "legacy_fn", 161, 160)
    ]
