# Governed delivery and remaining integration provisions

Updated 15 December 2026. This release implements the remaining application
features below. Provider connections are provisioned, disabled by default, and
must use approved services. No production deployment or compliance attestation
is implied by a Git commit or local acceptance test.

| BRD area | Implemented | Deployment acceptance still required |
| --- | --- | --- |
| FR-11/13 voice and video | Browser recording with separate consent; encrypted bounded chunk storage; owned playback/range requests; transcript gateway and reconciliation; browser question narration. Text interview submission remains the assessment record. | HTTPS, approved microphone/camera permissions, real media codecs and STT quality. Transcripts must be reviewed and entered in the written answers; no inference of body language from a recording. |
| FR-17 human review | Candidate dispute, mentor/admin evidence inspection, immutable original AI scores, separate human rubric correction, progression hold, gate/readiness recalculation, archived/rebuilt learning plans. | Assign review owners and resolve production cases under the institution's process. |
| FR-18/21/22 analytics | Candidate attempt charts; institution/batch/branch/role filters; anonymous cohort references; PDF charts and real Excel workbooks; opt-in weekly TPO email reports. | Reconcile representative production cohorts and email attachments; validate large-cohort report latency. |
| FR-24 embeddings | Approved embedding gateway/model policy, bounded responses, model/content-aware cache, cosine plus rules ranking, durable generation receipts and audit metadata. | Approve and configure a provider, benchmark relevance and cost on a representative licensed catalogue. |
| FR-25/26/29 messaging | Opt-in email/WhatsApp outbox, state updates, jobs, retries, receipt callbacks, explicit uncertain-outcome reconciliation, subscription withdrawal. | Approved SMTP/WhatsApp templates, gateway credentials and end-to-end delivery/engagement tests. SMTP acceptance does not establish recipient delivery or read. |
| FR-27 feedback | Candidate relevance buttons; negative feedback excludes a job and positive feedback adjusts its rule score at the next refresh. | Measure ranking improvement; this is a deterministic feedback signal, not trained-model retraining. |
| Privacy and fairness | Encrypted PII vault and identity lookup, encrypted private events/AI receipts, explicit recording/communication/demographic consent, suppression of small fairness groups, reviewed erasure, recording/event retention. | Approve retention/legal basis, secret custody and backups, validate legacy data inventory and privacy/security controls. Descriptive group means are not a statistical fairness certification. |
| Database scope | PostgreSQL FORCE RLS policies, transaction-local verified identity, scoped underlying views and a verification script. SQLite continues to use endpoint authorization. | Run the real PostgreSQL test with the non-owner application role; production owner, superuser and BYPASSRLS credentials must not serve application traffic. |

## Release sequence

1. Back up the intended database and recording volume. Stop application traffic
   and workers for the migration/private-data backfill.
2. As the migration owner, run `python -m alembic upgrade head`. Revision 0009
   creates the extension tables and PostgreSQL policies. PostgreSQL 15+ is needed
   for `security_invoker` views. Do not change frozen revisions 0001–0008.
3. Provision a separate application role using the reviewed example
   [provision_app_role.sql](../infra/provision_app_role.sql). Set its password in
   deployment secrets, grant future table privileges after future migrations,
   and point application/worker `DATABASE_URL` at that role. Migration credentials
   stay separate. The Compose bootstrap `POSTGRES_USER` is a superuser and is
   unsuitable for production application traffic.
4. Configure `DATA_ENCRYPTION_KEYS` as a JSON map of key ID to Fernet key,
   `DATA_ENCRYPTION_PRIMARY`, and an independent stable `PII_LOOKUP_SECRET`
   of at least 32 characters. Set `REQUIRE_DATA_ENCRYPTION=true` and
   `REQUIRE_DATABASE_RLS=true` in production. Never commit keys. Keep old keys
   readable during rotation and for retained backups; new writes use the primary.
   Changing the lookup secret requires a separate identity migration.
5. For existing data, run `python -m backend.governance.privacy backfill` under
   service credentials with the full key ring. This masks canonical contact data,
   encrypts legacy transcripts/private receipts, indexes event ownership and
   revokes old account sessions. Legacy AI runs without ownership metadata need
   a deployment data inventory before claiming candidate erasure coverage.
6. Run `python -m scripts.verify_postgres_rls` with the actual application
   credentials. It rejects superuser/BYPASSRLS roles, checks candidate/institution,
   anonymous and worker scope, and rolls back its synthetic fixtures.
7. Start the backend and event/job-source/delivery/media workers from
   [Compose](../infra/compose.yaml). Backend and media worker share the persistent
   recording volume at `MEDIA_ROOT`; UID 10001 must be able to write it.
   All processes reading private records need the same key ring and lookup secret.
8. Approve real content and configure providers below. Leave feature flags false
   until the intended integration is approved. Run authenticated UAT on the
   deployed frontend, API, database and workers.

The application database connection is server-only. RLS settings are installed by
the trusted backend, not accepted from browser headers. Service workers are
intentionally privileged across institutions. Do not give raw database credentials
to candidates, staff browsers, public BI clients or an unscoped Metabase instance.
The policies supplement endpoint authorization and do not isolate a compromised
trusted backend. TLS, database/volume/backup encryption and secret rotation remain
deployment controls; field encryption here does not encrypt every score/master row.

## Configurable provider contracts

### Email and WhatsApp

Candidate consent is managed at `/candidate/communication-preferences`. Staff
weekly PDF reports require the TPO's `/staff/report-subscription` opt-in. The
scheduler deduplicates by UTC Monday week, rather than sending repeated reports
on restarts. SMTP uses STARTTLS and optional authentication. Configure
`SMTP_HOST`, `SMTP_PORT`, `SMTP_FROM`, `SMTP_USER`, `SMTP_PASSWORD`.

