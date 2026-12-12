# Candidate delivery API

The app mounts `backend.candidate.api.router` in `backend/app/main.py`. All
routes use canonical `db.schema_v1` tables and require HTTPS in deployment.
Configure `CANDIDATE_TOKEN_SECRET` through the platform secret manager, using
an independent, cryptographically random secret (at least 32 random bytes),
never the webhook or legacy application secret. Missing/blank configuration
returns 503; invalid/missing authentication returns 401. No token minting
endpoint is provided.

## Issuing tokens in the trusted identity tier

Only after authenticating the candidate and resolving their canonical candidate
UUID, issue this compact token (this is **not JWT**):

`v1.<payload>.<signature>`

* Payload: UTF-8 JSON, base64url encoded **without padding**.
* Claims must be exactly `aud`, `candidate_id`, `iat`, `exp`.
* `aud`: literal `candidate-delivery`.
* `candidate_id`: canonical lowercase hyphenated candidate UUID string, resolved
  by the identity service, never accepted from an untrusted client assertion.
* `iat`, `exp`: integer Unix seconds; `iat <= now < exp` and
  `0 < exp - iat <= 900`. No clock-skew allowance; synchronize issuer/API clocks.
* Signature: raw HMAC-SHA256 bytes over ASCII `v1.<payload>` using
  `CANDIDATE_TOKEN_SECRET`, base64url encoded without padding.

The verifier uses `hmac.compare_digest`. JSON duplicate/extra claims, invalid
UUIDs, noninteger times, incorrect audiences, malformed encodings and overlong
tokens are rejected. The issuer must use the exact payload bytes it signs.
Transmit as `Authorization: Bearer <token>`; never put tokens in URLs, logs,
source control, or analytics. Deliver tokens through the authenticated identity
session, keep them in memory, refresh via the identity tier, and rotate the
secret through governed configuration (rotation invalidates existing tokens).
These are bearer credentials, replayable until expiry; no per-token revocation
store is implemented. Apply gateway rate limits and avoid caching responses.

## Routes

* `GET /candidate/deliveries?limit=20&offset=0`: `{items, limit, offset}`;
  limit 1–100 and offset 0–10000. Stable newest-created-first ordering with UUID
  tie-breaker. Concurrent new inserts may shift offset pages.
* `GET /candidate/deliveries/{delivery_id}`: one owned delivery.
* `POST /candidate/deliveries/{delivery_id}/opened`
* `POST /candidate/deliveries/{delivery_id}/clicked`
* `POST /candidate/deliveries/{delivery_id}/applied`

Tracking routes need no body and return the updated delivery. They use server
time, preserve the first opened/clicked timestamps atomically, and only ever set
`applied` to true. Events are independent: clicking/applying does not fabricate
an opened event. Replays do not reset engagement. Client-supplied timestamps,
identity or applied=false values are not used.

Candidate identity comes exclusively from the bearer token, not query, path,
headers or body fields. Foreign and nonexistent delivery IDs both return 404;
all reads and updates constrain ownership via `job_match.candidate_id`.
Responses include delivery/channel/timestamps/engagement, match score/reason/gaps,
and job title/company/location/URL/skills, not candidate PII or other candidates'
records. Retrieval does not implicitly mark a delivery opened. Successful and
authentication-error responses use `Cache-Control: no-store`.

Run focused regression tests with `pytest tests/test_candidate_delivery.py -q`.
