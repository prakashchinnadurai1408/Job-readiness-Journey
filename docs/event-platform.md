# Internal event platform operations

## Deployment model

The default Compose platform uses PostgreSQL-backed events and an internal Python
worker, not n8n. The `backend` and `event-worker` services build the same backend
image; the worker runs `python -m backend.events.worker`. Both receive the same
`DATABASE_URL`, `GEMINI_API_KEY`, and `ANTHROPIC_API_KEY`. Only the HTTP backend
receives the dedicated administrative and event bearer tokens.

Redis has been removed because no remaining service consumes it. MinIO and
Metabase remain. Files under `n8n/` and older n8n/AI setup documents are historical
reference only, not instructions for the default deployment. Do not deploy those
workflows alongside the internal worker: duplicate orchestration can duplicate
side effects.

The event API and internal worker are implemented in `backend/events/`. Apply
migrations through `0007` before use; these include the persisted Admin Journey
LLM configuration and event inbox.

## Initial setup

1. Copy `.env.example` to `.env` at the repository root. Keep `.env` out of source
   control and restrict filesystem access. In production, inject credentials from
   the platform secret manager instead.
2. Supply independent random secrets (at least 32 random bytes each) for
   `SECRET_KEY`, `ADMIN_API_TOKEN`, and `EVENT_PUBLISH_TOKEN`. Set the required
   PostgreSQL, MinIO, and Metabase credentials. Do not reuse a provider key or JWT
   signing secret as an API token.
3. Set `DATABASE_URL` to the PostgreSQL service and match its database/user/password
   to `POSTGRES_*`. Percent-encode special characters in URL credentials. The
   template's `postgres` hostname is internal to Compose, not the host machine.
4. Set `GEMINI_API_KEY` for Gemini and `ANTHROPIC_API_KEY` if an approved Anthropic
   fallback will be configured. These are credentials only, not model selectors.
5. Validate, build, and migrate **before** starting API traffic or the worker:

   ```sh
   make config
   docker compose --env-file .env -f infra/compose.yaml build backend event-worker
   make migrate
   make up
   ```

   `make config` validates quietly to avoid printing resolved secrets. Migration
   runs start PostgreSQL as a dependency. On upgrades, stop publishers and the
   worker first and take a database backup; service health does not prove the
   schema is current. Do not start a worker against an unmigrated database.
6. Configure the approved LLM policy through the admin endpoint below, then submit
   a synthetic event and confirm its stored outcome and worker logs before
   allowing real candidate data.

Ports remain bound to loopback. Use an authenticated HTTPS ingress outside local
development, restrict access to administrative routes, and apply request limits
and spend controls. Never log Authorization headers or provider credentials.

## LLM configuration: admin database only

Use `/admin/journey/llm-config` with:

```http
Authorization: Bearer <ADMIN_API_TOKEN>
```

Use the deployed endpoint's schema/admin UI to select the approved Gemini model,
enable provider access, and configure the approved fallback provider/model.
Provider selection, model IDs, enablement, and fallback policy belong exclusively
to the persisted admin LLM configuration. Do not set `AI_MODE` or `AI_MODEL`;
neither is supplied by the default deployment. A credential being present does
not authorize enabling a model. The Admin Journey LLM Config page loads and saves
this policy using GET/PUT on the endpoint above. Credentials stay server-side;
the page stores only approved credential references.

The worker and backend must access the same configuration database and receive
credentials for every configured provider. Missing/disabled/invalid configuration
must fail closed, not silently choose a model. Fallback is governed by the admin
policy; it is not permission to replay an ambiguous provider call. Approve data
handling for both providers before enabling fallback with candidate content.

## Events API contract

New publications return HTTP 202 after committing the event. Exact replays return
HTTP 200; reusing an ID with different request bytes returns HTTP 409. Preserve
the original JSON bytes, including whitespace, when retrying a publication.
Requests larger than 262144 bytes are rejected.

`POST /events` requires:

```http
Authorization: Bearer <EVENT_PUBLISH_TOKEN>
Content-Type: application/json
x-event-id: <UUID generated once for this logical event>
```

The JSON envelope has `workflow_id`, `event`, `journey_id`, and `data`:

```json
{
  "workflow_id": "<supported workflow identifier>",
  "event": "<supported event name>",
  "journey_id": "<existing journey UUID>",
  "data": {}
}
```

Replace placeholders with identifiers and payloads supported by the backend's
workflow contract. Persist the UUID before sending. On a lost HTTP response,
resubmit only the same logical event with the same `x-event-id` and unchanged
payload; never generate a fresh ID to bypass an unresolved claim. Reusing an ID
for different content must be rejected. Acceptance means durable receipt, not
successful workflow completion.

`GET /events/{id}` uses the same `Authorization: Bearer <EVENT_PUBLISH_TOKEN>`
header, with the event UUID in the path. Poll this endpoint for the stored state
and outcome. Do not substitute `ADMIN_API_TOKEN`, JWTs, or historical n8n HMAC
secrets. Treat event data and results as sensitive candidate records.

## Worker recovery and reconciliation

Inspect service state and logs with:

```sh
docker compose --env-file .env -f infra/compose.yaml ps
docker compose --env-file .env -f infra/compose.yaml logs --tail=100 event-worker
```

The worker has no HTTP listener, so the shared image's HTTP healthcheck is disabled
for that service. A running container alone does not demonstrate queue progress;
monitor pending-event age, failures, unresolved claims, and database connectivity.

Claims fail closed. A crash after claiming an event or calling a provider can
leave an unresolved claim, even when the provider executed or billed the request.
Restarting the worker must not expire/reclaim it or automatically retry it. An
infrastructure restart is not authorization to repeat business side effects.

For an unresolved claim, pause affected publishing/processing, record the event
UUID, inspect its stored status, workflow/audit records, and provider execution or
billing evidence. Reconcile with an authorized operator before any recovery.
Do not delete claims, edit claim state ad hoc, create replacement IDs, or replay
requests merely to unblock processing. Where completion cannot be established,
keep the claim blocked and escalate; there is no automatic retry or documented
force-retry command. Record the evidence and approved resolution in the incident.

Back up events, claims, results, and AI audit/configuration records consistently.
Deleting idempotency records removes replay protection. `make down` preserves
volumes; do not use volume deletion as a recovery technique. When replacing an
older stack, remove stopped n8n/Redis containers only after checking for in-flight
work, and retain their historical volumes/backups under the retention policy.
