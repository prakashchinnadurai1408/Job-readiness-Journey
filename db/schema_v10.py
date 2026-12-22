"""PluginLive portal link: institution mapping, institute settings and candidate interests.

New tables only; the frozen canonical tables are not altered.
"""
import sqlalchemy as sa
from db import schema_v1 as t

metadata = sa.MetaData()

# One row per PluginLive institute (institute.institutes.id) that uses Job Readiness.
# Score overrides are nullable: NULL keeps the role/global config_threshold value.
portal_institution = sa.Table(
    "portal_institution", metadata,
    sa.Column("institution_id", sa.ForeignKey(t.institution.c.id), primary_key=True),
    sa.Column("external_ref", sa.String(64), nullable=False, unique=True),
    sa.Column("audience", sa.JSON, nullable=False, default=dict, server_default="{}"),
    sa.Column("jd_pass", sa.Numeric),
    sa.Column("int_pass", sa.Numeric),
    sa.Column("max_cycles", sa.Integer),
    sa.Column("cooloff_days", sa.Integer),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, default=t.now),
    sa.CheckConstraint("jd_pass IS NULL OR (jd_pass > 0 AND jd_pass <= 100)", name="portal_jd_pass_range"),
    sa.CheckConstraint("int_pass IS NULL OR (int_pass > 0 AND int_pass <= 100)", name="portal_int_pass_range"),
    sa.CheckConstraint("max_cycles IS NULL OR (max_cycles >= 1 AND max_cycles <= 5)", name="portal_max_cycles_range"),
    sa.CheckConstraint("cooloff_days IS NULL OR (cooloff_days >= 0 AND cooloff_days <= 30)", name="portal_cooloff_range"),
)

# Interest areas a student picked when starting in the PluginLive portal (RIASEC names).
portal_candidate = sa.Table(
    "portal_candidate", metadata,
    sa.Column("candidate_id", sa.ForeignKey(t.candidate.c.id), primary_key=True),
    sa.Column("interests", sa.JSON, nullable=False, default=list, server_default="[]"),
    sa.Column("started_at", sa.DateTime(timezone=True), nullable=False, default=t.now),
)
