"""AI assignment provenance, separate from frozen canonical metadata."""
import sqlalchemy as sa
from db import schema_v1 as t

metadata = sa.MetaData()
recommendation_detail = sa.Table(
    "recommendation_detail", metadata,
    sa.Column("recommendation_id", sa.ForeignKey(t.role_recommendation.c.id), primary_key=True),
    sa.Column("run_id", sa.ForeignKey(t.ai_run.c.id), nullable=False),
    sa.Column("strengths", sa.JSON, nullable=False),
    sa.Column("watchouts", sa.JSON, nullable=False),
)
interview_assignment = sa.Table(
    "interview_assignment", metadata,
    sa.Column("id", sa.Uuid, primary_key=True),
    sa.Column("stage_attempt_id", sa.ForeignKey(t.stage_attempt.c.id), nullable=False),
    sa.Column("seq", sa.Integer, nullable=False),
    sa.Column("scenario_id", sa.String(200), nullable=False, unique=True),
    sa.Column("run_id", sa.ForeignKey(t.ai_run.c.id), nullable=False),
    sa.Column("script", sa.JSON, nullable=False),
    sa.UniqueConstraint("stage_attempt_id", "seq"),
    sa.CheckConstraint("seq IN (1,2)", name="assignment_two_interviews"),
)
