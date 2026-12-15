"""Governed delivery, reporting, media and privacy extensions."""

import sqlalchemy as sa
from db import schema_v1 as t
from db.schema_v8 import account

metadata = sa.MetaData()


def table(name, *columns):
    from uuid import uuid4

    return sa.Table(
        name,
        metadata,
        sa.Column("id", sa.Uuid, primary_key=True, default=uuid4),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, default=t.now
        ),
        *columns
    )


preference = sa.Table(
    "communication_preference",
    metadata,
    sa.Column("candidate_id", sa.ForeignKey(t.candidate.c.id), primary_key=True),
    sa.Column("email", sa.Boolean, nullable=False, default=False),
    sa.Column("whatsapp", sa.Boolean, nullable=False, default=False),
    sa.Column("policy_version", sa.String(100), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, default=t.now),
)

account_private = sa.Table(
    "account_private",
    metadata,
    sa.Column("account_id", sa.ForeignKey(account.c.id), primary_key=True),
    sa.Column("email_cipher", sa.Text, nullable=False),
    sa.Column("weekly_reports", sa.Boolean, nullable=False, default=False),
)

vault = sa.Table(
    "candidate_private",
    metadata,
    sa.Column("candidate_id", sa.ForeignKey(t.candidate.c.id), primary_key=True),
    sa.Column("email_digest", sa.String(64), unique=True),
    sa.Column("ciphertext", sa.Text, nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, default=t.now),
)

outbox = table(
    "delivery_outbox",
    sa.Column("candidate_id", sa.ForeignKey(t.candidate.c.id)),
    sa.Column("account_id", sa.ForeignKey(account.c.id)),
    sa.Column("journey_id", sa.ForeignKey(t.journey.c.id)),
    sa.Column("dedupe_key", sa.String(250), unique=True, nullable=False),
    sa.Column("channel", sa.String(20), nullable=False),
    sa.Column("kind", sa.String(30), nullable=False),
    sa.Column("payload", sa.JSON, nullable=False),
    sa.Column("status", sa.String(30), nullable=False, default="pending"),
    sa.Column("attempts", sa.Integer, nullable=False, default=0),
    sa.Column(
        "available_at", sa.DateTime(timezone=True), nullable=False, default=t.now
    ),
    sa.Column("claimed_at", sa.DateTime(timezone=True)),
    sa.Column("sent_at", sa.DateTime(timezone=True)),
    sa.Column("provider_reference", sa.String(250)),
    sa.Column("error_code", sa.String(100)),
    sa.CheckConstraint(
        "status IN ('pending','processing','sent','failed','reconciliation','cancelled')",
        name="delivery_outbox_status",
    ),
)
sa.Index("ix_outbox_pending", outbox.c.status, outbox.c.available_at)

delivery_event = table(
    "external_delivery_event",
    sa.Column("outbox_id", sa.ForeignKey(outbox.c.id), nullable=False),
    sa.Column("provider_event_id", sa.String(200), unique=True, nullable=False),
    sa.Column("status", sa.String(30), nullable=False),
    sa.Column("request_hash", sa.String(64), nullable=False),
)

review = table(
    "score_review",
    sa.Column("candidate_id", sa.ForeignKey(t.candidate.c.id), nullable=False),
    sa.Column("journey_id", sa.ForeignKey(t.journey.c.id), nullable=False),
    sa.Column("interview_id", sa.ForeignKey(t.interview_attempt.c.id), nullable=False),
    sa.Column("reason", sa.Text, nullable=False),
    sa.Column("status", sa.String(20), nullable=False, default="pending"),
    sa.Column("resolution", sa.Text),
    sa.Column("reviewer", sa.String(150)),
    sa.Column("resolved_at", sa.DateTime(timezone=True)),
    sa.CheckConstraint(
        "status IN ('pending','approved','rejected')", name="score_review_status"
    ),
)