The approved HTTPS WhatsApp gateway takes `Authorization: Bearer ...` and
`Idempotency-Key: <outbox UUID>`, with JSON:

```json
{"to":"+<E164>","text":"...","template":"job_readiness_update","delivery_id":"<UUID>"}
```

It returns `{"message_id":"<provider receipt>"}`. Configure
`WHATSAPP_GATEWAY_URL` and `WHATSAPP_GATEWAY_TOKEN`; set `DELIVERY_ENABLED=true`
only for the approved sender. The gateway maps the neutral template identifier to
an approved provider template. Known rejections cancel; explicit rate/connect
rejections retry with a bound; transport/acceptance uncertainty permanently holds
for reconciliation. Missing configuration does not spend retry attempts.

Signed `POST /integrations/delivery-receipts` uses the same exact path/body HMAC
and UUID/timestamp headers as the existing integration callbacks. Envelope:

```json
{"event":"delivery.receipt","journey_id":null,"data":{"outbox_id":"<UUID>","provider_event_id":"<unique ID>","provider_reference":"<receipt>","status":"delivered"}}
```

Statuses: `accepted`, `delivered`, `read`, `failed`. Replays are stable; changing a
receipt under an existing provider event ID returns 409. Unsubscribed/cancelled
deliveries are never resurrected. Provider events are retained separately;
cohort sent counts mean provider acceptance. Candidate link/open/application
events remain separately recorded. Operators can resolve stranded `processing`,
`reconciliation` or `failed` items in the admin governance screen; a confirmed
sent decision requires a provider reference. Never restart ambiguous sends blindly.

### Recording and transcription

Recordings require configured encryption, consent, an active owned interview and
WebM/Ogg media. Upload chunks are sequential/idempotent, at most 192 KiB each and
25 MiB total; the browser caps recording at five minutes. Upload sessions close
after 30 minutes. Playback requires candidate authentication, never a public blob
URL. Encryption keys and plaintext recordings are not returned in metadata.

Configure `TRANSCRIPTION_GATEWAY_URL`, `TRANSCRIPTION_GATEWAY_TOKEN` and
`TRANSCRIPTION_ENABLED=true`. The HTTPS endpoint receives multipart `recording`
with MIME type, bearer authentication and recording UUID idempotency key; it
returns `{"transcript":"..."}` (maximum 50,000 characters, bounded response).
The worker claims durably before sending. Uncertain results require a confirmed
transcript or cancellation at `/governance/transcriptions/{id}/resolve`; no automatic
billable retry occurs. Expired and abandoned uploads are cleaned by the media
worker; unresolved provider work is retained for operator reconciliation.

### Embeddings

The administrator sets `/governance/embedding-policy` with `enabled`, approved
HTTPS `endpoint`, `model`, and `semantic_weight` (0..1; default .3). Keep
`EMBEDDING_GATEWAY_TOKEN` in event-worker secrets. Request JSON is
`{"model":"...","texts":["..."]}`; response is
`{"model":"...","vectors":[[0.1,0.2]]}`. The batch is at most 51 texts,
with consistent finite nonzero vectors of dimension 2..4096. The eligible pool
still passes rules, freshness, licensing and candidate preferences. Cosine
relevance reorders at most 50 eligible jobs into the top ten. Gateway adapters
should preserve idempotency and pin model versions.

## Privacy operations and evidence limits

Admin governance exposes recording/private-event retention, consent version,
minimum fairness group size, delivery/transcription reconciliation, reviews and
privacy requests. Candidate erasure revokes accounts and removes private contact
and assessment content; unresolved events, AI, messages or transcription block
execution until reconciled. Recordings are marked for physical deletion by the
media worker. Terminal IDs/hashes and minimal score/audit records remain so
erasure cannot cause a workflow or provider charge to execute again. This is
reviewed private-content erasure, not deletion of every linked audit/score row.
Do not enter unnecessary personal data in audit reasons.

`python -m backend.governance.privacy expire` can also run private-event retention
on demand. The media worker runs it periodically. Private event payloads and
cached AI results are redacted after the configured period while tombstone
receipts remain. Score/rubric retention and backup expiry require the institution's
approved records policy. A privacy officer must verify the complete data inventory,
including historical unscoped provider runs and external provider copies.

Local tests cover migrations, ownership, encryption/backfill, outbox consent and
reconciliation, report exports, human score holds/corrections, recording chunks,
mocked transcription, semantic contract checks and scoped subscriptions. Browser
smoke checks cover the seeded admin report and governance navigation. No live
camera/microphone capture, real recipient delivery, production PostgreSQL RLS,
provider quality, 5,000-concurrent-user capacity, availability SLA, restore drill or
legal compliance has been verified in this environment. Docker's Linux engine was
unavailable during this release. The bounded read-only
`python -m scripts.load_readiness` harness records latency/error measurements
using `LOAD_TEST_TOKEN`; it is not a full multi-user journey or provider load test.

## Verification recorded for this release

- Full Python suite: 523 passed before the final additions; affected-area rerun:
  109 passed. Expanded final governance suite: 8 passed. The final fairness
  withdrawal check also passed. These counts overlap and must not be added.
- Changed Python files: Ruff and Black. Frontend: ESLint and Prettier.
- Compose configuration validated with synthetic settings; no containers deployed.
- Local browser: seeded admin report/governance controls and authenticated
  candidate consent/review screen, with no reported JavaScript errors.
- PDF: generated from 200 synthetic candidates and visually inspected after rendering.
