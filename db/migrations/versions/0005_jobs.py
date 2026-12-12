"""Add candidate preferences and licensed job eligibility details."""
from alembic import op
from db.schema_v5 import metadata

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade():
    metadata.create_all(op.get_bind(), checkfirst=False)


def downgrade():
    metadata.drop_all(op.get_bind(), checkfirst=False)