override = table(
    "score_override",
    sa.Column("review_id", sa.ForeignKey(review.c.id), unique=True, nullable=False),
    sa.Column("interview_id", sa.ForeignKey(t.interview_attempt.c.id), nullable=False),
    sa.Column("score", sa.Numeric(7, 3), nullable=False),
    sa.Column("dimensions", sa.JSON, nullable=False),
    sa.Column("reason", sa.Text, nullable=False),
    sa.Column("actor", sa.String(150), nullable=False),
    sa.CheckConstraint("score BETWEEN 0 AND 100", name="score_override_range"),
)

media = table(
    "interview_media",
    sa.Column("candidate_id", sa.ForeignKey(t.candidate.c.id), nullable=False),
    sa.Column("journey_id", sa.ForeignKey(t.journey.c.id), nullable=False),
    sa.Column("stage_attempt_id", sa.ForeignKey(t.stage_attempt.c.id), nullable=False),
    sa.Column("seq", sa.Integer, nullable=False),
    sa.Column("mime", sa.String(100), nullable=False),
    sa.Column("chunks", sa.JSON, nullable=False, default=list),
    sa.Column("size", sa.Integer, nullable=False, default=0),
    sa.Column("status", sa.String(30), nullable=False, default="uploading"),
    sa.Column("consent_version", sa.String(100), nullable=False),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("transcript", sa.Text),
    sa.Column("claimed_at", sa.DateTime(timezone=True)),
    sa.Column("deleted_at", sa.DateTime(timezone=True)),
)

privacy_request = table(
    "privacy_request",
    sa.Column("candidate_id", sa.ForeignKey(t.candidate.c.id), nullable=False),
    sa.Column("kind", sa.String(20), nullable=False),
    sa.Column("status", sa.String(20), nullable=False, default="pending"),
    sa.Column("reason", sa.Text, nullable=False),
    sa.Column("resolved_at", sa.DateTime(timezone=True)),
    sa.Column("actor", sa.String(150)),
)

event_scope = sa.Table(
    "journey_event_scope",
    metadata,
    sa.Column("event_id", sa.String(36), primary_key=True),
    sa.Column("journey_id", sa.ForeignKey(t.journey.c.id), nullable=False, index=True),
    sa.Column("redacted_at", sa.DateTime(timezone=True)),
)

policy = sa.Table(
    "governance_policy",
    metadata,
    sa.Column("key", sa.String(100), primary_key=True),
    sa.Column("value", sa.JSON, nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, default=t.now),
)

job_feedback = sa.Table(
    "job_relevance_feedback",
    metadata,
    sa.Column("candidate_id", sa.ForeignKey(t.candidate.c.id), primary_key=True),
    sa.Column("job_id", sa.ForeignKey(t.job_posting.c.id), primary_key=True),
    sa.Column("relevant", sa.Boolean, nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, default=t.now),
)

embedding = sa.Table(
    "semantic_embedding",
    metadata,
    sa.Column("key", sa.String(200), primary_key=True),
    sa.Column("model", sa.String(200), nullable=False),
    sa.Column("content_hash", sa.String(64), nullable=False),
    sa.Column("vector", sa.JSON, nullable=False),
)

private_run_scope = sa.Table(
    "private_ai_run_scope",
    metadata,
    sa.Column("run_id", sa.ForeignKey(t.ai_run.c.id), primary_key=True),
    sa.Column("journey_id", sa.ForeignKey(t.journey.c.id), nullable=False, index=True),
)

learning_revision = table(
    "learning_plan_revision",
    sa.Column("plan_id", sa.ForeignKey(t.learning_plan.c.id), nullable=False),
    sa.Column("review_id", sa.ForeignKey(review.c.id), nullable=False),
    sa.Column("previous", sa.JSON, nullable=False),
)

private_receipt_scope = sa.Table(
    "private_receipt_scope",
    metadata,
    sa.Column("request_id", sa.String(36), primary_key=True),
    sa.Column("journey_id", sa.ForeignKey(t.journey.c.id), nullable=False, index=True),
)

embedding_run = table(
    "embedding_run",
    sa.Column("model", sa.String(200), nullable=False),
    sa.Column("input_hash", sa.String(64), nullable=False),
    sa.Column("batch_size", sa.Integer, nullable=False),
    sa.Column("status", sa.String(30), nullable=False),
)
