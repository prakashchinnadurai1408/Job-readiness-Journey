# Journey automation handoff

## Coordinator: required generation and verification

Only `n8n/` was changed. Local command execution was declined for this parallel
part; **generated JSON artifacts and test results are not yet available**.
Run these commands from the project root after merging:

```
python n8n/build_workflows.py
pytest n8n/test_workflows.py -q
node n8n/test_verification.js
python n8n/simulate.py
```

The generator writes exactly:
- `n8n/workflows/WF-01.json` through `WF-14.json` (all `active: false`).
- `n8n/fixtures/happy-path.json`, `learning-and-failure.json`, `prerequisites.json`.
- `n8n/journey.postman_collection.json` (Postman collection v2.1).

Generation is deterministic; no timestamps, secrets, exported credential values,
or live execution IDs are included. Tests generate artifacts in a temporary directory
and compare any materialized checkout exports with those generated artifacts.
Passing these source tests does not replace materializing the required JSON exports.
No n8n connection is configured; live import/execution has not been verified.
Use Connectors → n8n for administrator configuration before deployment.

## Authentication and forwarding contract

Public production webhook: `POST /webhook/journey/wf-xx`.
Backend canonical receipt: `POST /automation/WF-XX`.
**Always sign the backend path, NOT the public webhook path.**

Envelope keys are exactly `event`, `journey_id`, `data`; event is a nonempty
string, journey_id is a canonical lowercase UUID or null, data is an object.
Use UTF-8 JSON. The maximum incoming body is 262144 bytes.

```
x-webhook-timestamp: <integer epoch seconds, within 300 seconds>
x-webhook-request-id: <canonical lowercase UUID>
x-webhook-signature: sha256=<lowercase hex HMAC-SHA256>
message = timestamp + '.' + request_id + '.' + backend_path + '.' + EXACT_BODY_BYTES
```

Verification reads the Webhook node binary `data` buffer, uses Node crypto
`timingSafeEqual`, rejects non-roundtrippable UTF-8, and validates the envelope
before HTTP. HTTP sends the same body string (byte-equivalent UTF-8) and the
same three signature headers to the backend. It does not reserialize JSON.
Backend response body/status are returned through Respond to Webhook; invalid
requests are not immediately acknowledged with 200. Transport failures become
502. Redirects and node retries are disabled. Backend owns durable replay,
ID/path/body binding, state transitions, assignments, gate evaluation and side
effects. Retry an identical operation with the same request ID/body/path and a
fresh timestamp/signature. Never retry a changed body under the same ID.

## Deployment prerequisites

- Set private environment `WEBHOOK_SECRET` and trusted `BACKEND_URL` on n8n.
  BACKEND_URL is the backend origin, not a user-controlled URL or path prefix.
- Permit Node built-in `crypto` in the Code-node/task-runner configuration
  (`NODE_FUNCTION_ALLOW_BUILTIN=crypto` where applicable). Allow Code nodes to
  read these environment values under the bank's administrator-approved policy.
- Bind PostgreSQL credential reference **id/name `journey-readonly`**; it must
  have only SELECT on the required tables, never write privileges.
- Use TLS/private networking and n8n access control. No credentials are embedded.
- Set each source workflow's Error Workflow setting to the deployed WF-14 ID
  after import; exported workflows cannot know that installation-specific ID.
- Activate only after backend contract, credentials and smoke tests are approved.
  Active production webhooks are unavailable while these exports stay inactive.
- Execution success/error/manual payload saving is disabled. Wait nodes still
  persist execution state while suspended; protect/encrypt the n8n database,
  backups, and runner access and apply approved retention/pruning policies.

## Workflow/event catalogue

| Workflow | Primary event | Behavior delegated to backend |
|---|---|---|
| WF-01 | candidate.registered | Onboard existing candidate; return journey ID |
| WF-02 | psychometric.submitted | Record psychometric results/recommendations |
| WF-03 | role.selected | Select role and assign JD assessments |
| WF-04 | jd.scored | Two scores; INTERVIEW vs learning/pending IF branch |
| WF-05 | learning.requested | Track A; one delayed status check |
| WF-06 | interview.requested | Interview assignment |
| WF-07 | interview.scored | Two scores; ROLE_FIT vs learning/pending IF branch |
| WF-08 | learning.requested | Track B; one delayed status check |
| WF-09 | learning.completed / learning.status.requested | Loop/status controller |
| WF-10 | readiness.requested | Compute readiness snapshot |
| WF-11 | jobs.requested | Match jobs, with weekly schedule |
| WF-12 | jobs.dispatch.requested | Pending/blocked external delivery |
| WF-13 | reminder.requested | Pending/blocked reminder, daily schedule |
| WF-14 | workflow.failed | Sanitized audit event |

The backend automation endpoints were absent at the last inspection; the
coordinator must reconcile these event/data names with the backend agent.
Gate IF nodes expect a top-level response `decision` string. They annotate the
backend outcome only, not trigger duplicate assignments. No external email,
LMS, assessment provider or job delivery integration is claimed to be live.

WF-09 daily / WF-11 Monday weekly / WF-13 daily run at 08:00 UTC. Each uses a
fixed parameterized SELECT against actual `journey` / `learning_plan` schema,
returns IDs only (100-row safety cap), and signs a separate per-journey event.
The backend must recheck eligibility; schedules are discovery, not authority.
The cap is intentionally not an unbounded production paginator; review capacity
and pagination before enabling for a larger cohort.
WF-05/08 wait five minutes once after successful receipt, then sign a new
`learning.status.requested` POST to WF-09's backend endpoint. This is a bounded
status read, not a completion claim or an unauthenticated resume URL.
WF-14 Error Trigger emits only allowlisted workflow ID, fixed code and source;
no execution dump, message, stack, transcript or arbitrary error data is sent.

## Offline simulator and Postman

`python n8n/simulate.py` validates and prints synthetic fixtures without network
or a secret. `--sign` signs one selected event offline using environment secret.
Only `--send --base-url <origin>` enables ONE urllib request; `--target backend`
selects direct backend instead of public webhook. Redirects are refused.
Use `--index`, `--journey-id`, `--plan-id`, and `--request-id` as needed.
Do not log signed production requests. No automatic end-to-end send is attempted.

Fixtures require a precreated candidate, active role, role skills, two JD defs
(seq 1/2), question banks, learning modules and thresholds. Their deterministic
synthetic IDs are in prerequisites.json; they do not seed the DB. Replace the
journey ID with onboarding's actual response before subsequent sends. The happy
path includes onboarding, psychometric, role selection, two JD scores, interview
assignment, two interview scores and readiness. Track B in the other fixture is
explicitly a separate failed-interview scenario, not a valid continuation of A.

Import the generated Postman collection. Set WEBHOOK_SECRET privately in the
local environment; set N8N_URL and journey_id and replace catalogue/plan IDs.
The pre-request script resolves and updates the exact raw body, signs the backend
path, and stores `receipt_WF-XX` plus a body hash for safe retries. Clear both
receipt variables for a genuinely new operation. No secret environment export
is provided. Postman is not an automatic stateful end-to-end runner.

## Sources inspected

- https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.webhook/
- https://raw.githubusercontent.com/n8n-io/n8n/master/packages/nodes-base/nodes/Webhook/Webhook.node.ts
- Local build pack (workflow catalogue), db/schema_v1.py (SQL columns/states),
  backend/ai/api.py (canonical HMAC protocol).
