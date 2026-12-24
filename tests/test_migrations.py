"""Exercise the actual Alembic revision, not just metadata creation."""

from io import StringIO

import sqlalchemy as sa
from alembic import command
from alembic.config import Config

from backend.seed import seed
from db.schema_v1 import metadata
from db.schema_v2 import metadata as metadata_v2
from db.schema_v3 import metadata as metadata_v3
from db.schema_v4 import metadata as metadata_v4
from db.schema_v5 import metadata as metadata_v5
from db.schema_v6 import metadata as metadata_v6
from db.schema_v7 import metadata as metadata_v7
from db.schema_v8 import metadata as metadata_v8
from db.schema_v9 import metadata as metadata_v9
from db.schema_v10 import metadata as metadata_v10
from db.views_v1 import VIEW_DEFINITIONS


def test_upgrade_seed_downgrade_and_reupgrade(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'migration.db'}"
    monkeypatch.setenv("DATABASE_URL", url)
    config = Config("alembic.ini")
    command.upgrade(config, "head")
    engine = sa.create_engine(url)
    try:
        with engine.begin() as connection:
            # 0011: a fresh install starts at the PluginLive defaults (pass marks 60, 3 attempts).
            assert connection.execute(sa.text(
                "SELECT jd_pass, int_pass, max_cycles FROM config_threshold WHERE role_id IS NULL")).all() == [(60, 60, 3)]
            inspector = sa.inspect(connection)
            assert set(inspector.get_table_names()) == set(metadata.tables) | set(
                metadata_v2.tables
            ) | set(metadata_v3.tables) | set(metadata_v4.tables) | set(
                metadata_v5.tables
            ) | set(
                metadata_v6.tables
            ) | set(
                metadata_v7.tables
            ) | set(
                metadata_v8.tables
            ) | set(
                metadata_v9.tables
            ) | set(
                metadata_v10.tables
            ) | {
                "alembic_version"
            }
            assert set(inspector.get_view_names()) == {
                name for name, _ in VIEW_DEFINITIONS
            }
            connection.exec_driver_sql("PRAGMA foreign_keys = ON")
            seed(connection)
            seed(connection)
            assert connection.scalar(sa.text("SELECT COUNT(*) FROM candidate")) == 200
            assert connection.exec_driver_sql("PRAGMA foreign_key_check").all() == []
            for name, _ in VIEW_DEFINITIONS:
                connection.execute(sa.text(f"SELECT * FROM {name}")).all()
        command.downgrade(config, "base")
        with engine.connect() as connection:
            assert sa.inspect(connection).get_table_names() == ["alembic_version"]
            assert sa.inspect(connection).get_view_names() == []
        command.upgrade(config, "head")
        with engine.connect() as connection:
            assert connection.scalar(sa.text("SELECT COUNT(*) FROM candidate")) == 0
    finally:
        engine.dispose()


def test_postgresql_offline_upgrade_and_downgrade(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/journey")
    output = StringIO()
    config = Config("alembic.ini", output_buffer=output)
    command.upgrade(config, "head", sql=True)
    sql = output.getvalue()
    assert "CREATE EXTENSION IF NOT EXISTS vector" in sql
    assert "VECTOR(1024)" in sql
    assert "USING hnsw" in sql
    assert "CREATE TYPE journey_state" in sql
    assert (
        sql.count("CREATE TABLE ")
        == len(metadata.tables)
        + len(metadata_v2.tables)
        + len(metadata_v3.tables)
        + len(metadata_v4.tables)
        + len(metadata_v5.tables)
        + len(metadata_v6.tables)
        + len(metadata_v7.tables)
        + len(metadata_v8.tables)
        + len(metadata_v9.tables)
        + len(metadata_v10.tables)
        + 1
    )
    assert sql.count("CREATE VIEW ") == 6
    output.seek(0)
    output.truncate(0)
    command.downgrade(config, "0009:base", sql=True)
    sql = output.getvalue()
    assert sql.count("DROP VIEW IF EXISTS ") == 6
    assert (
        sql.count("DROP TABLE ")
        == len(metadata.tables)
        + len(metadata_v2.tables)
        + len(metadata_v3.tables)
        + len(metadata_v4.tables)
        + len(metadata_v5.tables)
        + len(metadata_v6.tables)
        + len(metadata_v7.tables)
        + len(metadata_v8.tables)
        + len(metadata_v9.tables)
        + 1
    )
    assert "DROP TYPE journey_state" in sql
    assert "DROP EXTENSION" not in sql
