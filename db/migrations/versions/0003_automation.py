"""Atomic automation event receipts.

Revision ID: 0003
Revises: 0002
"""
from alembic import op
from db.schema_v3 import metadata

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    metadata.create_all(op.get_bind(), checkfirst=False)


def downgrade() -> None:
    metadata.drop_all(op.get_bind(), checkfirst=False)
