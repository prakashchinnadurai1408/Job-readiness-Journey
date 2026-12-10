# Remaining feature delivery

## Phase 1 — Assessment evidence and targeted learning
- [x] Capture validated JD skill scores and interview rubric evidence in canonical tables.
- [x] Allocate learning to weakest measured skills with deterministic ordering and exact target hours.
- [x] Add regression coverage and verify canonical workflow compatibility.

Verified: 142 tests passed across assessment evidence, automation and n8n workflow
contracts. Live PostgreSQL, n8n activation and external providers remain unverified.

## Phase 2 — AI journey integration
- [x] Integrate role recommendations and interview generation with audited AI execution.
- [x] Preserve durable signed-request uniqueness before billable generation; verify concurrent conflicting requests.

Verified: full Python test suite passes with no new failures. Coverage includes
recommendation provenance and selection, configurable JD gates, two JD-specific
interviews, fresh retry questions, replay protection and durable provider failures.
Concurrent identical and conflicting signed requests are rejected before a second
provider execution; completed requests replay the original response.
Migration upgrade/downgrade and offline PostgreSQL SQL generation pass.
Live PostgreSQL, external AI providers and n8n activation remain unverified.

## Phase 3 — Jobs and delivery
- [x] Implement deterministic catalogue ranking and deduplicated weekly in-app delivery records with regression coverage.
- [ ] Add licensed job-feed ingestion and ranking for experience and candidate expectations.
- [ ] Expose candidate-facing delivery retrieval and engagement tracking.
- [ ] Implement external delivery and nudges with configured providers.

Verified: full Python test suite passes with no new failures. Job regression tests
cover weighted skills, role title and location ranking, cross-portal deduplication,
unsafe URLs, state gates, replay protection, weekly limits and next-week delivery.
Delivery currently persists in-app records only; no external messages are sent.
Live PostgreSQL concurrency and connected-provider behavior remain unverified.

## Phase 4 — Governance and operations
- [ ] Complete administrative configuration, access controls and operational reconciliation.
