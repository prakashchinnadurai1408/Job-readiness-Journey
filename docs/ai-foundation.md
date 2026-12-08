# F4 AI service foundation

Implements the F4 foundation in the build pack: versioned P1–P6 prompts,
validated JSON outputs, one retry for invalid output, per-attempt audit records,
and a signed endpoint for future n8n workflows.

## Configuration

AI access is disabled by default. Configure these through the deployment's
secret manager or environment, never in source control:

- `AI_MODE=claude`
- `AI_MODEL`: an approved Claude model ID available to the deployment
- `ANTHROPIC_API_KEY`: provider credential
- `WEBHOOK_SECRET`: independent random signing secret
- `DATABASE_URL`: database migrated through revision `0002`, containing `ai_run`
  and `ai_request` (run `alembic upgrade head` before serving requests)
- `SECRET_KEY`: existing backend application configuration

The Compose backend receives these settings from the root environment.
Install the pinned dependencies in `requirements.txt` before starting it.
Do not enable external provider access until data handling is approved.

## Endpoint contract

`POST /ai/{prompt_id}`, where `prompt_id` is `P1` through `P6`.

The JSON envelope contains `input` and an optional `workflow` string (up to
100 characters). Prompt-specific input models live in `backend/ai/inputs.py`;
output models live in `backend/ai/contracts.py`. Extra fields are rejected.
The maximum request body is 262,144 bytes.

Send these headers:

- `x-webhook-timestamp`: Unix timestamp in seconds, within 300 seconds
- `x-webhook-request-id`: canonical lowercase, hyphenated UUID, unique per logical request
- `x-webhook-signature`: `sha256=` followed by the hexadecimal HMAC-SHA256

Sign the exact bytes of `timestamp + "." + request_id + "." + path + "." + body`
using `WEBHOOK_SECRET`. For example, the path is `/ai/P5`; do not include the host
or query string. Serialize the body once and send those same bytes. This replaces
the earlier signing format; callers must include the signed request ID.
For retries (including n8n retries after a lost response), preserve the request ID,
path, and exact body bytes. Refresh the timestamp and signature when necessary.

Success returns `run_id`, `prompt_id`, `prompt_version`, and `output`.
Invalid signatures return 401; unknown prompts 404; oversized bodies 413;
invalid inputs 422; missing configuration 503. Provider failure or twice-invalid
output returns 502 with `detail.route` set to `WF-14` and audit `run_ids`.
This is a routing signal, not an implemented human-review workflow.

## Retry and audit behavior

Before any provider call, an atomic database insert claims the request ID and
commits ownership. Completed duplicates return the stored HTTP status and JSON
(including failures and original run IDs), without calling the provider again.
Reusing an ID with different path/body bytes returns 409. An in-flight duplicate
returns 409 with `Retry-After: 2`; retry using the same ID, never a new one.

Claims survive restarts and have no automatic expiry. If a process crashes after
claiming or a database write fails after provider execution, that ID remains
blocked with 409 until manually reconciled. Do not delete/reclaim it or generate
a replacement ID without checking the audit and provider billing: execution may
already have occurred. Retain claims and cached results together; deleting them
removes replay protection for those IDs. Cached responses contain validated AI
output and require the same access and retention controls as `ai_run`.

Invalid JSON, schema violations, truncation, and contextual validation failures
receive exactly one retry. Transport/provider errors are not automatically
retried because request completion and billing may be ambiguous.

Each attempt commits an `ai_run` record with prompt version, model, canonical
input hash, latency, token usage when available, and validated output or a
sanitized failure marker. Inputs and invalid raw responses are not persisted.
The AI service requires a dedicated database session because it commits audits
independently of the HTTP outcome. Provider failures without usage report zero
tokens; that does not establish that no tokens were billed.

## Offline verification

Run `pytest tests/test_ai.py tests/test_ai_api.py -q` for the focused checks,
or `pytest` for the complete suite. Tests use scripted `MockClient` responses,
HTTP mock transports, and SQLite audit storage; no provider calls are made.
Mocks still run through the production output validators.

## Remaining integration and governance work

- F5 n8n workflows, actual WF-14 routing, and journey-stage integration are not
  part of this foundation. n8n is not connected to this project.
- Identity fields are disallowed, but free text can still contain personal data.
  Upstream redaction and approved data-handling controls are required before
  sending real transcripts or other candidate content to a provider.
- Question deduplication normalizes text; it does not detect semantic repeats.
- JSON schemas are supplied in the system prompt and enforced locally, not
  through provider-native structured outputs.
- Before exposing this billable endpoint beyond trusted infrastructure, add
  rate limits and spend controls; idempotency does not limit new request IDs.
- Live Claude, PostgreSQL, Docker, and n8n deployment behavior has not been
  verified by the offline tests.

Provider request format reference:
https://platform.claude.com/docs/en/api/http/messages/create
