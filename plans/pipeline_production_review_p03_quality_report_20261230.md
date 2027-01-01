# P03 — Quality Report Alignment with Verified Evidence (2026-12-30)

**Parent:** [Pipeline production review](pipeline_production_review_20261230.md)
**Status:** Implemented — locally verified (2026-12-30)
**Priority:** P1

## Defects

`services/quality_report.py::build_quality_report` always verifies against the legacy
`ResearchBrief` and `article.citations`:

- A citation that is valid in the verified dossier packet can be flagged if omitted
  from the brief; discovery-source URLs and duplicate-discovery citations can pass even
  though they are not evidence sources.
- Citation titles are not checked against packet source titles, despite the output schema
  requiring exact evidence-packet titles and URLs.
- Unsupported-claim checks use brief claims/snippets instead of accepted verified claim
  texts and their support spans.
- Direct-quote checks only accept `ResearchBrief.direct_quotes` and ignore verbatim spans
  in the verified evidence packet; curly-quoted quotations are not checked.

## Changes

- Add a verified-evidence context loader that calls `build_verified_packet(article)`
  and extracts allowed source URLs/titles, accepted claim texts, verbatim support spans,
  and quote corpus. When unavailable (no verified dossier), fall back to the existing
  legacy brief behavior so existing articles/tests are unchanged.
- When verified context exists:
  - Citation URL allowlist is the packet sources only (with trailing-slash normalization).
    Add `citation_title_mismatch` as a warning when a non-empty citation title differs
    from the matched packet source title after whitespace/case normalization.
  - Unsupported numeric/date/entity claim checks use packet claim texts, support spans,
    and source titles as the source corpus.
  - Direct-quote checks accept quotes contained in packet claim texts or support spans,
    matching straight or curly double quotes with quote-character/whitespace normalization.
- Add `evidence_basis` to quality report meta (`verified_dossier` vs
  `legacy_research_brief`).

## Tests

- Verified dossier citation passes; discovery/original URL and stale citations from
  `article.citations` do not pass when a verified packet exists.
- Citation title mismatch creates a warning; matching title passes.
- Verified claim span supports numeric/date/entity text while a conflicting legacy brief
  does not cause a false finding; unsupported sentence still warns.
- Direct quote found in a verified support span or with curly quotes passes; fabricated
  quote warns.
- Existing no-dossier tests remain green through the legacy path.
