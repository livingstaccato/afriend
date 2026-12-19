#!/usr/bin/env python3
"""Enforce the per-file SLOC cap and ratcheted per-function SLOC cap.

SLOC (source lines of code) counts physical lines containing at least one
non-comment, non-whitespace, non-docstring Python token (parsed via ``ast``
and ``tokenize``). Module, class, and function docstrings are excluded, while
ordinary string literals and lines with trailing comments are counted.

Files under ``src/``, ``scripts/``, and ``ci/`` are capped at ``MAX_FILE_SLOC``
(``tests/`` is exempt). Functions under ``src/`` are capped at
``MAX_FUNC_LINES`` SLOC; legacy functions that predate this cap are listed in
``FUNCTION_LINE_ALLOWLIST`` with their recorded SLOC ceilings so they may only
shrink, never grow.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Mapping
import io
from pathlib import Path
import sys
import tokenize

MAX_FILE_SLOC = 650
MAX_FUNC_LINES = 150
DIRS = ["src", "scripts", "ci"]
FUNC_DIRS = ["src"]

# Legacy files exceeding MAX_FILE_SLOC when the SLOC gate was introduced.
# Entries may only shrink (or be removed once <= MAX_FILE_SLOC).
FILE_SLOC_ALLOWLIST: dict[str, int] = {
    "src/afriend/reviewcontext.py": 655,
}

# Legacy functions in src/ exceeding MAX_FUNC_LINES SLOC when the ratchet was
# introduced. Entries may only shrink (or be removed once <= MAX_FUNC_LINES).
FUNCTION_LINE_ALLOWLIST: dict[tuple[str, str], int] = {
    ("src/afriend/adapters.py", "load_adapters"): 205,
    ("src/afriend/cliargs.py", "build_parser"): 366,
    ("src/afriend/commands/critique.py", "run_critique"): 173,
    ("src/afriend/commands/crossexam.py", "run_rounds"): 409,
    ("src/afriend/commands/friends.py", "resolve_friends"): 230,
    ("src/afriend/commands/init.py", "_cmd_guided_init"): 194,
    ("src/afriend/commands/resume.py", "resume_round_one"): 241,
    ("src/afriend/commands/run.py", "cmd_run"): 547,
    ("src/afriend/dispatch.py", "_dispatch"): 187,
    ("src/afriend/readiness.py", "assess_all"): 166,
    ("src/afriend/report.py", "render"): 201,
    ("src/afriend/rounds.py", "dispatch_round"): 217,
    ("src/afriend/spawn.py", "run_process"): 279,
}

_NON_CODE_TOKENS = frozenset(
    {
        tokenize.NL,
        tokenize.NEWLINE,
        tokenize.INDENT,
        tokenize.DEDENT,
        tokenize.COMMENT,
        tokenize.ENDMARKER,
        tokenize.ENCODING,
    }
)


def _docstring_spans(tree: ast.AST) -> list[tuple[tuple[int, int], tuple[int, int]]]:
    """Return ((start_line, start_col), (end_line, end_col)) spans for docstrings."""
    spans: list[tuple[tuple[int, int], tuple[int, int]]] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if not node.body:
                continue
            first = node.body[0]
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                end_lineno = first.end_lineno if first.end_lineno is not None else first.lineno
                end_col = (
                    first.end_col_offset if first.end_col_offset is not None else first.col_offset
                )
                spans.append(((first.lineno, first.col_offset), (end_lineno, end_col)))
    return spans


def code_lines(source: str, tree: ast.AST | None = None) -> set[int]:
    """Return 1-based line numbers in ``source`` that contain executable code."""
    parsed = ast.parse(source) if tree is None else tree
    doc_spans = _docstring_spans(parsed)
    lines: set[int] = set()
    for token in tokenize.generate_tokens(io.StringIO(source).readline):
        if token.type in _NON_CODE_TOKENS:
            continue
        if token.type == tokenize.STRING and any(
            start <= token.start and token.end <= end for start, end in doc_spans
        ):
            continue
        lines.update(range(token.start[0], token.end[0] + 1))
    return lines


def count_sloc(path: Path) -> int:
    """Return the SLOC count of a UTF-8 Python source file."""
    return len(code_lines(path.read_text(encoding="utf-8")))


def _normalize_key(path: Path, root: Path | None = None) -> str:
    if root is not None:
        try:
            return path.relative_to(root).as_posix()
        except ValueError:
            pass
    return path.as_posix()


def _iter_functions(
    node: ast.AST,
    prefix: str = "",
) -> Iterable[tuple[str, ast.FunctionDef | ast.AsyncFunctionDef]]:
    for child in ast.iter_child_nodes(node):
        if isinstance(child, ast.ClassDef):
            yield from _iter_functions(child, f"{prefix}{child.name}.")
        elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
            qname = f"{prefix}{child.name}"
            yield qname, child
            yield from _iter_functions(child, f"{qname}.")


def find_file_violations(
    directories: Iterable[Path],
    *,
    max_sloc: int = MAX_FILE_SLOC,
    allowlist: Mapping[str, int] = FILE_SLOC_ALLOWLIST,
    root: Path | None = None,
) -> list[tuple[str, int, int]]:
    """Return sorted (path, sloc, limit) tuples for files exceeding their SLOC cap."""
    violations: list[tuple[str, int, int]] = []
    for directory in directories:
        if not directory.exists():
            continue
        for path in directory.rglob("*.py"):
            key = _normalize_key(path, root)
            sloc = count_sloc(path)
            limit = allowlist.get(key, max_sloc)
            if sloc > limit:
                violations.append((key, sloc, limit))
    return sorted(violations)


def find_function_violations(
    directories: Iterable[Path],
    *,
    max_lines: int = MAX_FUNC_LINES,
    allowlist: Mapping[tuple[str, str], int] = FUNCTION_LINE_ALLOWLIST,
    root: Path | None = None,
) -> list[tuple[str, str, int, int]]:
    """Return sorted (path, func, sloc, limit) tuples for oversized functions."""
    violations: list[tuple[str, str, int, int]] = []
    for directory in directories:
        if not directory.exists():
            continue
        for path in directory.rglob("*.py"):
            key = _normalize_key(path, root)
            source = path.read_text(encoding="utf-8")
            tree = ast.parse(source)
            active = code_lines(source, tree)
            for qname, func in _iter_functions(tree):
                end_lineno = func.end_lineno if func.end_lineno is not None else func.lineno
                func_sloc = sum(1 for ln in range(func.lineno, end_lineno + 1) if ln in active)
                limit = allowlist.get((key, qname), max_lines)
                if func_sloc > limit:
                    violations.append((key, qname, func_sloc, limit))
    return sorted(violations)


def main() -> int:
    """Return 1 if any file or function exceeds its SLOC cap."""
    file_violations = find_file_violations(Path(name) for name in DIRS)
    func_violations = find_function_violations(Path(name) for name in FUNC_DIRS)

    if file_violations:
        print(f"Files exceeding SLOC cap (default {MAX_FILE_SLOC} SLOC):")
        for path, sloc, limit in file_violations:
            print(f"  {path}: {sloc} SLOC (limit {limit})")

    if func_violations:
        print(f"Functions exceeding SLOC cap (default {MAX_FUNC_LINES} SLOC):")
        for path, qname, func_sloc, limit in func_violations:
            print(f"  {path}::{qname}: {func_sloc} SLOC (limit {limit})")

    return 1 if (file_violations or func_violations) else 0


if __name__ == "__main__":
    sys.exit(main())
