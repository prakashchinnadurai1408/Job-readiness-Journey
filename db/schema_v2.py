"""Persistent AI request claims, separate from the frozen initial schema."""
import sqlalchemy as sa

metadata = sa.MetaData()
ai_request = sa.Table(
    "ai_request", metadata,
    sa.Column("request_id", sa.String(36), primary_key=True),
    sa.Column("request_hash", sa.String(64), nullable=False),
    sa.Column("status_code", sa.Integer),
    sa.Column("response", sa.JSON),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.current_timestamp()),
)
