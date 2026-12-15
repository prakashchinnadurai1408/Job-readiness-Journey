# Remaining feature delivery

## 15 December 2026 � Governed delivery

Implemented candidate consent/reviews/feedback and recording controls, staff
filtered PDF/Excel reports and weekly subscriptions, admin reconciliation,
retention and embedding configuration. External services remain disabled until
configured. See [deployment steps and remaining evidence](docs/governed-delivery.md).

Verification: full-suite run **523 passed**, affected-area rerun **109 passed**,
final expanded governance suite **8 passed** (overlapping counts). Local browser
and PDF smoke checks, Python/frontend lint/format and Compose configuration checks
were completed. Provider, production RLS, load/SLA and live UAT remain unverified.

## 14 December 2026 — Integrated candidate journey

- [x] Restore full application startup and replace incompatible legacy services with canonical read/administration models.
- [x] Secure administration and add revocable candidate/staff sessions and institution-scoped staff analytics.
- [x] Deliver candidate and administrator workspaces from the backend image.
- [x] Add resumable timed assessment sessions, private answer keys, fresh JD questions, skill scoring and learning quizzes.
- [x] Connect text interview capture/consent to audited rubric scoring and feedback.
- [x] Add trait-matrix fit inputs, JD context, interview-gap learning mapping, weekly cadence/due dates, readiness narratives and PDF summaries/certificates.
- [x] Chain durable downstream events; schedule retries, weekly jobs and in-app nudges; audit state changes and require reviewed mentor release.
- [x] Apply job freshness, experience, location, salary and employment eligibility; preserve external rank selections at dispatch.
- [x] Provision signed assessment/interview/LMS callbacks, assignment polling, semantic-ranking context/callbacks and licensed normalized-feed adapters.
- [x] Add migration 0008 with database-enforced append-only decision audit and update existing fixture coverage.
- [ ] Apply migrations and configure approved production content/providers in the intended deployment.
- [x] Implement opt-in external delivery queues, graphical/scheduled reports, human review, privacy/retention, voluntary fairness monitoring, recording/STT and embeddings integration provisions (migration 0009).
- [ ] Obtain production PostgreSQL/RLS, live provider/media, load/SLA, privacy/security and authenticated UAT evidence.

Integration scope: the user requested **API provision for now**, without live
provider connections. See [journey delivery and API contracts](docs/journey-delivery.md).
Verification: **518 Python tests passed**; changed Python files passed Ruff and
Black, static frontend files passed ESLint/Prettier, and Compose configuration
validated with synthetic local settings. Local browser smoke checks confirmed the
candidate sign-in page, authenticated administrator dashboard and threshold form.
No live deployment or external provider connection was performed.
The historical phases below describe earlier component delivery, not current
end-to-end production verification.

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
- [x] Provision licensed job-feed ingestion/adapters and ranking for experience and candidate expectations.
- [x] Expose candidate-facing delivery retrieval and engagement tracking.
- [x] Implement in-app stalled-user nudges.
- [ ] Connect approved external messaging providers and verify delivery outcomes.

Verified: full Python test suite passes with no new failures. Job regression tests
cover weighted skills, role title and location ranking, cross-portal deduplication,
unsafe URLs, state gates, replay protection, weekly limits and next-week delivery.
Delivery currently persists in-app records only; no external messages are sent.
Live PostgreSQL concurrency and connected-provider behavior remain unverified.

## Phase 4 — Governance and operations
- [x] Deliver administrative configuration, application access controls and receipt-based reconciliation APIs.
- [ ] Verify production authorization/privacy/operations controls in deployment.

## Phase 5 — Database events and governed Gemini execution
- [x] Persist authenticated events with immutable payloads and replay protection.
- [x] Process events with an internal worker instead of default n8n orchestration.
- [x] Configure Gemini primary and optional bounded fallback through Admin Journey LLM Config.
- [x] Verify event/configuration regression tests and migration upgrade/downgrade lifecycle.
- [ ] Verify live PostgreSQL concurrency and approved external providers in deployment.

Verification: no new failures in the full Python suite; the 31 existing candidate
preferences failures remain. SQLite migration lifecycle and PostgreSQL offline
SQL generation pass. Claims with uncertain execution require manual reconciliation;
no automatic reclaim or provider replay is performed. See docs/event-platform.md.
The preview launcher could not start this repository, so browser verification of
the Admin LLM Config page remains outstanding.
