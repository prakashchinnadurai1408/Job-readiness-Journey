"""Frozen initial schema shared by revision 0001 and application metadata.

Do not change this module after release; evolve the schema in later revisions.
SQLite variants support fast local contract tests, not production deployment.
"""
from datetime import datetime, timezone
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, ARRAY
from sqlalchemy.types import UserDefinedType


class Embedding(UserDefinedType):
    cache_ok = True

    def get_col_spec(self, **kw):
        return "VECTOR(1024)"


metadata = sa.MetaData(naming_convention={
    "ix": "ix_%(table_name)s_%(column_0_name)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
})
JSON = sa.JSON().with_variant(JSONB(), "postgresql")
SCORE = sa.Numeric(7, 3)


def now():
    return datetime.now(timezone.utc)


def fk(name, target, nullable=False, unique=False):
    return sa.Column(name, sa.Uuid, sa.ForeignKey(target, ondelete="RESTRICT"),
                     nullable=nullable, unique=unique, index=True)


def text(name, nullable=False, unique=False):
    return sa.Column(name, sa.Text, nullable=nullable, unique=unique)


def number(name, default=None, nullable=False):
    return sa.Column(name, SCORE, nullable=nullable, default=default)


def timestamp(name, nullable=True):
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def check_score(name):
    return sa.CheckConstraint(f"{name} BETWEEN 0 AND 100", name=f"{name}_range")


def table(name, *columns):
    return sa.Table(name, metadata,
                    sa.Column("id", sa.Uuid, primary_key=True, default=uuid4),
                    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
                              default=now, server_default=sa.func.current_timestamp()),
                    *columns)


institution = table("institution", text("name"))
batch = table("batch", fk("institution_id", "institution.id"), text("name"),
              text("branch", True), sa.Column("graduation_year", sa.Integer))
candidate = table("candidate", fk("batch_id", "batch.id"), text("name"),
                  text("email", True, True), text("phone", True), text("education", True),
                  text("location", True), timestamp("consent_at"))
role = table("role", text("name", unique=True), text("family", True),
             sa.Column("active", sa.Boolean, nullable=False, server_default=sa.true()))
skill = table("skill", text("name", unique=True), text("category", True))
role_skill = table("role_skill", fk("role_id", "role.id"), fk("skill_id", "skill.id"),
                   number("weight", 1), sa.UniqueConstraint("role_id", "skill_id"),
                   sa.CheckConstraint("weight > 0", name="positive_weight"))
STATES = ("REGISTERED", "PSYCHOMETRIC_DONE", "ROLE_SELECTED", "JD_ASSESSMENT",
          "LEARNING_A", "INTERVIEW_READY", "AI_INTERVIEW", "LEARNING_B",
          "ROLE_FIT", "JOB_MATCHING", "MENTOR_FLAG")
journey = table("journey", fk("candidate_id", "candidate.id", unique=True),
                fk("target_role_id", "role.id", True),
                sa.Column("state", sa.Enum(*STATES, name="journey_state", create_constraint=True),
                          nullable=False, server_default="REGISTERED"),
                sa.Column("current_cycle", sa.Integer, nullable=False, server_default="1"),
                number("ri_latest", nullable=True), timestamp("updated_at"),
                sa.CheckConstraint("current_cycle >= 1", name="positive_cycle"),
                check_score("ri_latest"))
psychometric_result = table("psychometric_result", fk("candidate_id", "candidate.id"),
                            sa.Column("traits", JSON), sa.Column("aptitude", JSON),
                            sa.Column("interests", JSON), number("fit_score"),
                            timestamp("taken_at"), check_score("fit_score"))
role_recommendation = table("role_recommendation", fk("psychometric_id", "psychometric_result.id"),
                           fk("role_id", "role.id"), sa.Column("rank", sa.Integer, nullable=False),
                           number("fit_pct"), text("rationale", True),
                           sa.Column("selected", sa.Boolean, nullable=False, server_default=sa.false()),
                           # Explicit names: the naming convention only uses the first
                           # column, so both would be "uq_role_recommendation_psychometric_id",
                           # which PostgreSQL rejects as a duplicate relation.
                           sa.UniqueConstraint("psychometric_id", "rank",
                                               name="uq_role_recommendation_rank"),
                           sa.UniqueConstraint("psychometric_id", "role_id",
                                               name="uq_role_recommendation_role"),
                           sa.CheckConstraint("rank BETWEEN 1 AND 20", name="rank_range"),
                           check_score("fit_pct"))
