"""Read-only cache of `app.table_registry` rows (status='live') + reflect_table."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone

from sqlalchemy import BigInteger, Boolean, Column, Date, DateTime, MetaData, Numeric
from sqlalchemy import Table as SATable
from sqlalchemy import Text, text
from sqlalchemy.ext.asyncio import AsyncSession

from .errors import IdentifierError

# Internal columns present on every data.* table (per 02-data-model.md).
# Populated after the TableColumnSpec dataclass is defined, just below.
INTERNAL_COLUMN_SPECS: dict[str, "TableColumnSpec"] = {}

_SQL_TYPE_TO_SA = {
    "TEXT": Text,
    "BIGINT": BigInteger,
    "NUMERIC": Numeric,
    "BOOLEAN": Boolean,
    "DATE": Date,
    "TIMESTAMPTZ": lambda: DateTime(timezone=True),
}


@dataclass
class TableColumnSpec:
    name: str
    sql_type: str
    nullable: bool = True
    source_header: str | None = None


@dataclass
class RegistryEntry:
    id: int
    internal_name: str
    pk_column: str
    columns: list[TableColumnSpec]
    sharepoint_file_id: str
    sharepoint_path: str
    sheet_name: str
    last_seen_etag: str | None
    last_synced_at: datetime | None
    status: str
    pk_strategy: str = "natural"  # 'natural' | 'surrogate_seq'

    def column_names(self) -> set[str]:
        return {c.name for c in self.columns}

    def is_surrogate_pk(self) -> bool:
        return self.pk_strategy == "surrogate_seq"


# Populate after class is defined.
INTERNAL_COLUMN_SPECS = {
    "_id": TableColumnSpec(name="_id", sql_type="BIGINT", nullable=False),
    "_source_row": TableColumnSpec(name="_source_row", sql_type="BIGINT", nullable=True),
    "_ingested_at": TableColumnSpec(name="_ingested_at", sql_type="TIMESTAMPTZ", nullable=False),
    "_row_hash": TableColumnSpec(name="_row_hash", sql_type="TEXT", nullable=False),
}


def sql_type_to_python(sql_type: str) -> type:
    """The Python type that secure_query expects after coercion."""
    return {
        "TEXT": str,
        "BIGINT": int,
        "NUMERIC": float,
        "BOOLEAN": bool,
        "DATE": date,
        "TIMESTAMPTZ": datetime,
    }[sql_type]


class TableRegistry:
    """Lazy, refreshable cache of registry rows. Single-process; the cache is
    rebuilt on `refresh()`. Concurrent reads are safe."""

    def __init__(self) -> None:
        self._by_internal: dict[str, RegistryEntry] = {}
        self._sa_tables: dict[str, SATable] = {}
        self._metadata: MetaData = MetaData()

    async def refresh(self, db: AsyncSession) -> None:
        rows = (
            await db.execute(
                text(
                    """
                    SELECT id, internal_name, pk_column, pk_strategy, columns,
                           sharepoint_file_id, sharepoint_path, sheet_name,
                           last_seen_etag, last_synced_at, status
                    FROM app.table_registry
                    WHERE status = 'live'
                    """
                )
            )
        ).all()
        new_by_name: dict[str, RegistryEntry] = {}
        for r in rows:
            cols_raw = r.columns or []
            cols = [
                TableColumnSpec(
                    name=c["name"],
                    sql_type=c["sql_type"],
                    nullable=c.get("nullable", True),
                    source_header=c.get("source_header"),
                )
                for c in cols_raw
            ]
            new_by_name[r.internal_name] = RegistryEntry(
                id=r.id,
                internal_name=r.internal_name,
                pk_column=r.pk_column,
                columns=cols,
                sharepoint_file_id=r.sharepoint_file_id,
                sharepoint_path=r.sharepoint_path,
                sheet_name=r.sheet_name,
                last_seen_etag=r.last_seen_etag,
                last_synced_at=r.last_synced_at,
                status=r.status,
                pk_strategy=getattr(r, "pk_strategy", "natural") or "natural",
            )
        self._by_internal = new_by_name
        # Invalidate SQLAlchemy Table cache — rebuild lazily on next reflect.
        self._sa_tables.clear()
        self._metadata = MetaData()

    def get(self, internal_name: str) -> RegistryEntry:
        entry = self._by_internal.get(internal_name)
        if entry is None:
            raise IdentifierError(f"unknown or non-live table: {internal_name}")
        return entry

    def list_live(self) -> list[RegistryEntry]:
        return list(self._by_internal.values())

    def reflect_table(self, entry: RegistryEntry) -> SATable:
        cached = self._sa_tables.get(entry.internal_name)
        if cached is not None:
            return cached

        columns: list[Column] = []
        # Internal columns (synthetic — not in registry.columns).
        columns.append(Column("_id", BigInteger, primary_key=True))
        columns.append(Column("_source_row", BigInteger))
        columns.append(Column("_ingested_at", DateTime(timezone=True)))
        columns.append(Column("_row_hash", Text))
        # Registered columns.
        for c in entry.columns:
            sa_type = _SQL_TYPE_TO_SA[c.sql_type]
            instance = sa_type() if callable(sa_type) else sa_type
            columns.append(Column(c.name, instance, nullable=c.nullable))

        sa_table = SATable(
            entry.internal_name,
            self._metadata,
            *columns,
            schema="data",
        )
        self._sa_tables[entry.internal_name] = sa_table
        return sa_table


# Module-level helper: convert a TIMESTAMPTZ string to aware datetime.
def parse_timestamptz(value: object) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str):
        s = value.replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    raise ValueError(f"cannot parse TIMESTAMPTZ from {type(value).__name__}")
