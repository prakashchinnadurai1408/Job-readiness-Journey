"""PluginLive portal link tables (service-only access under RLS)."""

from alembic import op
from db.schema_v10 import metadata

revision = "0010"
down_revision = "0009"
branch_labels = depends_on = None

SERVICE = "current_setting('journey.role', true) = 'service'"


def upgrade():
    metadata.create_all(op.get_bind(), checkfirst=False)
    if op.get_bind().dialect.name == "postgresql":
        for name in metadata.tables:
            op.execute(f'ALTER TABLE "{name}" ENABLE ROW LEVEL SECURITY')
            op.execute(f'ALTER TABLE "{name}" FORCE ROW LEVEL SECURITY')
            op.execute(f'CREATE POLICY journey_service ON "{name}" USING ({SERVICE}) WITH CHECK ({SERVICE})')
        # infra/provision_app_role.sql: later tables need the app role's grants repeated.
        op.execute(
            "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'journey_app') THEN "
            "GRANT SELECT, INSERT, UPDATE, DELETE ON portal_institution, portal_candidate TO journey_app; "
            "END IF; END $$"
        )


def downgrade():
    if op.get_bind().dialect.name == "postgresql":
        for name in metadata.tables:
            op.execute(f'DROP POLICY IF EXISTS journey_service ON "{name}"')
    metadata.drop_all(op.get_bind(), checkfirst=False)
