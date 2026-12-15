# Governance status

Updated 15 December 2026. The previous source-review gaps are superseded by
[journey delivery](journey-delivery.md) and the
[governed delivery implementation and runbook](governed-delivery.md).

The canonical APIs now enforce administrator authentication and candidate/staff
ownership. Migration 0009 adds the opt-in message outbox, recording storage,
human score reviews, private data vault, privacy/retention operations, scoped
exports, subscriptions, fairness monitoring and embedding configuration.

Production acceptance is still open: apply migrations, supply approved content
and provider credentials, run PostgreSQL role/RLS verification, test real media
and delivery, and measure the agreed load/SLA targets. Encryption and privacy
controls require deployment review and a complete legacy data inventory; source
changes and local tests do not establish legal compliance. Live services remain
unconnected in accordance with the request for API provision only.
