"""Job eligibility metadata; independent of frozen canonical tables."""
import sqlalchemy as sa
from db import schema_v1 as t

metadata = sa.MetaData()
candidate_preference = sa.Table(
    "candidate_preference", metadata,
    sa.Column("candidate_id", sa.ForeignKey(t.candidate.c.id), primary_key=True),
    sa.Column("experience_months", sa.Integer),
    sa.Column("preferred_locations", sa.JSON, nullable=False, default=list, server_default="[]"),
    sa.Column("employment_types", sa.JSON, nullable=False, default=list, server_default="[]"),
    sa.Column("minimum_salary", sa.Numeric),
    sa.Column("currency", sa.String(3)),
    sa.CheckConstraint("experience_months >= 0 AND experience_months <= 1200",
                       name="preference_experience_range"),
    sa.CheckConstraint("minimum_salary >= 0", name="preference_salary_range"),
    sa.CheckConstraint("currency IS NULL OR length(currency) = 3", name="preference_currency_length"),
)
job_detail = sa.Table(
    "job_detail", metadata,
    sa.Column("job_id", sa.ForeignKey(t.job_posting.c.id), primary_key=True),
    sa.Column("min_experience_months", sa.Integer),
    sa.Column("max_experience_months", sa.Integer),
    sa.Column("employment_type", sa.String),
    sa.Column("salary_min", sa.Numeric),
    sa.Column("salary_max", sa.Numeric),
    sa.Column("currency", sa.String(3)),
    sa.Column("active", sa.Boolean, nullable=False, default=True, server_default=sa.true()),
    sa.Column("expires_at", sa.DateTime(timezone=True)),
    sa.CheckConstraint("min_experience_months >= 0 AND min_experience_months <= 1200",
                       name="job_min_experience_range"),
    sa.CheckConstraint("max_experience_months >= 0 AND max_experience_months <= 1200",
                       name="job_max_experience_range"),
    sa.CheckConstraint("max_experience_months >= min_experience_months", name="job_experience_order"),
    sa.CheckConstraint("salary_min >= 0 AND salary_max >= 0", name="job_salary_range"),
    sa.CheckConstraint("salary_max >= salary_min", name="job_salary_order"),
    sa.CheckConstraint("currency IS NULL OR length(currency) = 3", name="job_currency_length"),
)
