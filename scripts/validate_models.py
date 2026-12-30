#!/usr/bin/env python3
"""Validate that database models follow conventions.

Checks:
- All columns with server_default also have nullable=False in Python models.
"""

import ast
import sys
from pathlib import Path

BASE_DIR = Path(__file__).parent.parent


def find_model_files() -> list[Path]:
    """Find Python files containing SQLAlchemy models."""
    models_dir = BASE_DIR / "models"
    if models_dir.exists():
        return list(models_dir.glob("*.py"))
    single = BASE_DIR / "models.py"
    if single.exists():
        return [single]
    return []


def _as_column_call(value: ast.AST) -> ast.Call | None:
    if not isinstance(value, ast.Call):
        return None
    func = value.func
    is_column = (isinstance(func, ast.Attribute) and func.attr == "Column") or (
        isinstance(func, ast.Name) and func.id == "Column"
    )
    return value if is_column else None


def _keyword_named(call: ast.Call, name: str) -> ast.AST | None:
    for keyword in call.keywords:
        if keyword.arg == name:
            return keyword.value
    return None


def _check_file(filepath: Path) -> list[str]:
    tree = ast.parse(filepath.read_text())
    try:
        display_path = filepath.relative_to(BASE_DIR)
    except ValueError:
        display_path = filepath

    violations: list[str] = []
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and isinstance(node.targets[0], ast.Name)
        ):
            col_name = node.targets[0].id
            call = _as_column_call(node.value)
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.value is not None
        ):
            col_name = node.target.id
            call = _as_column_call(node.value)
        else:
            continue
        if call is None or _keyword_named(call, "server_default") is None:
            continue
        nullable = _keyword_named(call, "nullable")
        has_nullable_false = isinstance(nullable, ast.Constant) and nullable.value is False
        if not has_nullable_false:
            violations.append(
                f"{display_path}:{node.lineno}: "
                f"Column '{col_name}' has server_default but missing nullable=False"
            )
    return violations


def check_models(files: list[Path]) -> list[str]:
    """Check model files for convention violations."""
    violations: list[str] = []
    for filepath in files:
        violations.extend(_check_file(filepath))
    return violations


def main() -> int:
    files = find_model_files()
    if not files:
        print("No model files found")
        return 0

    violations = check_models(files)
    if violations:
        print(f"Found {len(violations)} model convention violation(s):")
        for v in violations:
            print(f"  {v}")
        return 1

    print(f"All model columns pass validation ({len(files)} file(s) checked)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
