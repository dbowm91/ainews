# P02 — Evidence Transaction Boundaries and Gap-Directed Research (2026-12-30)

**Parent:** [Pipeline production review](pipeline_production_review_20261230.md)
**Status:** Implemented — locally verified (2026-12-30)
**Priority:** P0

## Defects

1. `services/editorial_evidence.py::retrieve_search_candidates` calls
   `_store_cached_document` immediately after each successful safe fetch. A later
   candidate fetch in the same loop therefore runs with an open SQLite write transaction,
   violating the documented rule that source fetches never run inside a database write transaction.
2. `_store_cached_document` swallows persistence errors without rolling back a nested
   savepoint; a failed cache write can poison the caller's session.
3. `tasks/research.py::research_article` leaves the unverified claim ledger and
   `follow_up_research` dossier/cache writes pending while running the search provider,
   safe fetches, and the second verification LLM call.
4. `follow_up_research` always queries the first two claims from `brief.key_claims`,
   even when those claims are already verified and unresolved claims remain.

## Changes

- Collect fetched sources during the retrieval loop and persist their cache rows only
  after all safe fetches complete; persist the normalized source records using the
  captured lookup URLs.
- Wrap `_store_cached_document` writes in a nested transaction/savepoint and roll back
  only that savepoint on failure so cache persistence cannot taint caller state.
- Add `_unresolved_claim_texts(brief, ledger)` in `tasks/research.py`: select ledger
  claims whose status is not `corroborated`, `primary_supported`, or
  `single_source_supported`, falling back to the brief claims only when the ledger has
  no claim entries.
- Commit the verification ledger before `follow_up_research` and commit the follow-up
  dossier/cache writes before the second `verify_claims` call, with the standard
  rollback-and-raise handling used by the stage. Keep the final research transition commit semantics.
- Pass unresolved claim texts to `follow_up_research`; its existing two-claim / two-page
  bounds remain unchanged.

## Tests

- Retrieval with two uncached leads performs both fetches before any cache write.
- A cache write failure rolls back its savepoint without discarding caller work.
- Research follow-up receives only unresolved claim text (verified claims excluded).
- Commit ordering in the research task: ledger commit → follow-up search → follow-up
  commit → second verification.
