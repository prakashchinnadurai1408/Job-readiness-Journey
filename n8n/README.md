# Journey automation handoff (F5)

## Generate and verify

Run from the project root:

```
python n8n/build_workflows.py
pytest tests/test_automation.py tests/test_n8n_workflows.py n8n/test_workflows.py tests/test_migrations.py -q
node n8n/test_verification.js
python n8n/simulate.py
```

The generator writes fourteen inactive exports under `n8n/workflows/`, synthetic
fixtures under `n8n/fixtures/`, and `n8n/journey.postman_collection.json`.
Generation is deterministic and contains no secrets. Offline tests do not prove
live n8n import, PostgreSQL operation, or external delivery.

## Setup and activation gates

1. Apply Alembic migrations through revision 0003 before starting the backend.
   Startup `create_all` is not a substitute for migrations. Use a fresh canonical
   F5 journey; legacy F3 records/endpoints are not a compatible automation runner.
2. Configure matching private `WEBHOOK_SECRET` values in backend and n8n, and a
   trusted `BACKEND_URL` origin in n8n. Never put credentials in exported files.
3. An administrator must connect n8n through Connectors → n8n before deployment.
   Import the exports without activating them.
4. Permit built-in `crypto` for Code nodes/task runners
   (`NODE_FUNCTION_ALLOW_BUILTIN=crypto` where applicable). Permit environment
   reads only under the bank's approved policy.
5. Bind PostgreSQL credential reference id/name `journey-readonly`, with SELECT
   only on `journey` and `learning_plan`. Use TLS/private networking and n8n access
   controls. Configure each workflow's Error Workflow setting with the deployed
   WF-14 ID.
6. Complete live contract and security smoke tests before approval to activate.
   Review schedule pagination/capacity first: each query is capped at 100 rows,
   without a production pagination cursor.

Execution success/error/manual payload saving is disabled. Wait nodes still
persist suspended state; protect/encrypt the n8n database and backups and apply
approved retention and pruning policies.

## Signed forwarding contract

Public production webhook: `POST /webhook/journey/wf-xx`.
Backend receipt: `POST /automation/WF-XX`.
Always sign the **backend path**, not the public webhook path.

Envelope keys are exactly `event`, `journey_id`, `data`. Journey ID is a canonical
lowercase UUID or null; data is an object. Maximum body size is 262144 bytes.

```
x-webhook-timestamp: <epoch seconds within 300 seconds>
x-webhook-request-id: <canonical lowercase UUID>
x-webhook-signature: sha256=<lowercase HMAC-SHA256 hex>
message = timestamp + '.' + request_id + '.' + backend_path + '.' + EXACT_BODY_BYTES
```

The verifier reads Webhook binary `data`, rejects invalid UTF-8, uses constant-time
signature comparison, and validates the envelope. HTTP forwards byte-equivalent
UTF-8 and original signing headers without reserializing JSON. Backend status/body
are returned to the caller; transport errors become 502. Redirects and automatic
node retries are disabled. The backend owns atomic durable replay protection,
state transitions, assignments, and all numerical decisions.

For an identical retry, preserve request ID, body and path, with a fresh timestamp
and signature. A new operation requires a new ID; never change a body under an
existing ID.

## Workflow catalogue

| Workflow | Event | Backend behavior |
|---|---|---|
| WF-01 | candidate.registered | Onboard existing candidate |
| WF-02 | psychometric.submitted | Store score maps and fit_score; recommendations pending |
| WF-03 | role.selected | Select role; return JD stage_attempt_id |
| WF-04 | jd.scored | One seq 1/2 score per request; backend evaluates gate |
| WF-05 | learning.assign | Assign track A; one delayed retry request |
| WF-06 | interview.assign | Return interview stage_attempt_id; scenarios pending |
| WF-07 | interview.scored | One seq 1/2 score per request; backend evaluates gate |
| WF-08 | learning.assign | Assign track B; one delayed retry request |
| WF-09 | learning.completed / retry.requested | Record progress or check retry eligibility |
| WF-10 | readiness.requested | Compute snapshot |
| WF-11 | jobs.requested | Role-fit gate; deterministic top-ten catalogue matches |
| WF-12 | dispatch.requested | Persist deduplicated weekly in-app delivery records |
| WF-13 | nudge.requested | External nudges pending |
| WF-14 | workflow.failed | Manual reconciliation required |

