#!/usr/bin/env python3
"""Enforce the repository's Python comment and docstring house style."""

from __future__ import annotations

import argparse
import ast
import io
import json
import re
import sys
import tokenize
from dataclasses import asdict, dataclass
from pathlib import Path

MAX_BLOCK_LINES = 3
MAX_COMMENT_LENGTH = 100
MAX_DOCSTRING_LINES = 20
MAX_DOCSTRING_CHARS = 1000

SKIP_DIRS = {
    ".git",
    ".mypy_cache",
    ".pytest_cache",
    ".ruff_cache",
    ".venv",
    ".worktrees",
    "__pycache__",
    "htmlcov",
    "node_modules",
}

PLANNING_REFERENCE = re.compile(
    r"(?i)(?:\bplans/|\bplan\s*§|\btest[-\s]?plan\b|"
    r"\bmilestone\s+[a-z0-9]|\bphase\s+\d|\bwave\s+\d|"
    r"\brelease\s+\d|\broadmap\b|\bclosure\s+plan\b|"
    r"\breview_plan\b|\bper\s+plan\b|\bsee\s+plan\b|"
    r"\bplan's\s+requirement\b|AGENTS\.md)"
)
NUMBERED_SECTION = re.compile(r"^#\s*\d+[.)]\s")
DIRECTIVE = re.compile(r"^#\s*(?:noqa\b|type:\s*ignore|pragma\b|fmt:)", re.I)
DECORATION_CHARS = re.escape("─━═-=*_#")


@dataclass(frozen=True)
class Violation:
    path: str
    line: int
    code: str
    message: str


def _is_full_line(source_lines: list[str], line: int, col: int) -> bool:
    return not source_lines[line - 1][:col].strip()


def _is_directive(comment: str) -> bool:
    return bool(DIRECTIVE.match(comment)) or comment.startswith("#!")


def _is_banner(comment: str) -> bool:
    body = comment.lstrip("#").strip()
    if len(body) < 3:
        return False
    if re.fullmatch(rf"[{DECORATION_CHARS}\s]{{3,}}", body):
        return True
    if re.match(rf"^[{DECORATION_CHARS}]{{2,}}\s+.*\s+[{DECORATION_CHARS}]{{2,}}$", body):
        return True
    return bool(
        re.match(rf"^[{DECORATION_CHARS}]{{3,}}", body)
        and re.search(rf"[{DECORATION_CHARS}]{{3,}}$", body)
    )


def _is_long_comment(comment: str) -> bool:
    if _is_directive(comment):
        return False
    if "http://" in comment or "https://" in comment:
        return False
    return len(comment) > MAX_COMMENT_LENGTH


def _docstring_nodes(tree: ast.AST) -> list[tuple[ast.AST, str, int]]:
    nodes: list[tuple[ast.AST, str, int]] = []
    for node in [tree, *ast.walk(tree)]:
        if not isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        body = getattr(node, "body", None)
        if not body:
            continue
        first = body[0]
        if not isinstance(first, ast.Expr):
            continue
        value = first.value
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            nodes.append((node, value.value, value.lineno))
    return nodes


def _check_comment(path: Path, lines: list[str], token: tokenize.TokenInfo) -> list[Violation]:
    comment = token.string
    line = token.start[0]
    col = token.start[1]
    full_line = _is_full_line(lines, line, col)
    text = comment.strip()
    violations: list[Violation] = []
    if PLANNING_REFERENCE.search(comment):
        violations.append(Violation(str(path), line, "planning-reference", text))
    if _is_banner(comment) and full_line:
        violations.append(Violation(str(path), line, "banner-comment", text))
    if full_line and NUMBERED_SECTION.match(text):
        violations.append(Violation(str(path), line, "numbered-section", text))
    if _is_long_comment(comment):
        violations.append(
            Violation(str(path), line, "comment-too-long", f"{len(comment)} chars: {text[:80]}")
        )
    if not full_line and not lines[line - 1][:col].endswith("  "):
        violations.append(Violation(str(path), line, "inline-spacing", text))
    if len(comment) > 1 and comment[1] not in " \t!:":
        violations.append(Violation(str(path), line, "comment-spacing", text))
    return violations


def _check_comment_tokens(
    path: Path, lines: list[str], tokens: list[tokenize.TokenInfo]
) -> list[Violation]:
    violations: list[Violation] = []
    for token in tokens:
        if token.type == tokenize.COMMENT:
            violations.extend(_check_comment(path, lines, token))
    return violations


def _check_comment_blocks(path: Path, lines: list[str]) -> list[Violation]:
    violations: list[Violation] = []
    run_start: int | None = None
    run_length = 0

    def flush() -> None:
        nonlocal run_start, run_length
        if run_length > MAX_BLOCK_LINES and run_start is not None:
            violations.append(
                Violation(str(path), run_start, "comment-block-too-long", f"{run_length} consecutive lines")
            )
        run_start = None
        run_length = 0

    for index, line_text in enumerate(lines, start=1):
        stripped = line_text.strip()
        if stripped.startswith("#") and not _is_directive(stripped):
            if run_length == 0:
                run_start = index
            run_length += 1
            continue
        flush()
    flush()
    return violations


def _check_docstrings(path: Path, text: str) -> list[Violation]:
    try:
        tree = ast.parse(text)
    except SyntaxError as exc:
        return [Violation(str(path), exc.lineno or 1, "syntax-error", str(exc))]

    violations: list[Violation] = []
    for _node, docstring, line in _docstring_nodes(tree):
        if PLANNING_REFERENCE.search(docstring):
            violations.append(Violation(str(path), line, "planning-reference", "docstring"))
        doc_lines = len(docstring.splitlines())
        if doc_lines > MAX_DOCSTRING_LINES or len(docstring) > MAX_DOCSTRING_CHARS:
            violations.append(
                Violation(
                    str(path),
                    line,
                    "docstring-too-long",
                    f"{doc_lines} lines / {len(docstring)} chars",
                )
            )
    return violations


def check_file(path: Path) -> list[Violation]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        return [Violation(str(path), 1, "read-error", str(exc))]

    lines = text.splitlines()
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(text).readline))
    except (tokenize.TokenError, IndentationError) as exc:
        return [Violation(str(path), 1, "tokenize-error", str(exc))]

    violations = _check_comment_tokens(path, lines, tokens)
    violations.extend(_check_comment_blocks(path, lines))
    violations.extend(_check_docstrings(path, text))
    return violations


def iter_python_files(paths: list[str]) -> list[Path]:
    found: list[Path] = []
    for raw in paths:
        base = Path(raw).resolve()
        if base.is_file() and base.suffix == ".py":
            found.append(base)
            continue
        if not base.exists():
            continue
        for path in sorted(base.rglob("*.py")):
            relative = path.relative_to(base)
            if any(part in SKIP_DIRS for part in relative.parts):
                continue
            found.append(path)
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="*", default=["."], help="Files or directories to check")
    parser.add_argument("--json", action="store_true", help="Emit JSON output")
    args = parser.parse_args(argv)

    files = iter_python_files(args.paths)
    violations: list[Violation] = []
    for path in files:
        violations.extend(check_file(path))

    if args.json:
        print(json.dumps([asdict(item) for item in violations]))
    else:
        for item in violations:
            print(f"{item.path}:{item.line}: {item.code}: {item.message}")
        print(f"{len(violations)} violation(s) across {len(files)} file(s)")
    return 1 if violations else 0


if __name__ == "__main__":
    sys.exit(main())
