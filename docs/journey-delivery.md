# Candidate journey delivery and integration provision

The application now serves the candidate workspace at `/` and the administrator
console at `/admin`. The existing Python event worker remains the default
orchestrator. No external provider is connected or called by default. Named
assessment, LMS, interview, messaging and portal integrations are deployment
configuration/integration work; the user requested API provision at this stage.

## Deployment

1. Build the backend image; it now includes `frontend/` static assets.
2. Set the existing database/platform secrets and the new independent
   `SESSION_TOKEN_SECRET` (at least 32 characters). Set `WEBHOOK_SECRET` for
   approved server integrations and `JOB_LINK_SECRET` for expiring tracked links.
   Store secrets in the deployment secret manager, never in frontend files.
3. Stop the API, event worker and source worker during migration. Back up the
   intended database and run `python -m alembic upgrade head` (revision **0008**).
   Startup now rejects incomplete schemas instead of creating initial tables only.
4. Start the API, event worker and optional job-source worker with the same
   migrated database. Restrict CORS using `CORS_ORIGINS`; terminate HTTPS at the
   deployment ingress. Compose ports remain local-only.
5. Open `/admin` with the existing `ADMIN_API_TOKEN`. Create institutions, batches,
   roles, skills, candidates and accounts. Candidate creation in the console also
   creates the canonical journey. Account password resets increment a persisted
   session version and revoke existing sessions.
6. Configure exactly two JD definitions per role and actual question banks,
   trait weights, role/JD context, rubric-to-skill learning mappings, modules and
   thresholds. Configure/enable the approved LLM through Admin AI configuration.
   The runtime never silently enables a provider or chooses an unconfigured model.

The question catalogue deliberately contains no fabricated production assessment
content. Administrators must supply approved psychometric instruments, JD items,
learning checks and licensed content URLs. Assessment scores are readiness
guidance, not validated employment-selection instruments or a placement guarantee.

## Central LLM gateway (LiteLLM)

Set `LLM_GATEWAY_URL` (OpenAI-compatible base URL ending in `/v1`) and
`LLM_GATEWAY_KEY` (a service virtual key) on the API and the event worker. When
the URL is set, the gateway is the **only** AI path: each prompt calls one stable
task and the gateway policy owns physical models, provider keys, reasoning,
per-attempt timeouts and fallbacks. The provider/model saved in Admin LLM Config
is ignored and no direct provider key is read; the admin on/off switch still applies.

| Prompt | Gateway task |
|---|---|
| P1 role recommendation | `pl/jr-role-rationale` |
| P2 learning plan | `pl/jr-learning-plan` |
| P3 interview questions | `pl/jr-interview-questions` |
| P4 interview scoring | `pl/jr-interview-score` |
| P5 readiness narrative | `pl/jr-narrative` |
| P6 job re-rank | `pl/jr-job-rerank` |

Requests send the prompt's JSON schema (`response_format: json_schema`) and the
service still validates every output. The audit row records the serving model from
the `x-litellm-model-group` response header.

## Delivered candidate behavior

- Sign-in uses hashed passwords, expiring signed sessions and persisted role/scope
  checks. Credentials stay in browser memory. TPO/mentor dashboards are restricted
  to their stored institution; legacy master/score administration is admin-only.
- Psychometric sessions cover traits, aptitude, interests and work-style, resume
  saved answers and enforce a server timer. Recent completion blocks retakes.
  Configured trait weights supply matrix percentages to the versioned P1 v2
  recommendation prompt; output validation preserves those percentages.
- Two role-specific JD tests calculate overall and skill scores from server-held
  answer keys. Question snapshots freeze the administered version. JD question
  usage is reserved per candidate, preventing repeats on retries; insufficient
  unused bank items block the attempt with an actionable message.
- Learning plans allocate exact hours to measured gaps, set weeks/due dates,
  accept progress updates and require a scored mini-quiz plus completion/cooldown
  before retry. Interview rubric weaknesses can map to configured learning skills.
- Text interviews collect eight answers and explicit processing consent, persist
  transcripts and enqueue audited P4 rubric scoring. Five-dimension feedback is
  displayed. Full JD context is supplied to interview generation. Voice/video
  capture and STT/TTS are external engine integration choices, not connected here.
- Score events enqueue downstream learning/interview/readiness/jobs work.
  Readiness narratives are generated from measured gaps. State transitions and
  decision configurations are audited; in-app notifications are persisted.
- Three failed cycles flag a mentor intervention. Admin release requires a reason
  and grants a further attempt without removing learning/cooldown requirements.
  An audited target-role correction is allowed before the first JD score; advanced
  assessed journeys retain their existing role history rather than erasing it.
- Matching applies saved experience, location, employment and salary preferences,
  excludes inactive/expired/older-than-30-day postings, and deduplicates jobs.
  Candidate job cards support opened/clicked/applied tracking. Signed `/go/` links
  expire after seven days and record click timestamps before redirecting.
- Readiness summaries and Role-Fit certificates download as simple one-page PDFs.
  The PDF's built-in font covers Western text; extended-script typography and
  publication-quality graphical reports remain separate work.

The worker schedules weekly matching, cooldown retries and daily stalled-user
in-app nudges. A bounded keyset scan prevents the first cohort page from starving
later candidates. Follow-ups and schedule buckets have deterministic event IDs;
completion and follow-up publication commit together. Ambiguous provider claims
remain blocked for reconciliation, rather than automatically repeating a billable
operation. This extends the recovery rules in [event-platform.md](event-platform.md).

## API integration contract

