"""DB loaders for the RAGaaS publisher (P8-7 R2.3).

SQL doctrine (same as the rules engine / signals consumer): code-owned,
bound-parameter statements. The ONLY interpolated identifiers are the table
and pk-column names, and both come from ``app.table_registry`` — a
closed, registry-validated set (never LLM- or caller-supplied) — and are
quote-wrapped besides.
"""

from __future__ import annotations

from typing import Any, Mapping

import structlog
from sqlalchemy import text

from .config import Settings
from .renderer import CollectionSpec

log = structlog.get_logger(__name__)


def citation_url(sharepoint_path: str) -> str:
    """Full, cisco.com-hosted workbook URL for citations.

    ``table_registry.sharepoint_path`` is site-relative (``/Foo.xlsx``); the
    vendor suppresses reference links that are not cisco.com-hosted, so a
    relative url yields ``reference_urls=[]`` (verified live). Prefix with
    ``RAGAAS_CITATION_BASE_URL`` when configured; already-absolute paths and
    an unset base pass through unchanged."""
    path = sharepoint_path or ""
    if not path or path.startswith("http"):
        return path
    try:
        base = Settings().RAGAAS_CITATION_BASE_URL.rstrip("/")  # type: ignore[call-arg]
    except Exception:
        base = ""
    return f"{base}{path}" if base else path


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', "") + '"'


async def load_spec(session_factory: Any, table: str) -> CollectionSpec | None:
    """One ``app.ragaas_flags`` row joined with the registry (pk column +
    workbook URL). Returns None when the table has no flags row or no live
    registry entry — the publisher then skips (never opted in)."""
    try:
        async with session_factory() as db:
            row = (
                await db.execute(
                    text(
                        "SELECT f.table_name, f.opt_in, f.collection, "
                        "f.title_template, f.doc_template, "
                        "f.description_template, f.row_filter, f.accesslevel, "
                        "f.doctype, r.pk_column, r.sharepoint_path "
                        "FROM app.ragaas_flags f "
                        "JOIN app.table_registry r "
                        "ON r.internal_name = f.table_name "
                        "WHERE f.table_name = :t"
                    ),
                    {"t": table},
                )
            ).mappings().first()
    except Exception as e:
        log.warning("ragaas_spec_load_failed", table=table, error=str(e)[:160])
        return None
    if row is None:
        return None
    d = dict(row)
    for k in ("row_filter", "accesslevel"):
        if isinstance(d.get(k), str):
            import json

            try:
                d[k] = json.loads(d[k])
            except ValueError:
                d[k] = []
    return CollectionSpec(
        table=d["table_name"],
        collection=d["collection"],
        pk_column=d["pk_column"],
        opt_in=bool(d["opt_in"]),
        title_template=d["title_template"],
        doc_template=d["doc_template"],
        description_template=d.get("description_template") or "",
        accesslevel=list(d.get("accesslevel") or []),
        doctype=d.get("doctype") or "",
        workbook_url=citation_url(d.get("sharepoint_path") or ""),
        row_filter=list(d.get("row_filter") or []),
    )


async def load_row(
    session_factory: Any, spec: CollectionSpec, pk: str
) -> Mapping[str, Any] | None:
    """The CURRENT committed ``data.*`` row (invariant 1: re-read at consume).
    A missing row (deleted, or table not yet created) reads as None → the
    publisher deletes the document."""
    table_sql = f"data.{_quote(spec.table)}"
    pk_sql = _quote(spec.pk_column)
    try:
        async with session_factory() as db:
            row = (
                await db.execute(
                    text(
                        f"SELECT * FROM {table_sql} "
                        f"WHERE CAST({pk_sql} AS TEXT) = :pk LIMIT 1"
                    ),
                    {"pk": str(pk)},
                )
            ).mappings().first()
        return dict(row) if row is not None else None
    except Exception as e:
        log.warning(
            "ragaas_row_load_failed", table=spec.table, pk=pk, error=str(e)[:160]
        )
        return None


async def iter_pks(session_factory: Any, spec: CollectionSpec) -> list[str]:
    """Every current pk of the table, as text (backfill enumeration)."""
    table_sql = f"data.{_quote(spec.table)}"
    pk_sql = _quote(spec.pk_column)
    try:
        async with session_factory() as db:
            rows = (
                await db.execute(
                    text(f"SELECT CAST({pk_sql} AS TEXT) FROM {table_sql}")
                )
            ).all()
        return [r[0] for r in rows]
    except Exception as e:
        log.warning("ragaas_pks_load_failed", table=spec.table, error=str(e)[:160])
        return []


async def mark_resync(session_factory: Any, table: str) -> None:
    """Clear ``last_synced_at`` — 'this table needs a backfill' (invariant 5:
    a paused publish degrades to a re-sync marker, never a silent skip)."""
    try:
        async with session_factory() as db:
            await db.execute(
                text(
                    "UPDATE app.ragaas_flags SET last_synced_at = NULL "
                    "WHERE table_name = :t"
                ),
                {"t": table},
            )
            await db.commit()
    except Exception as e:
        log.warning("ragaas_mark_resync_failed", table=table, error=str(e)[:160])


async def mark_synced(session_factory: Any, table: str) -> None:
    """Stamp ``last_synced_at = now()`` after a completed backfill."""
    try:
        async with session_factory() as db:
            await db.execute(
                text(
                    "UPDATE app.ragaas_flags SET last_synced_at = now() "
                    "WHERE table_name = :t"
                ),
                {"t": table},
            )
            await db.commit()
    except Exception as e:
        log.warning("ragaas_mark_synced_failed", table=table, error=str(e)[:160])


async def list_flagged_tables(session_factory: Any) -> list[str]:
    """Every table with a flags row (backfill/verify enumeration)."""
    try:
        async with session_factory() as db:
            rows = (
                await db.execute(
                    text("SELECT table_name FROM app.ragaas_flags ORDER BY table_name")
                )
            ).all()
        return [r[0] for r in rows]
    except Exception as e:
        log.warning("ragaas_list_flagged_failed", error=str(e)[:160])
        return []
