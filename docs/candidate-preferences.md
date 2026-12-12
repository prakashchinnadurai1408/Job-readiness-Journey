# Candidate preferences

`GET /candidate/preferences` and `PUT /candidate/preferences` use the existing
candidate bearer-token verifier (`candidate_identity`). Token issuance remains
with the identity tier; no credentials belong in request bodies. Candidate IDs
come only from verified claims, never query parameters or headers supplied as
identity overrides. Existing `/candidate/deliveries` URLs are unchanged.

GET returns default empty preferences when the authenticated candidate exists
but has not saved preferences. Unknown candidates receive 404. GET does not
create a preference row. Both endpoints return `Cache-Control: no-store`.

PUT replaces the whole preference document; omitted fields reset to defaults.
Example:

```json
{
  "experience_months": 24,
  "preferred_locations": ["Chennai", "Remote"],
  "employment_types": ["full_time", "contract"],
  "minimum_salary": "500000.00",
  "currency": "INR"
}
```

- `experience_months`: nullable integer, 0–1200; booleans and strings rejected.
- `preferred_locations`: at most 20 nonblank strings, each 1–200 characters.
- `employment_types`: at most four entries, from `full_time`, `part_time`,
  `contract`, `internship`.
- `minimum_salary`: nullable finite nonnegative decimal; returned as a JSON
  string to preserve decimal representation.
- `currency`: nullable uppercase three-letter currency code. Salary and currency
  must either both be present or both be null.
- Extra fields and coercions of other field types are rejected (422).
- Request bodies are streamed with a 16 KiB maximum (413).

Storage uses `db.schema_v5.candidate_preference`, keyed by the candidate FK.
PUT checks candidate existence and updates/inserts within one transaction.
Competing inserts, serialization failures and database-lock conflicts return
409 with no partial write; clients may retry the complete PUT. Other write-side
storage availability failures return 503. There is no optimistic version/ETag:
serial successful replacements follow last-write-wins semantics.

The candidate router composes the preference router through dependency
injection, preserving `api.candidate_identity` for existing integrations and
avoiding a circular authentication import. No changes to main are necessary.

Run focused coverage after schema v5 and its fixture integration are available:

```
pytest tests/test_candidate_preferences.py tests/test_candidate_delivery.py -q
```
