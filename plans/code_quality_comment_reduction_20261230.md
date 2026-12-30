# Code Quality and Comment Reduction Pass

**Date:** 2026-12-30
**Status:** Complete
**Baseline:** 578 Python files, 149,299 lines, 3,104 full-line comments, 354,574 docstring characters. Ruff and mypy clean. Baseline non-browser pytest: 5,186 passed, 5 pre-existing failures, 1 skipped.
**Final:** 142,165 lines, 773 full-line comments (−75.1%), 186,898 docstring characters (−47.3%) on the same 578-file corpus. Comment checker clean across 639 files. Ruff and mypy clean. Non-browser pytest: 5,216 passed, 1 skipped, 4 pre-existing documentation failures.

## Goal

Reduce inline comment and docstring noise across the Python codebase, remove stale
planning artifacts, fix concrete code-quality defects found during review, and
add permanent guardrails so future agents keep comments minimal.

## House Style

Canonical guide: `docs/code-style.md`.
Agent skill: `.opencode/skills/code-style/SKILL.md`.
Enforcement: `scripts/check_comment_style.py` and
`tests/test_code_comment_style.py`.

Rules: comments explain why; max 3 consecutive comment lines; max 100-character
comment lines; no banners, numbered section headings, commented-out code,
planning references, or append-only history; docstrings max 20 lines / 1,000
characters; PEP 8 basics; never trade performance for cosmetics.

## Workstreams

### 1. Code-quality fixes (parent, before comment slices)

- Fix undefined-name defects: `ainews_cli/sources/commands.py` `sources-add`
  and `routes/admin/articles.py` `_apply_tag_filter`; add regression tests.
- Fix onboarding provider config dropping `api_key_env`; add regression test.
- Fix broken `tests/test_safe_fetch.py` redirect test helper (`ips` undefined).
- Restore overwritten `tests/test_cli_json_contracts.py::TestConfigCheckJSON`
  class by renaming the text-output class and fixing its hidden NameError.
- Remove unused imports/locals and dead code in production modules identified
  by ruff F841/F811 and manual review; keep side-effecting calls.
- PEP 8 cleanup: EOF newlines, trailing/blank-line whitespace, semicolons,
  ambiguous `l` names, raise-without-from, overlong lines.
- Add the cleaned rules to ruff configuration so they stay enforced.

### 2. Comment and docstring reduction (subagent slices, disjoint ownership)

Each slice reviews every assigned file in context; scripts only locate
candidates. Remove redundant line-by-line narration, banners, numbered section
headings, stale history, and planning references. Trim essay-length docstrings
to their contract. Preserve security, concurrency, performance, and external
API comments. Do not change runtime behavior.

Slices:

1. Root modules, utils, adapters, models, schemas, tts_worker, migrations.
2. Services: themes, safe_fetch/url/cache/limiter/config/security modules.
3. Services: remaining service packages (LLM, search, subagent, memory, pipeline).
4. Routes and tasks.
5. CLI/config/scripts, split into two slices.
6. Tests, split into four slices by filename.

### 3. Guardrails

- `scripts/check_comment_style.py` checks planning references, banners,
  numbered headings, long comment blocks/lines, spacing, and long docstrings.
- `tests/test_code_comment_style.py` runs the checker over the repo and tests
  the checker itself.
- `AGENTS.md` and the `code-style` skill direct future agents to the policy.

## Verification

- `scripts/check_comment_style.py` reports 0 violations.
- `ruff check . --exclude .venv` and `mypy . --exclude .venv` pass.
- Full non-browser test suite compared against the baseline; no new failures.
- Review diff for behavioral or performance regressions and unintended changes.
- Report before/after comment and docstring metrics.

## Results

### Code-quality fixes

- Fixed undefined names and dead code in CLI source commands, admin article tag filtering, onboarding provider config, and tests.
- Removed unused imports and locals across the codebase and enabled ruff `F841` to prevent regressions.
- Fixed pipeline replay history ordering with a deterministic tie-breaker and regression test.
- Fixed migration downgrade symmetry for base-owned indexes and added `tests/test_migration_downgrade_ownership.py`.
- Fixed theme legacy preference key removal and strengthened theme preference, accessibility, diagnostics, and recovery tests.
- Fixed backup verification and restore tests, citation factory behavior, config transaction synchronization, and several weak or misleading tests.
- Added regression tests in `tests/test_quality_assess.py`, `tests/test_validate_models.py`, `tests/test_uninstall_purge_flow.py`, `tests/test_update_status_output.py`, and `tests/test_models.py`.

### Comment and docstring reduction

- Completed all production and test comment-reduction slices across the Python codebase.
- Reduced full-line comments from 3,104 to 773 and docstring characters from 354,574 to 186,898.
- Removed planning references, banners, numbered headings, stale history, and line-by-line narration while preserving security, concurrency, performance, and external API notes.

### Guardrails

- `docs/code-style.md` defines the minimal-comment house style.
- `.opencode/skills/code-style/SKILL.md` gives future agents the workflow and rules.
- `scripts/check_comment_style.py` enforces the style and `tests/test_code_comment_style.py` guards the checker.
- `AGENTS.md` requires the style check before commits.

### Verification

- `scripts/check_comment_style.py`: 0 violations across 639 files.
- `tests/test_code_comment_style.py`: 5 passed.
- `ruff check . --exclude .venv`: clean.
- `mypy . --exclude .venv`: no issues in 575 source files.
- `git diff --check`: clean.
- Non-browser pytest suite after the final production change: 4 failed, 5,216 passed, 1 skipped; the four failures are the pre-existing documentation alignment tests.
- Follow-up targeted run after strengthening `tests/test_theme_diagnostics.py` and `tests/test_newsletter.py`: 94 passed.
