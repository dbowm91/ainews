# Code Style and Comment Policy

This repository follows standard Python conventions (PEP 8) and keeps inline
prose to a minimum. Code should be readable from its names and structure;
comments exist for context that the code cannot express.

## Comments

- Prefer clear names, small functions, and explicit control flow over comments.
- Comment the **why**, not the **what**. Do not narrate each line or restate the
  implementation in prose.
- Keep a comment to one or two short lines. A block of consecutive comments
  must not exceed three lines.
- Use full sentences with the `# ` prefix (two spaces before an inline `#`).
- Allowed uses: security invariants, concurrency/ordering constraints, external
  API quirks, performance reasons, and links to a protocol or RFC.
- A documentation reference must stay short, for example
  `# See docs/theme-authoring.md for the token contract.` Do not paste a
  paragraph explaining the document.
- Delete stale comments instead of appending a second explanation. Comments
  describe current behaviour only; never write history such as "now uses",
  "previously", or "changed to".
- Never reference planning artifacts: no `plans/...`, milestone/phase/wave
  numbers, release numbers, roadmaps, or closure plans.
- Never leave commented-out code. Git preserves history.
- No decorative banner comments (`# -----`, `# =====`) and no numbered
  section headings. Use a test class/function name or a short prose comment.
- Do not use comments to restate a function's signature or obvious getter.

## Docstrings

- Public modules, classes, and functions get a concise docstring when the name
  and signature do not fully explain the contract.
- Start with one summary line. Add only the contract that matters: arguments
  with non-obvious meaning, raised exceptions, side effects, and return shape.
- Keep docstrings to 20 lines / 1,000 characters or less, and never include
  planning history or status reports.
- Private helpers need a docstring only when behaviour is subtle.

## PEP 8 and Code Quality

- Follow PEP 8 for imports, naming, whitespace, blank lines, and exceptions.
- One statement per line; use `raise ... from err` inside `except`.
- End every file with a newline; no trailing whitespace.
- Avoid ambiguous one-letter names such as `l`; use `lightness`, `item`, etc.
- Remove unused imports, unused local variables, and dead code instead of
  leaving placeholders.
- Prefer explicit names and early returns to deeply nested blocks.
- Do not perform mass typing-modernization or stylistic rewrites that add risk
  without a readability gain.

## Performance Rule

Readability is secondary to performance and resource usage. Do not add work in
hot paths, remove caching/batching, or turn a single pass into multiple passes
for cosmetic reasons. Removing genuinely dead work (unused loads, duplicate
queries, duplicate validation) is encouraged.

## Guardrails

- `scripts/check_comment_style.py` enforces the mechanical rules.
- `tests/test_code_comment_style.py` runs the checker over the repository.
- Run before committing:

```bash
.venv/bin/python scripts/check_comment_style.py
.venv/bin/ruff check . --exclude .venv
.venv/bin/mypy . --exclude .venv
.venv/bin/pytest tests/test_code_comment_style.py -q
```
