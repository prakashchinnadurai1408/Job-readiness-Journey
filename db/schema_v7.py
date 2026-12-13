"""Durable event inbox; processing claims are never automatically reclaimed."""
import sqlalchemy as sa

metadata = sa.MetaData()
event_inbox = sa.Table(
    "event_inbox", metadata,
    sa.Column("id", sa.String(36), primary_key=True),
    # Exact authenticated bytes (UTF-8 JSON), retained unchanged for replay checks.
    sa.Column("payload", sa.Text, nullable=False),
    sa.Column("payload_hash", sa.String(64), nullable=False),
    sa.Column("status", sa.String(24), nullable=False, server_default="pending"),
    sa.Column("status_code", sa.Integer),
    sa.Column("outcome", sa.JSON),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.current_timestamp()),
    sa.Column("claimed_at", sa.DateTime(timezone=True)),
    sa.Column("finished_at", sa.DateTime(timezone=True)),
    sa.CheckConstraint(
        "status IN ('pending', 'processing', 'succeeded', 'failed', 'reconciliation')",
        name="event_inbox_status"),
    sa.CheckConstraint("length(payload_hash) = 64", name="event_inbox_hash"),
)
sa.Index("ix_event_inbox_pending", event_inbox.c.status, event_inbox.c.created_at,
         event_inbox.c.id)
