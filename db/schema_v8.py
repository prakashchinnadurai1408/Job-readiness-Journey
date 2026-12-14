"""Journey delivery, owned assessment sessions and identity extensions."""

import sqlalchemy as sa
from uuid import uuid4
from db import schema_v1 as t

metadata = sa.MetaData()


def table(name, *columns, **kw):
    return sa.Table(
        name,
        metadata,
        sa.Column("id", sa.Uuid, primary_key=True, default=uuid4),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, default=t.now
        ),
        *columns,
        **kw
    )


role_profile = sa.Table(
    "role_profile",
    metadata,
    sa.Column("role_id", sa.ForeignKey(t.role.c.id), primary_key=True),
    sa.Column("trait_weights", sa.JSON, nullable=False, default=dict),
    sa.Column("rubric_skills", sa.JSON, nullable=False, default=dict),
    sa.Column("jd_text", sa.Text, nullable=False, default=""),
)

account = table(
    "journey_account",
    sa.Column("email", sa.String(255), nullable=False, unique=True),
    sa.Column("password_hash", sa.Text, nullable=False),
    sa.Column("role", sa.String(20), nullable=False),
    sa.Column("candidate_id", sa.ForeignKey(t.candidate.c.id), unique=True),
    sa.Column("institution_id", sa.ForeignKey(t.institution.c.id)),
    sa.Column("active", sa.Boolean, nullable=False, default=True),
    sa.Column("version", sa.Integer, nullable=False, default=1),
    sa.Column("failures", sa.Integer, nullable=False, default=0),
    sa.Column("locked_until", sa.DateTime(timezone=True)),
    sa.CheckConstraint(
        "role IN ('candidate','tpo','mentor')", name="journey_account_role"
    ),
)

question = table(
    "assessment_question",
    sa.Column("kind", sa.String(20), nullable=False),
    sa.Column("bank_id", sa.String(200), nullable=False),
    sa.Column("skill_id", sa.ForeignKey(t.skill.c.id)),
    sa.Column("dimension", sa.String(200)),
    sa.Column("prompt", sa.Text, nullable=False),
    sa.Column("options", sa.JSON, nullable=False),
    sa.Column("answer", sa.JSON, nullable=False),
    sa.Column("weight", sa.Numeric(7, 3), nullable=False, default=1),
    sa.Column("active", sa.Boolean, nullable=False, default=True),
    sa.CheckConstraint("kind IN ('PSYCHOMETRIC','JD','QUIZ')", name="question_kind"),
    sa.CheckConstraint("weight > 0", name="question_weight"),
)

assessment_session = table(
    "assessment_session",
    sa.Column("candidate_id", sa.ForeignKey(t.candidate.c.id), nullable=False),
    sa.Column("journey_id", sa.ForeignKey(t.journey.c.id), nullable=False),
    sa.Column("kind", sa.String(20), nullable=False),
    sa.Column("stage_attempt_id", sa.ForeignKey(t.stage_attempt.c.id)),
    sa.Column("definition_id", sa.ForeignKey(t.jd_assessment_def.c.id)),
    sa.Column("plan_id", sa.ForeignKey(t.learning_plan.c.id)),
    sa.Column("question_ids", sa.JSON, nullable=False),
    # Freeze answer keys and versions server-side; never expose this column.
    sa.Column("items", sa.JSON, nullable=False),
    sa.Column("answers", sa.JSON, nullable=False, default=dict),
    sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("submitted_at", sa.DateTime(timezone=True)),
    sa.Column("event_id", sa.String(36)),
    sa.Column("result", sa.JSON),
)

question_usage = sa.Table(
    "assessment_question_usage",
    metadata,
    sa.Column("candidate_id", sa.ForeignKey(t.candidate.c.id), primary_key=True),
    sa.Column("question_id", sa.ForeignKey(question.c.id), primary_key=True),
    sa.Column("session_id", sa.ForeignKey(assessment_session.c.id), nullable=False),
)

interview_response = table(
    "interview_response",
    sa.Column("candidate_id", sa.ForeignKey(t.candidate.c.id), nullable=False),
    sa.Column("stage_attempt_id", sa.ForeignKey(t.stage_attempt.c.id), nullable=False),
    sa.Column("seq", sa.Integer, nullable=False),
    sa.Column("transcript", sa.Text, nullable=False),
    sa.Column("consent_at", sa.DateTime(timezone=True), nullable=False),
    sa.Column("event_id", sa.String(36), nullable=False),
    sa.UniqueConstraint("stage_attempt_id", "seq"),
)

notification = table(
    "journey_notification",
    sa.Column("candidate_id", sa.ForeignKey(t.candidate.c.id), nullable=False),
    sa.Column("journey_id", sa.ForeignKey(t.journey.c.id), nullable=False),
    sa.Column("dedupe_key", sa.String(200), nullable=False, unique=True),
    sa.Column("message", sa.Text, nullable=False),
    sa.Column("read_at", sa.DateTime(timezone=True)),
)

mentor_release = table(
    "mentor_release",
    sa.Column(
        "stage_attempt_id",
        sa.ForeignKey(t.stage_attempt.c.id),
        nullable=False,
        unique=True,
    ),
    sa.Column("reason", sa.Text, nullable=False),
    sa.Column("actor", sa.String(200), nullable=False),
)

snapshot_detail = sa.Table(
    "readiness_snapshot_detail",
    metadata,
    sa.Column(
        "snapshot_id", sa.ForeignKey(t.readiness_snapshot.c.id), primary_key=True
    ),
    sa.Column("provisional", sa.Boolean, nullable=False),
)

integration_receipt = sa.Table(
    "integration_receipt",
    metadata,
    sa.Column("request_id", sa.String(36), primary_key=True),
    sa.Column("request_hash", sa.String(64), nullable=False),
    sa.Column("event_id", sa.String(36)),
)

job_rank_selection = sa.Table(
    "job_rank_selection",
    metadata,
    sa.Column("candidate_id", sa.ForeignKey(t.candidate.c.id), primary_key=True),
    sa.Column("job_ids", sa.JSON, nullable=False),
    sa.Column("selected_at", sa.DateTime(timezone=True), nullable=False, default=t.now),
)
