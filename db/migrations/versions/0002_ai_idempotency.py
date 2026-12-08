"""Persist atomic AI request claims and replayable responses.

Revision ID: 0002
Revises: 0001
"""
from alembic import op
from db.schema_v2 import metadata

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    metadata.create_all(op.get_bind(), checkfirst=False)


def downgrade() -> None:
    metadata.drop_all(op.get_bind(), checkfirst=False)
