# P04 — Finalization Eligibility and Editor Prompt Resilience (2026-12-30)

**Parent:** [Pipeline production review](pipeline_production_review_20261230.md)
**Status:** Implemented — locally verified (2026-12-30)
**Priority:** P0

## Defects

1. `services/pipeline_degradation.py::_finalize` and `_degrade_edit_stage` assign
   `pipeline_status = DONE` directly, then call `post_finalize_article` which refuses
   ineligible content. The article remains DONE, unpublished, and outside the review queue.
2. `tasks/edit.py::_execute_editor_work` slices the serialized draft JSON with
   `sliding_window_truncate(max_chars=8000)`. Large drafts become invalid JSON, causing
   the editor prompt to lose structured fields including `original_attribution` and citations.
3. `_final_claim_repair_context` returns `None` (no repair attempt) when there are more
   than 24 items or 4000 characters of feedback instead of prioritizing a bounded subset.

## Changes

- In `_finalize`, after fallback application and the existing `_should_route_to_review`
  branch, evaluate `require_eligible(article)`. If ineligible, set the actionable
  `last_error`, route to review (which records `review_hold`), commit, and log the hold.
  Eligible articles keep the existing version creation, DONE transition, cache invalidation,
  commit, and `post_finalize_article` sequence.
- In `_degrade_edit_stage`, after the existing review thresholds, evaluate eligibility
  before setting DONE. Ineligible degraded fallback commits to REVIEW and logs the same
  "held for editorial review" message; eligible fallback keeps the existing DONE/publication path.
- Add `_truncate_draft_for_prompt` in `tasks/edit.py`: parse JSON drafts, shrink editable
  text fields (body, tldr, why_it_matters, what_to_watch, key points, citation titles) until
  compact JSON fits the budget while preserving keys, citations, and original attribution.
  Non-JSON drafts keep using `sliding_window_truncate`. Use compact separators for the
  rewritten JSON and fall back to the existing truncator only if metadata alone exceeds budget.
- Change `_final_claim_repair_context` to return a bounded list (max 24 items, max 4000
  chars) prioritizing deterministic audit guidance and then unverified statement feedback.
- Update tests that asserted the old invalid-fallback DONE behavior and the old
  all-or-nothing repair feedback bound.

## Tests

- Ineligible edit degradation routes to review and records a hold/reason; valid fallback still
  finalizes DONE unpublished in the degraded path.
- Finalize with an eligible draft still creates original_ai and reaches DONE; ineligible
  fallback routes to review instead of stranding DONE.
- Large JSON draft remains valid JSON within the prompt budget and retains attribution/citations;
  non-JSON path uses `sliding_window_truncate`.
- Oversized repair input returns a bounded non-empty prioritized list.