Gate IF nodes only annotate backend decisions; they do not duplicate assignments.
WF-09 daily, WF-11 Monday weekly, and WF-13 daily run at 08:00 UTC. Parameterized
read-only queries discover candidate IDs. WF-09 also selects completed plan IDs
and emits `retry.requested`; backend rechecks completion, cooloff, and cycle limits.
WF-05/08 wait five minutes once, preserving returned plan_id, then submit the same
retry event to WF-09. This is not a status read or a completion claim; premature
requests are rejected. There is no unauthenticated resume URL.

WF-14 sends only `workflow.failed`, null journey_id and empty data. It deliberately
does not send error messages, stacks or execution payloads. Its receipt/event log
is not a correlated failure audit: operators must reconcile failures manually.
No external LMS, assessment, email or job provider is live.

Job matching uses postings already ingested into `job_posting`; it does not fetch
or verify feed licensing. Ranking weights role-skill coverage (50%), target-role
 title (40%) and exact normalized candidate location (10%). Ties use posting UUID.
Cross-portal duplicates share normalized company, title and location. WF-12
rechecks current eligibility and records at most ten `in_app` deliveries per
candidate per UTC Monday-based week. Repeated dispatch requests do not redeliver
those postings during that week. These are database inbox records, not proof of
email, WhatsApp or UI notification delivery. Experience and salary expectations,
feed ingestion and engagement tracking remain unimplemented.

## Assessment evidence and targeted learning

WF-04 accepts optional `skill_scores`: a nonempty list of up to 200 objects with
`skill_id`, `score`, and optional `max_score` (default 100). Skills must belong to
the selected role and appear once per submission. Values must be finite numbers
from 0 to 100, with at most three decimal places; the maximum must be positive
and the score cannot exceed it. Explicit null evidence is rejected.

WF-07 accepts optional `dimensions`, `rubric_version`, and `model_version` together.
Dimensions must contain exactly `knowledge`, `problem_solving`, `communication`,
`STAR`, and `presence`, each with a 0–100 `score` and nonblank `evidence` text
(up to 10000 characters). Version strings must be nonblank and at most 200
characters. The overall score must match the weighted rubric within 0.01;
weights are 30%, 25%, 20%, 15%, and 10%, respectively. Evidence is stored as
supplied; this endpoint does not verify quotations against a transcript.

Both contracts retain compatibility with score-only submissions. Invalid evidence
rolls back the assessment and journey changes atomically. Evidence is persisted in
canonical child tables; it does not replace the existing numerical gate rules.

WF-05/08 rank modules by ascending mean normalized skill score from the relevant
JD attempt. Track B uses the latest closed JD attempt because interview dimensions
are not skill identifiers. Unmeasured skills follow measured skills; role-skill
weight breaks equal-score ties, then module UUID provides stable ordering. Without
skill evidence, UUID ordering is preserved. Allocation retains exact target hours
(including a partial final module), catalogue-capacity checks, and plan reuse.

## Simulator, fixtures and Postman

`python n8n/simulate.py` validates and prints fixtures offline, without a secret.
`--sign` signs one event using the environment secret. Only `--send --base-url
<origin>` permits one request; `--target backend` selects direct backend instead
of the n8n webhook. Redirects are refused. Select an event with `--index`; override
journey/plan IDs with `--journey-id` and `--plan-id`. Edit fixture copies for stage
attempts, catalogue IDs and plan item IDs. Never log signed production requests.

Fixtures are synthetic contracts, not seeds or an automatic end-to-end runner.
Precreate candidate, active role, role skills, question banks, two JD definitions
(seq 1/2), modules and thresholds. Replace journey_id after WF-01, stage_attempt_id
after WF-03/WF-06, and plan/item IDs after assignment. Learning completion needs
actual progress items; retry additionally needs cooloff eligibility. The track B
example is a separate failed-interview scenario, not a continuation of track A.

Import the Postman collection and privately set WEBHOOK_SECRET, N8N_URL and
journey_id. Replace synthetic IDs. There is one editable sample per workflow;
WF-04/07 require separate seq 1 and seq 2 requests, WF-09 has completion and retry
variants in the fixtures. The script signs resolved raw bytes and saves
`receipt_WF-XX` plus its `_hash`. Clear both variables before a new operation
(including the second score), but retain them for identical retries.

## References

- https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.webhook/
- https://docs.n8n.io/code/builtin/current-node-input/
- https://docs.n8n.io/hosting/configuration/configuration-examples/modules-in-code-node/
- Local build pack, `db/schema_v1.py`, `backend/automation/service.py` and API.
