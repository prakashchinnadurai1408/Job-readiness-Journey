"""Initial journey schema and analytics views.

Revision ID: 0001
Revises: None
"""
from alembic import op

from db.schema_v1 import metadata
from db.views_v1 import create_views, drop_views

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    connection = op.get_bind()
    if connection.dialect.name == "postgresql":
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    # Explicitly disable inspection so offline SQL generation works too.
    metadata.create_all(connection, checkfirst=False)
    create_views(connection)


def downgrade() -> None:
    connection = op.get_bind()
    drop_views(connection)
    metadata.drop_all(connection, checkfirst=False)
    # The vector extension may be shared by other schemas; retain it.
