"""PluginLive defaults: role-based test and AI interview pass mark 60, 3 attempts.

Changes only the global row (role_id NULL), creating it when missing so a fresh install (where the seed
would otherwise insert the engine's 90/85) starts at 60/60 too. Role rows and a college's own saved
settings (portal_institution) keep their values.
"""
from dataclasses import asdict
from uuid import UUID

import sqlalchemy as sa
from alembic import op

from backend.app.rules import RulesConfig
from db.schema_v1 import config_threshold

revision = "0011"
down_revision = "0010"
branch_labels = depends_on = None

DEFAULTS = dict(jd_pass=60, int_pass=60, max_cycles=3)


# Fixed id so the insert can be written as plain SQL (works for offline --sql upgrades too).
GLOBAL_ID = UUID("5f1c7a3e-0b6d-4f4e-9a52-60aa60000003")


def upgrade():
    is_global = config_threshold.c.role_id.is_(None)
    op.execute(config_threshold.update().where(is_global).values(**DEFAULTS))
    values = {**asdict(RulesConfig()), **DEFAULTS, "id": GLOBAL_ID, "created_at": sa.func.current_timestamp()}
    names = ["id", "created_at", *asdict(RulesConfig())]
    row = sa.select(*[sa.literal(values[n], config_threshold.c[n].type) if n != "created_at" else values[n] for n in names])
    op.execute(config_threshold.insert().from_select(
        names, row.where(~sa.exists().where(is_global))))


def downgrade():
    op.get_bind().execute(config_threshold.update().where(config_threshold.c.role_id.is_(None))
                          .values(jd_pass=90, int_pass=85, max_cycles=3))
