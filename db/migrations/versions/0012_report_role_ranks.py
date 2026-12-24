"""Up to 20 role suggestions per Behaviour result (the Behaviour report's roles), not only the top 3.

Fresh installs get rank_range from db/schema_v1; existing PostgreSQL databases swap top_three for it here.
"""
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = depends_on = None


def _swap(drop, add_name, add_check, not_valid=""):
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(f"ALTER TABLE role_recommendation DROP CONSTRAINT IF EXISTS {drop}")
    op.execute(f"ALTER TABLE role_recommendation DROP CONSTRAINT IF EXISTS {add_name}")
    op.execute(f"ALTER TABLE role_recommendation ADD CONSTRAINT {add_name} CHECK ({add_check}){not_valid}")


def upgrade():
    _swap("top_three", "rank_range", "rank BETWEEN 1 AND 20")


def downgrade():
    # NOT VALID: suggestions already stored at ranks 4-20 stay; new rows are held to the top 3 again.
    _swap("rank_range", "top_three", "rank BETWEEN 1 AND 3", " NOT VALID")
