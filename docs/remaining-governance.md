# Remaining features and governance limitations

## Status and evidence boundary

This is a source-review handoff, not a production-readiness attestation. It records gaps observed in the plan, build-pack scope, routing and deployment configuration. No application, provider, database migration or workflow was executed for this documentation task; existing completion/test statements in `PLAN.md` are historical evidence, not independently verified here. Parallel implementation may change individual gaps; close them only with implementation and acceptance evidence.

Sources: [plan](../PLAN.md), [build-pack scope](inputs/Job-Readiness-Journey-_-BRD_-Technical-Design-_-Build-Pack.pdf.md) (scope lines 39–45; jobs/admin lines 235–272; non-functional requirements lines 307–316).

## Remaining product scope

The reviewed plan identifies these unfinished areas (Phase 3/4, lines 23–36):

| Area | Remaining work / acceptance evidence needed |
| --- | --- |
| Licensed jobs | Connect an approved licensed feed; demonstrate ingestion, freshness and operational failure handling. Local catalogue/matching logic is not evidence of live ingestion. |
| Ranking | Complete experience/expectation-aware ranking and demonstrate the agreed ordering on representative cases. |
| Candidate delivery | Complete candidate-facing retrieval and engagement recording; demonstrate the journey through an authorized API/UI. Stored delivery records alone do not establish external delivery. |
| Notifications | Connect approved delivery channels and implement nudges, retries and observable delivery outcomes. |
| Administration | Complete governed configuration, access controls and operational reconciliation, including ownership and audit evidence. |

The build pack also requires privacy/retention controls, consent for recordings, BI PII masking, bias testing/human override and immutable decision audit. Treat these as acceptance obligations: the existence of event/audit tables or mock integrations does not prove compliance. Content creation, ATS integration, payments and auto-apply are excluded from the cited scope, not implicit backlog commitments.

## Security blocker: legacy APIs are not protected by signed automation

All three routers are mounted together in [application startup](../backend/app/main.py) (lines 41–44):

| Surface | Source-observed protection | Limitation |
| --- | --- | --- |
| `/automation` | HMAC validation, timestamp window, request UUID and body limit in [automation API](../backend/automation/api.py), lines 29–58; transactional receipts in [canonical service](../backend/automation/service.py), lines 20–48. | Machine-request authentication/idempotency is not end-user identity, ownership or role authorization. |
| `/ai` | Similar signed-request checks in [AI API](../backend/ai/api.py), lines 39–69; provider access is configuration-gated, lines 30–36. | Shared signing credentials do not implement candidate/mentor/admin RBAC. Ambiguous provider claims require reconciliation rather than blind retry. |
| `/api/v1` (legacy) | No authentication/authorization dependency was found in the reviewed [legacy router](../backend/app/api/__init__.py). | Candidate CRUD, journey/scoring operations, mentor resolution, catalogue and analytics routes remain reachable without application-level authorization. |

**Do not expose the legacy API to untrusted clients as-is.** Examples include candidate read/list/update/delete (legacy router lines 278–320) and mentor-flag resolution (lines 245–250). UUIDs, batch filters and caller-supplied owner strings are not access controls. JWT-related [settings](../backend/app/config.py) (lines 18–21) do not themselves enforce authorization.

Before external exposure, implement and test authenticated identity, candidate ownership/cohort boundaries and mentor/admin permissions across every relevant route, or isolate/disable legacy exposure. Moving canonical workflows behind HMAC does not protect the separately mounted legacy paths. The [frontend request helpers](../frontend/index.html) (lines 864–884) also show no authorization header; a browser-facing identity design remains necessary, without embedding machine signing secrets in the browser.

## Deployment and provider limitations

- **Migrations are a release step, not startup provisioning.** [Startup](../backend/app/main.py) calls `init_db`; [that helper](../backend/app/core/__init__.py) (lines 47–50) creates only the initial schema metadata. It is not equivalent to applying the later AI, automation and assignment migrations. Run the configured `alembic upgrade head` release step ([Makefile](../Makefile), lines 12–13; [migration environment](../db/migrations/env.py); [revision 0004](../db/migrations/versions/0004_ai_assignments.py)) against the intended database before serving traffic. Production PostgreSQL upgrades, privileges, backup/restore and rollback/recovery procedures still need deployment evidence; do not infer them from SQLite tests or schema creation.
- **Local Compose is not a hardened production topology.** [Compose](../infra/compose.yaml) uses HTTP/insecure local service settings, including n8n cookies and object storage; Metabase uses H2 and the backend health check is TCP-level. Define TLS termination, network isolation, least-privilege service accounts, durable storage, secret injection/rotation, backups and restore drills, readiness monitoring and alerting before deployment.
- **Restrict CORS.** [Application middleware](../backend/app/main.py) (lines 33–38) combines wildcard origins with credentials. Replace local-development policy with an explicit approved-origin policy and test browser authentication behavior; CORS is not authorization.
- **Provider connections are not proven by configuration examples.** [Environment template](../.env.example), [AI integration notes](ai-foundation.md) and [n8n runbook](../n8n/README.md) describe required setup. This task did not verify live PostgreSQL, Claude, licensed feeds, notification/recording providers or n8n execution. n8n is not connected in this project environment; an administrator must add that connection before deployment. Keep credentials in approved secret/connector storage, never workflow JSON or source files.
- **Workflow imports need operational completion.** The [n8n runbook](../n8n/README.md) (lines 19–41, 97–110) calls for credential binding, error-workflow wiring and live smoke tests. It also records schedules capped at 100 without cursor pagination, Wait-state retention concerns and manual/uncorrelated WF-14 handling. Address backlog draining, retention and incident correlation before relying on unattended operation. Workflow files are not proof of publication or successful execution.

## Operational governance still required

1. Define owners and a billing-aware reconciliation procedure for stranded AI claims; do not automatically reclaim an execution whose provider outcome is unknown ([AI claims](../backend/ai/idempotency.py), lines 9–31; [AI runbook](ai-foundation.md), lines 60–77).
2. Establish PII redaction, retention/deletion, consent, rate/spend limits and provider data-handling controls; validate them with negative-path and retention evidence ([AI runbook](ai-foundation.md), lines 90–99; build-pack non-functional requirements).
3. Obtain security/privacy and operational release review with evidence for authorization boundaries, production migrations, provider connectivity, restore/recovery and monitoring. These are release gates, not claims that implementation must stop pending approval.

## Suggested release evidence

- Authorized and forbidden candidate/mentor/admin scenarios for both legacy and canonical entry points, including cross-candidate/cohort access attempts.
- A clean production-like PostgreSQL migration and an upgrade from the deployed revision, with recovery evidence.
- Connected-provider and published-workflow smoke results, delivery/retry outcomes, reconciliation runbook and named operational owners.
- Security/privacy review of secrets, TLS, CORS, PII/consent/retention, audit integrity and AI cost/bias controls.

This document does not modify the plan or mark any feature complete.
