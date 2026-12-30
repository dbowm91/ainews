---
name: code-style
description: "Python code style and comment guard for this repository. Use when adding, editing, reviewing, or refactoring Python code, writing tests, or cleaning up comments/docstrings."
---

# Code Style and Comments

Follow `docs/code-style.md` for every Python change. The short version:

1. **Comments are for why.** No line-by-line narration. One or two short lines;
   never more than three consecutive `#` lines.
2. **No planning artifacts.** Never write `plans/...`, phase/milestone/wave or
   release numbers, roadmap/closure references in comments or docstrings.
3. **No history.** State current behaviour only; never "now uses", "previously",
   or "changed to". Delete stale comments rather than appending.
4. **No banners or numbered headings.** No `# ----` separators or `# 1. ...`
   section comments. Prefer descriptive test names and short prose if needed.
5. **No commented-out code.** Delete it.
6. **Docstrings stay short.** Summary line plus contract; max 20 lines / 1,000
   characters. No status reports or planning history.
7. **PEP 8.** One statement per line, `raise ... from err`, EOF newline, no
   trailing whitespace, no ambiguous `l` names, no dead variables/imports.
8. **Performance first.** Do not trade speed or memory for cosmetic changes.
   Removing dead work is fine.

Before finishing a change:

```bash
.venv/bin/python scripts/check_comment_style.py
.venv/bin/ruff check . --exclude .venv
.venv/bin/pytest tests/test_code_comment_style.py -q
```

If the checker fails, fix the code rather than weakening the rule.
