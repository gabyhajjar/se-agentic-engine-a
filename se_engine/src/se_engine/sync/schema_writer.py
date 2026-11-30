"""Idempotent CREATE TABLE data.<internal_name> from a registry entry.

Runtime ``data.*`` DDL — the only place dynamic DDL runs (Alembic never creates
``data.*`` tables). Today the ``SchemaWriter`` connects with
``POSTGRES_DSN_APP_OWNER`` (the ``app_owner`` role) because ``app_rw`` lacks
``CREATE`` on the ``data`` schema. Under the redesign, the R1 grant
(``GRANT CREATE ON SCHEMA data TO app_rw``) lets the ``worker`` run this DDL
under ``app_rw`` and drop ``app_owner`` entirely; that grant + the DSN switch
are applied LATER by the orchestrator (see
architecture-redesign/05-data-and-secure-query.md § R1). The DDL emitted here is
identical either way — this move is behavior-preserving.

The sql_type→column-DDL map is a closed set, so the ``columns`` array cannot
inject SQL even if the registry row were tampered with.
"""

from __future__ import annotations

import structlog
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from se_engine.sync.ingester.errors import SyncIngesterError
from se_engine.sync.ingester.schemas import ColumnSpec, TableRegistryEntry

log = structlog.get_logger(__name__)

SQL_TYPE_DDL = {
    "TEXT": "TEXT",
    "BIGINT": "BIGINT",
    "NUMERIC": "NUMERIC",
    "BOOLEAN": "BOOLEAN",
    "DATE": "DATE",
    "TIMESTAMPTZ": "TIMESTAMPTZ",
}


# Postgres allows up to 63 bytes; we just rely on identifier quoting and
# reject obviously bogus names.
import re

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,62}$")


def _quote(ident: str) -> str:
    """Quote a SQL identifier. Reject anything that looks fishy first."""
    if not _IDENT_RE.match(ident):
        raise SyncIngesterError(f"invalid SQL identifier: {ident!r}")
    return '"' + ident.replace('"', '""') + '"'


def build_create_table_sql(entry: TableRegistryEntry) -> str:
    """Return the CREATE TABLE statement for a registered table."""
    if entry.pk_column not in {c.name for c in entry.columns}:
        raise SyncIngesterError(
            f"pk_column {entry.pk_column!r} not in registered columns"
        )

    col_defs: list[str] = [
        '"_id" BIGSERIAL PRIMARY KEY',
        '"_source_row" INTEGER',
        '"_ingested_at" TIMESTAMPTZ NOT NULL DEFAULT now()',
        '"_row_hash" TEXT NOT NULL',
    ]

    seen_names: set[str] = set()
    for col in entry.columns:
        if col.name in seen_names:
            raise SyncIngesterError(f"duplicate column name {col.name!r}")
        seen_names.add(col.name)
        ddl_type = SQL_TYPE_DDL.get(col.sql_type)
        if ddl_type is None:
            raise SyncIngesterError(f"unsupported sql_type {col.sql_type!r}")
        nullable_clause = "" if col.nullable else " NOT NULL"
        unique_clause = " UNIQUE" if col.name == entry.pk_column else ""
        # The PK column is also NOT NULL implicitly.
        if col.name == entry.pk_column and not col.nullable:
            unique_clause = " UNIQUE"
        col_defs.append(f"{_quote(col.name)} {ddl_type}{nullable_clause}{unique_clause}")

    table = f"data.{_quote(entry.internal_name)}"
    body = ",\n  ".join(col_defs)
    return f"CREATE TABLE IF NOT EXISTS {table} (\n  {body}\n)"


def build_pk_index_sql(entry: TableRegistryEntry) -> str:
    idx = _quote(f"{entry.internal_name}_pk_idx")
    table = f"data.{_quote(entry.internal_name)}"
    return f"CREATE INDEX IF NOT EXISTS {idx} ON {table} ({_quote(entry.pk_column)})"


def build_hash_index_sql(entry: TableRegistryEntry) -> str:
    idx = _quote(f"{entry.internal_name}_hash_idx")
    table = f"data.{_quote(entry.internal_name)}"
    return f"CREATE INDEX IF NOT EXISTS {idx} ON {table} (\"_row_hash\")"


class SchemaWriter:
    def __init__(self, dsn_app_owner: str) -> None:
        if not dsn_app_owner:
            raise SyncIngesterError(
                "POSTGRES_DSN_APP_OWNER not configured — required for schema_writer"
            )
        self._engine: AsyncEngine = create_async_engine(dsn_app_owner, pool_size=1)

    async def aclose(self) -> None:
        await self._engine.dispose()

    async def ensure_table(self, entry: TableRegistryEntry) -> bool:
        """Returns True if the table was newly created; False if it already existed."""
        async with self._engine.begin() as conn:
            existed = (
                await conn.execute(
                    text(
                        "SELECT 1 FROM information_schema.tables "
                        "WHERE table_schema='data' AND table_name=:n"
                    ),
                    {"n": entry.internal_name},
                )
            ).first()
            if existed is not None:
                return False

            ddl = build_create_table_sql(entry)
            await conn.execute(text(ddl))
            await conn.execute(text(build_pk_index_sql(entry)))
            await conn.execute(text(build_hash_index_sql(entry)))
        log.info("data_table_created", table=entry.internal_name)
        return True

    async def add_column(
        self,
        internal_name: str,
        column_name: str,
        sql_type: str,
        nullable: bool = True,
    ) -> bool:
        """ALTER TABLE data.<internal_name> ADD COLUMN — the W1 column-add path.

        Returns True if the column was actually added; False if it already
        existed. ``nullable=False`` is refused outright: the live sheet has no
        values for the new column yet, so a NOT NULL column could never ingest.
        The sql_type goes through the closed ``SQL_TYPE_DDL`` map and both
        identifiers through the ``_quote`` guard, so nothing caller-supplied is
        interpolated unvalidated.
        """
        if not nullable:
            raise ValueError(
                "add_column refuses nullable=False: the live sheet has no "
                "values for the new column yet"
            )
        ddl_type = SQL_TYPE_DDL.get(sql_type)
        if ddl_type is None:
            raise ValueError(f"unsupported sql_type {sql_type!r}")
        ddl = (
            f"ALTER TABLE data.{_quote(internal_name)} "
            f"ADD COLUMN IF NOT EXISTS {_quote(column_name)} {ddl_type}"
        )
        async with self._engine.begin() as conn:
            existed = (
                await conn.execute(
                    text(
                        "SELECT 1 FROM information_schema.columns "
                        "WHERE table_schema='data' AND table_name=:t "
                        "AND column_name=:c"
                    ),
                    {"t": internal_name, "c": column_name},
                )
            ).first()
            if existed is not None:
                return False
            await conn.execute(text(ddl))
        log.info(
            "data_column_added",
            table=internal_name,
            column=column_name,
            sql_type=sql_type,
        )
        return True
