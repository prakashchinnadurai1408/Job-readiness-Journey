"""Governed messaging, media, score reviews and private storage."""

from alembic import op
from db.schema_v9 import metadata

revision = "0009"
down_revision = "0008"
branch_labels = depends_on = None


def upgrade():
    metadata.create_all(op.get_bind(), checkfirst=False)
    if op.get_bind().dialect.name == "postgresql":
        from db.rls_v9 import upgrade_sql

        for statement in upgrade_sql():
            op.execute(statement)


def downgrade():
    if op.get_bind().dialect.name == "postgresql":
        from db.rls_v9 import downgrade_sql

        for statement in downgrade_sql():
            op.execute(statement)
    metadata.drop_all(op.get_bind(), checkfirst=False)
