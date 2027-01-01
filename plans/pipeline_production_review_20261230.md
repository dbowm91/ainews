# Pipeline Production Review (2026-12-30)

**Status:** Implemented — locally verified (2026-12-30); working-tree changes uncommitted
**Baseline:** `18c3ae6` (`fix: harden pipeline and subagent prompts`)
**Branch:** `feat/auto-20261230-7fb307dd`
**Scope:** Selecting, researching, writing, editing, and final article production.

## Review Summary

The review covered stage task orchestration, editorial evidence handling, quality reporting,
review routing, degradation/finalization, and editor prompt construction.

| Area | Finding | Severity | Handoff |
|------|---------|----------|---------|
| Review routing | `review` maps to `tasks.edit.edit_article`, so manual review holds re-run the editor and loop; select/research/write holds also dispatch the wrong stage | P0 | P01 |
| Review recovery | `auto_approve_queued` resumes deliberately held review articles at RESEARCHING/WRITING/EDITING, bypassing the stage quality gate that created the hold | P0 | P01 |
| Evidence retrieval | Source fetches run between document-cache writes inside an open session; research follow-up runs a search/fetch and verification LLM call over pending dossier/cache writes | P0 | P02 |
| Gap research | Follow-up search always queries the first two brief claims even when they were already verified, wasting the single bounded retrieval round | P1 | P02 |
| Quality report | Citation, claim, and quote checks use the legacy research brief and discovery citations instead of the verified dossier packet; citation titles are not checked | P1 | P03 |
| Finalization | `_finalize` and `_degrade_edit_stage` assign DONE directly; an ineligible final artifact stays DONE and unpublished instead of waiting in review | P0 | P04 |
| Editor prompt | Draft JSON is truncated as raw text, producing invalid JSON and dropping attribution/citation structure for large drafts | P1 | P04 |
| Editor repair | Oversized claim/artifact feedback returns no repair instructions instead of a bounded prioritized subset | P2 | P04 |

## Implementation Handoffs

1. **P01 (P0):** [Review queue integrity and loop closure](pipeline_production_review_p01_review_queue_20261230.md)
2. **P02 (P0):** [Evidence transaction boundaries and gap-directed research](pipeline_production_review_p02_evidence_research_20261230.md)
3. **P03 (P1):** [Quality report alignment with verified evidence](pipeline_production_review_p03_quality_report_20261230.md)
4. **P04 (P0):** [Finalization eligibility and editor prompt resilience](pipeline_production_review_p04_finalization_editor_20261230.md)

## Constraints Preserved

- Evidence-first publication policy: missing, invalid, or incomplete final content blocks
  publication; quality, evidence, degradation, and originality diagnostics remain advisory.
- SSRF-safe retrieval remains the only fetch path.
- No automatic stage may bypass a deliberate review hold.
- Existing stage dispatch hooks remain in place; clearing a hold is an explicit operator action.

## Validation

- Focused regression tests for each handoff: 116 passed.
- Full non-browser suite (`.venv/bin/pytest -q tests/ -m 'not browser'`): 6006 passed, 1 skipped, 41 deselected; only the four pre-existing docs-alignment failures remain (`test_readme_mentions_required_secrets`, `test_readme_mentions_health_check`, `test_deployment_docs_mention_db_migrate`, `test_readme_mentions_required_vars`).
- `.venv/bin/ruff check . --exclude .venv`: clean.
- `.venv/bin/mypy . --exclude .venv`: clean (609 source files).
- `.venv/bin/python scripts/check_comment_style.py`: 0 violations.
- `.venv/bin/python scripts/build_critical_css.py --check`: passed.
- `git diff --check`: clean.
