"""Global journey LLM configuration; stores credential references, never secrets."""
import sqlalchemy as sa

metadata = sa.MetaData()
llm_config = sa.Table(
    "journey_llm_config", metadata,
    sa.Column("id", sa.Integer, primary_key=True),
    sa.Column("enabled", sa.Boolean, nullable=False),
    sa.Column("primary_provider", sa.String(16), nullable=False),
    sa.Column("primary_model", sa.String(128), nullable=False),
    sa.Column("primary_credential_ref", sa.String(32), nullable=False),
    sa.Column("fallback_provider", sa.String(16)),
    sa.Column("fallback_model", sa.String(128)),
    sa.Column("fallback_credential_ref", sa.String(32)),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.current_timestamp()),
    sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.current_timestamp()),
    sa.CheckConstraint("id = 1", name="llm_config_singleton"),
    sa.CheckConstraint("primary_provider = 'gemini'", name="llm_primary_provider"),
    sa.CheckConstraint("primary_credential_ref = 'GEMINI_API_KEY'", name="llm_primary_ref"),
    sa.CheckConstraint("length(trim(primary_model)) BETWEEN 1 AND 128", name="llm_primary_model"),
    sa.CheckConstraint(
        "(fallback_provider IS NULL AND fallback_model IS NULL AND fallback_credential_ref IS NULL) OR "
        "(fallback_provider IS NOT NULL AND fallback_model IS NOT NULL AND "
        "fallback_credential_ref IS NOT NULL AND length(trim(fallback_model)) BETWEEN 1 AND 128 AND "
        "((fallback_provider = 'gemini' AND fallback_credential_ref = 'GEMINI_API_KEY') OR "
        "(fallback_provider = 'claude' AND fallback_credential_ref = 'ANTHROPIC_API_KEY')))",
        name="llm_fallback_complete"),
)
