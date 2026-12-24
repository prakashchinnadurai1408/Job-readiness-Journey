"""PluginLive: a learning plan is at most 60 hours on both tracks (Track B was 60-80 h).

Changes only the global row (role_id NULL); role rows keep their values. Track B's minimum is lowered
to 60 when it was higher, so min <= max always holds.
"""
import sqlalchemy as sa
from alembic import op

from db.schema_v1 import config_threshold

revision = "0013"
down_revision = "0012"
branch_labels = depends_on = None

MAX_HOURS = 60


def capped(column):
    # CASE instead of LEAST(): the test suite migrates SQLite too.
    return sa.case((column > MAX_HOURS, MAX_HOURS), else_=column)


def upgrade():
    c = config_threshold.c
    op.execute(config_threshold.update().where(c.role_id.is_(None)).values(
        a_min=capped(c.a_min), a_max=capped(c.a_max), b_min=capped(c.b_min), b_max=capped(c.b_max)))


def downgrade():
    op.execute(config_threshold.update().where(config_threshold.c.role_id.is_(None)).values(b_max=80))
