"""Durable automation receipts; independent of the frozen canonical metadata."""
import sqlalchemy as sa

metadata = sa.MetaData()
automation_receipt = sa.Table(
    "automation_receipt", metadata,
    sa.Column("request_id", sa.String(36), primary_key=True),
    sa.Column("request_hash", sa.String(64), nullable=False),
    sa.Column("status_code", sa.Integer),
    sa.Column("response", sa.JSON),
    sa.Column("created_at", sa.DateTime(timezone=True), nullable=False,
              server_default=sa.func.current_timestamp()),
)
