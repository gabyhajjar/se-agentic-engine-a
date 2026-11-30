"""Alembic env. Reads DSN from POSTGRES_DSN; expects app_owner connection string."""

from __future__ import annotations

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# We don't use SQLAlchemy ORM metadata for the v1 baseline — DDL is owned by
# ops/db-init at the moment and Alembic just records the version. Adding tables
# in future migrations works either way.
target_metadata = None


def _resolve_dsn() -> str:
    """Prefer POSTGRES_DSN_APP_OWNER (DDL role); fall back to POSTGRES_DSN.

    Alembic uses a sync driver, so strip the +asyncpg if present.
    """
    dsn = os.environ.get("POSTGRES_DSN_APP_OWNER") or os.environ.get("POSTGRES_DSN")
    if not dsn:
        raise RuntimeError("POSTGRES_DSN_APP_OWNER or POSTGRES_DSN must be set")
    return dsn.replace("+asyncpg", "")


VERSION_TABLE_SCHEMA = "app"


def run_migrations_offline() -> None:
    context.configure(
        url=_resolve_dsn(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        version_table_schema=VERSION_TABLE_SCHEMA,
        include_schemas=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    cfg = config.get_section(config.config_ini_section) or {}
    cfg["sqlalchemy.url"] = _resolve_dsn()
    connectable = engine_from_config(cfg, prefix="sqlalchemy.", poolclass=pool.NullPool)
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            version_table_schema=VERSION_TABLE_SCHEMA,
            include_schemas=True,
            # 019 opens a second connection and would wait forever on locks held
            # by earlier revisions if all of them shared one transaction.
            transaction_per_migration=True,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
