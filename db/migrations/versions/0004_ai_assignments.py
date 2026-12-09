"""Persist generated recommendations and interview assignment provenance."""
from alembic import op
from db.schema_v4 import metadata

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade():
    metadata.create_all(op.get_bind(), checkfirst=False)


def downgrade():
    metadata.drop_all(op.get_bind(), checkfirst=False)