jd_assessment_def = table("jd_assessment_def", fk("role_id", "role.id"),
                          sa.Column("seq", sa.Integer, nullable=False), text("title"),
                          sa.Column("duration_min", sa.Integer), text("question_bank_id"),
                          sa.UniqueConstraint("role_id", "seq"),
                          sa.CheckConstraint("seq IN (1,2)", name="two_assessments"))
stage_attempt = table("stage_attempt", fk("journey_id", "journey.id"),
                       sa.Column("stage", sa.Enum("JD", "INTERVIEW", name="stage_type",
                                                 create_constraint=True), nullable=False),
                       sa.Column("cycle_no", sa.Integer, nullable=False),
                       number("avg_score", nullable=True),
                       sa.Column("decision", sa.Enum("INTERVIEW", "LEARNING_A", "ROLE_FIT", "LEARNING_B",
                                                    name="gate_decision", create_constraint=True)),
                       number("threshold_used", nullable=True), sa.Column("config_used", JSON),
                       timestamp("started_at"), timestamp("closed_at"),
                       sa.UniqueConstraint("journey_id", "stage", "cycle_no"),
                       sa.CheckConstraint("cycle_no >= 1", name="positive_cycle"),
                       check_score("avg_score"), check_score("threshold_used"))
assessment_attempt = table("assessment_attempt", fk("stage_attempt_id", "stage_attempt.id"),
                            fk("jd_def_id", "jd_assessment_def.id"), number("score"),
                            text("question_set_id"), timestamp("started_at"), timestamp("submitted_at"),
                            sa.Column("proctor_flags", JSON),
                            sa.UniqueConstraint("stage_attempt_id", "jd_def_id"), check_score("score"))
skill_score = table("skill_score", fk("assessment_attempt_id", "assessment_attempt.id"),
                    fk("skill_id", "skill.id"), number("score"), number("max_score", 100),
                    sa.UniqueConstraint("assessment_attempt_id", "skill_id"),
                    sa.CheckConstraint("max_score > 0 AND score >= 0 AND score <= max_score", name="valid_score"))
interview_attempt = table("interview_attempt", fk("stage_attempt_id", "stage_attempt.id"),
                          sa.Column("seq", sa.Integer, nullable=False), text("scenario_id"),
                          sa.Column("script", JSON), text("transcript_url", True), text("recording_url", True),
                          number("overall_score"), text("rubric_version", True), text("model_version", True),
                          timestamp("submitted_at"), sa.UniqueConstraint("stage_attempt_id", "seq"),
                          sa.CheckConstraint("seq IN (1,2)", name="two_interviews"), check_score("overall_score"))
interview_dimension_score = table("interview_dimension_score", fk("interview_attempt_id", "interview_attempt.id"),
                                  text("dimension"), number("score"), text("evidence", True),
                                  sa.UniqueConstraint("interview_attempt_id", "dimension"), check_score("score"))
learning_module = table("learning_module", text("title"), fk("skill_id", "skill.id"),
                        fk("role_id", "role.id"), number("hours"), text("level", True),
                        text("content_url", True), text("track"),
                        sa.CheckConstraint("track IN ('A','B','BOTH') AND hours > 0", name="valid_module"))
ai_run = table("ai_run", text("workflow", True), text("prompt_id"), text("prompt_version"),
                text("model"), text("input_hash"), sa.Column("output", JSON),
                sa.Column("latency_ms", sa.Integer), sa.Column("input_tokens", sa.Integer),
                sa.Column("output_tokens", sa.Integer))
learning_plan = table("learning_plan", fk("journey_id", "journey.id"),
                      fk("stage_attempt_id", "stage_attempt.id", unique=True), text("track"),
                      number("target_hours"), text("status"), sa.Column("due_date", sa.Date),
                      fk("generated_by_run_id", "ai_run.id", True), timestamp("next_eligible_at"),
                      timestamp("completed_at"), sa.Column("quiz_passed", sa.Boolean),
                      sa.CheckConstraint("track IN ('A','B') AND target_hours > 0", name="valid_plan"))
