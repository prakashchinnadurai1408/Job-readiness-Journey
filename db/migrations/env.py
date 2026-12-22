"""Alembic environment configuration."""

import os
import sys
from logging.config import fileConfig

from sqlalchemy import engine_from_config, pool
from alembic import context

# Add project root to path for db.schema_v1 import
sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(__file__))))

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

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = [
    metadata,
    metadata_v2,
    metadata_v3,
    metadata_v4,
    metadata_v5,
    metadata_v6,
    metadata_v7,
    metadata_v8,
    metadata_v9,
    metadata_v10,
]

# Never use a checked-in database credential, including for offline SQL.
url = os.environ.get("DATABASE_URL") or config.get_main_option("sqlalchemy.url")
if not url:
    raise RuntimeError("DATABASE_URL is required")
config.set_main_option("sqlalchemy.url", url.replace("%", "%%"))


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        compare_server_default=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            compare_server_default=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
