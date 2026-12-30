from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHECKER = ROOT / "scripts" / "check_comment_style.py"


def _run_checker(*paths: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CHECKER), *[str(p) for p in paths]],
        capture_output=True,
        text=True,
        check=False,
    )


def test_repository_comments_follow_house_style() -> None:
    result = _run_checker(ROOT)
    assert result.returncode == 0, result.stdout + result.stderr


def test_detects_planning_reference_and_banner(tmp_path: Path) -> None:
    sample = tmp_path / "sample.py"
    sample.write_text(
        "# ---------------------------------------------------------------------------\n"
        "# Phase 2: implementation notes from plans/example.md\n"
        "value = 1\n",
        encoding="utf-8",
    )
    result = _run_checker(tmp_path)
    assert result.returncode == 1
    assert "planning-reference" in result.stdout
    assert "banner-comment" in result.stdout


def test_detects_excessive_comment_block_and_docstring(tmp_path: Path) -> None:
    long_doc = "\n".join(["Line %d" % i for i in range(21)])
    sample = tmp_path / "sample.py"
    sample.write_text(
        '"""' + long_doc + '"""\n'
        "# one\n# two\n# three\n# four\n"
        "value = 1 #inline\n",
        encoding="utf-8",
    )
    result = _run_checker(tmp_path)
    assert result.returncode == 1
    assert "comment-block-too-long" in result.stdout
    assert "docstring-too-long" in result.stdout
    assert "inline-spacing" in result.stdout
    assert "comment-spacing" in result.stdout


def test_clean_file_passes(tmp_path: Path) -> None:
    sample = tmp_path / "clean.py"
    sample.write_text(
        '"""Short module summary."""\n'
        "# Explain a non-obvious invariant.\n"
        "value = 1  # short inline note\n",
        encoding="utf-8",
    )
    result = _run_checker(tmp_path)
    assert result.returncode == 0, result.stdout


def test_style_guide_and_skill_exist() -> None:
    assert (ROOT / "docs" / "code-style.md").is_file()
    assert (ROOT / ".opencode" / "skills" / "code-style" / "SKILL.md").is_file()