learning_plan_item = table("learning_plan_item", fk("plan_id", "learning_plan.id"),
                           fk("module_id", "learning_module.id"), sa.Column("seq", sa.Integer, nullable=False),
                           sa.Column("week_no", sa.Integer), number("hours"), number("progress_pct", 0),
                           timestamp("completed_at"), sa.UniqueConstraint("plan_id", "seq"),
                           check_score("progress_pct"), sa.CheckConstraint("hours > 0", name="positive_hours"))
readiness_snapshot = table("readiness_snapshot", fk("journey_id", "journey.id"), number("ri"),
                           text("band"), number("gap_points"), number("gap_hours"),
                           sa.Column("eta_days", sa.Integer), text("narrative", True), check_score("ri"))
job_posting = table("job_posting", text("source"), text("external_id"), text("title"),
                    text("company"), text("location", True),
                    sa.Column("skills", sa.JSON().with_variant(ARRAY(sa.Text), "postgresql")),
                    text("url"), sa.Column("posted_at", sa.Date), text("dedupe_hash", True),
                    sa.Column("embedding", sa.JSON().with_variant(Embedding(), "postgresql")),
                    sa.UniqueConstraint("source", "external_id"))
sa.Index("ix_job_posting_embedding", job_posting.c.embedding,
         postgresql_using="hnsw", postgresql_ops={"embedding": "vector_cosine_ops"}).ddl_if(dialect="postgresql")
job_match = table("job_match", fk("candidate_id", "candidate.id"), fk("job_id", "job_posting.id"),
                  number("score"), text("reason", True), sa.Column("gaps", JSON),
                  sa.UniqueConstraint("candidate_id", "job_id"), check_score("score"))
job_delivery = table("job_delivery", fk("match_id", "job_match.id"), text("channel"),
                     timestamp("sent_at"), timestamp("opened_at"), timestamp("clicked_at"),
                     sa.Column("applied", sa.Boolean, nullable=False, server_default=sa.false()))
mentor_flag = table("mentor_flag", fk("journey_id", "journey.id"), text("reason"),
                    timestamp("raised_at"), timestamp("resolved_at"), text("owner", True))
config_threshold = table("config_threshold", fk("role_id", "role.id", True, True),
                          *[number(name, value) for name, value in {
                              "jd_pass": 90, "int_pass": 85, "a_min": 30, "a_max": 60,
                              "a_factor": 1, "b_min": 60, "b_max": 80, "b_factor": .8,
                              "cooloff_days": 7, "max_cycles": 3, "psych_weight": .15,
                              "jd_weight": .45, "interview_weight": .40, "ready_target": 90,
                              "hours_per_point": 1.5, "weekly_hours": 10, "completion_pct": 80,
                          }.items()],
                          sa.CheckConstraint("jd_pass > 0 AND jd_pass <= 100 AND int_pass > 0 AND int_pass <= 100", name="gate_ranges"),
                          sa.CheckConstraint("a_min > 0 AND a_max >= a_min AND b_min > 0 AND b_max >= b_min", name="hour_bands"),
                          sa.CheckConstraint("a_factor >= 0 AND b_factor >= 0 AND cooloff_days >= 0 AND max_cycles >= 1 AND max_cycles = CAST(max_cycles AS INTEGER)", name="retry_ranges"),
                          sa.CheckConstraint("psych_weight > 0 AND jd_weight > 0 AND interview_weight > 0 AND psych_weight + jd_weight + interview_weight = 1", name="valid_weights"),
                          sa.CheckConstraint("ready_target > 0 AND ready_target <= 100 AND hours_per_point > 0 AND weekly_hours > 0 AND completion_pct > 0 AND completion_pct <= 100", name="readiness_ranges"))
sa.Index("uq_config_global", sa.literal_column("(1)"), unique=True,
         postgresql_where=config_threshold.c.role_id.is_(None),
         sqlite_where=config_threshold.c.role_id.is_(None), _table=config_threshold)
event_log = table("event_log", fk("journey_id", "journey.id", True), text("event_type"),
                  sa.Column("payload", JSON, nullable=False), text("actor"))
