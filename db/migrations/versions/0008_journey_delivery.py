"""Owned assessments, identity, role profiles and candidate notifications."""

from alembic import op
from db.schema_v8 import metadata

revision = "0008"
down_revision = "0007"
branch_labels = depends_on = None


def upgrade():
    metadata.create_all(op.get_bind(), checkfirst=False)
    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            "CREATE FUNCTION journey_audit_immutable() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'Journey audit is append only'; END; $$"
        )
        op.execute(
            "CREATE TRIGGER journey_audit_immutable BEFORE UPDATE OR DELETE ON event_log FOR EACH ROW EXECUTE FUNCTION journey_audit_immutable()"
        )
    else:
        op.execute(
            "CREATE TRIGGER journey_audit_no_update BEFORE UPDATE ON event_log BEGIN SELECT RAISE(ABORT, 'Journey audit is append only'); END"
        )
        op.execute(
            "CREATE TRIGGER journey_audit_no_delete BEFORE DELETE ON event_log BEGIN SELECT RAISE(ABORT, 'Journey audit is append only'); END"
        )


def downgrade():
    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP TRIGGER journey_audit_immutable ON event_log")
        op.execute("DROP FUNCTION journey_audit_immutable()")
    else:
        op.execute("DROP TRIGGER journey_audit_no_update")
        op.execute("DROP TRIGGER journey_audit_no_delete")
    metadata.drop_all(op.get_bind(), checkfirst=False)