OpenAPI is available at `/docs`. Provider callbacks use the existing HMAC verifier.
The browser must never receive the HMAC, admin or provider secrets.

Headers:

```text
x-webhook-timestamp: <integer Unix seconds, within 300 seconds>
x-webhook-request-id: <canonical UUID, persisted by the sender>
x-webhook-signature: sha256=<hex HMAC-SHA256>
```

The signed bytes are `timestamp.request_id.path.body`, where the dots are literal
ASCII periods, `path` is the exact request URL path without query parameters, and
`body` is the exact UTF-8 body. Replays must retain the same request ID and bytes;
changed content, including whitespace, returns 409. Callback receipts and event
publication are committed atomically. Initial acceptance returns 202; exact replay
returns 200. Acceptance means durable receipt, not successful scoring.

Envelope:

```json
{
  "event": "jd.scored",
  "journey_id": "<canonical journey UUID>",
  "data": {
    "stage_attempt_id": "<active stage UUID>",
    "seq": 1,
    "jd_def_id": "<role's JD definition UUID>",
    "question_set_id": "<provider's unique administered-set reference>",
    "score": 82,
    "skill_scores": [{"skill_id": "<canonical skill UUID>", "score": 75, "max_score": 100}]
  }
}
```

| Endpoint | Event / data |
|---|---|
| `POST /integrations/psychometric` | `psychometric.submitted`; validated trait, aptitude, interest maps and fit score |
| `POST /integrations/jd-assessment` | `jd.scored`; stage, sequence, definition, fresh question-set reference, overall and skill scores |
| `POST /integrations/interview` | `interview.scored`; stage/sequence/scenario plus transcript for P4, or trusted-engine score and complete versioned rubric evidence. Optional HTTPS transcript/recording URLs are stored. |
| `POST /integrations/lms` | `learning.completed`; owned current plan, item progress list and authoritative mini-quiz result (`quiz_passed`). Never accept browser assertions as an external LMS attestation. |
| `POST /integrations/assignments/poll` | `assignments.requested`, `journey_id: null`, optional `{limit, after_id}`. Returns bounded active assignments, definitions, interview scripts and learning plans, without candidate email/password fields. Use `next_cursor` to drain pages. |
| `POST /integrations/job-ranking/context` | `jobs.context`, a Role-Fit journey ID and empty data. Returns up to 50 currently eligible jobs, role/JD/skill context and saved preferences for an approved semantic/embedding ranking service. |
| `POST /integrations/job-ranking` | `jobs.ranked`; `{ranked_jobs:[{job_id, score, reason}]}`. Validates distinct existing eligible IDs, score range and descending order; persists the selected list and enqueues canonical dispatch. |

Job ranking context/callbacks provision external embedding/semantic ranking.
Default matching remains deterministic rules; no embedding provider is enabled or
model called on the strength of configuration examples. Dispatch rechecks current
eligibility while preserving the approved selected ranking.

Use the protected event API/operator queue to inspect provider outcomes. Candidates
can poll their own `/candidate/journey/events/{id}`; unrelated events return 404.
Providers must maintain their journey/definition/skill ID mapping. Shared HMAC
access is a trusted integration boundary, not an end-user permission mechanism;
issue it only to approved integration infrastructure behind restricted ingress.

## Licensed job sources

The existing signed `POST /jobs/feeds` remains supported. The new
`backend.jobs.sources.JobSource` interface and `LicensedJSONSource` can poll a
licensed partner gateway that supplies the same normalized Feed contract.

```text
JOB_FEED_LICENSES_JSON={"approved-source":"agreement-reference"}
JOB_SOURCES_JSON=[{"source":"approved-source","url":"https://partner.example/feed"}]
JOB_SOURCE_TOKENS_JSON={"approved-source":"<server-side bearer credential>"}
```

Run `python -m backend.jobs.sources --once` for a deployment smoke test, or use the
Compose source worker for hourly polling. Empty configuration performs no external
calls. Batches are bounded to 100 postings / 256 KiB, HTTPS is required, redirects
are disabled, source identities/licensing are checked, and ingestion/upserts are
replay-protected. Credentials and failed upstream payloads are not audited/logged.
Map each actual portal/aggregator's licensed API into this contract; no LinkedIn,
Naukri or other partner access is implied by this interface.

## Release boundary and remaining scope

Local automated acceptance covers the full JD-fail → learning-A → JD-pass →
interview-fail → learning-B → interview-pass → ten deduplicated in-app links path,
using an offline provider, real mounted routes and SQLite migrations. It also
covers scoped access/session revocation, assessment resume/timers, mentor release,
append-only audit, job eligibility, feed replay and signed callback replay.

Verified on 14 December 2026: **518 Python tests passed**; changed Python files
passed Ruff/Black, static frontend files passed ESLint/Prettier, and Compose
configuration validated with synthetic local settings. Local browser smoke checks
confirmed the candidate sign-in screen, authenticated admin dashboard backed by
seed data, and threshold configuration controls.

The database migration and local UI checks do not prove production PostgreSQL
concurrency, provider connectivity, delivery to external recipients, load/SLA
targets, privacy compliance or authenticated live UAT. Approved production content,
provider activation, PostgreSQL RLS execution, load/SLA evidence and authenticated
live UAT remain deployment acceptance work. The messaging, recording, graphical
reports, human review/fairness and privacy/retention implementation added on
15 December 2026 is documented in [governed delivery](governed-delivery.md),
including migration 0009, environment settings, provider contracts and evidence
limits. No source code change should be described as evidence that these are
deployed or compliant.
