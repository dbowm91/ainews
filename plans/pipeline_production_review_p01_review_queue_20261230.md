# P01 — Review Queue Integrity and Loop Closure (2026-12-30)

**Parent:** [Pipeline production review](pipeline_production_review_20261230.md)
**Status:** Implemented — locally verified (2026-12-30)
**Priority:** P0

## Defects

1. `services/pipeline_utils.py` maps `review` to `tasks.edit.edit_article`.
   In manual mode `_dispatch_next(next_status=REVIEW)` therefore runs the editor on any
   review article: low-confidence selections, research holds, and write holds have no valid
   draft/dossier, and edit-stage quality holds loop indefinitely.
2. `services/auto_review.py::auto_approve_queued` resumes every review article whose
   `final_article` is empty through `_resume_incomplete_review_article`, choosing
   RESEARCHING/WRITING/EDITING from incomplete fields. That resumes deliberate
   quality-gate holds and can skip the gate that created the hold.

## Changes

- Remove the automatic `review` stage task from `_STAGE_TASKS`. Review is an operator
  queue (auto-review publishes inline when enabled); `_dispatch_next` keeps its
  auto-approval skip and still honors an explicitly registered review task in `_task_fn_cache`.
- Add `mark_review_hold(article, stage=..., reason=...)` in `services/auto_review.py`
  storing `raw_metadata["review_hold"]` with the originating stage and up to 500 chars of reason.
- Call it from `route_to_review` on every branch that leaves an article in review:
  eligibility failure, auto-approval publication failure, and manual routing.
- Clear `review_hold` when the article is published or when an operator manually retries
  an article (`routes/admin/articles.py` metadata reset list).
- Have `auto_approve_queued` skip articles carrying `review_hold`; keep recovery for
  unmarked incomplete articles unchanged. Update the docstring to state this distinction.

## Tests

- Manual review routing does not auto-dispatch the editor task when no review task is registered.
- Deliberate holds record stage/reason metadata.
- `auto_approve_queued` leaves a held article in review without incrementing
  `incomplete_review_retries` or dispatching a stage.
- Unmarked incomplete review articles still resume (existing
  `test_incomplete_review_article_resumes_at_last_available_stage` remains green).
- Admin manual retry clears `review_hold`.
