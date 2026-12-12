"""Add singleton journey LLM configuration."""
from alembic import op
from db.schema_v6 import metadata

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade():
    metadata.create_all(op.get_bind(), checkfirst=False)


def downgrade():
    metadata.drop_all(op.get_bind(), checkfirst=False)
