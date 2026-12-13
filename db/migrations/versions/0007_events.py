"""Add the durable event inbox."""
from alembic import op
from db.schema_v7 import metadata

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade():
    metadata.create_all(op.get_bind(), checkfirst=False)


def downgrade():
    metadata.drop_all(op.get_bind(), checkfirst=False)
