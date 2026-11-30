"""Row → RAGaaS document rendering (P8-7 R1.1/R2.1).

A ``CollectionSpec`` is the in-memory shape of one ``app.ragaas_flags`` row
(seeded from a table's ``ragaas:`` block in ``dictionary/``). ``render_document``
turns a committed ``data.*`` row into the wire document:

- id: ``se-engine://<table>/<pk>`` — deterministic, so re-ingest is idempotent
  and delete/purge sweeps can be reconstructed from the audit trail
  (pipeline-accepted, verified live in R0c).
- url/source: the owning SharePoint workbook URL + ``#<table>/<pk>`` fragment —
  end-user-resolvable citations that satisfy the vendor's cisco.com-hosted
  rule (decision approved 2026-07-15).
- title: REQUIRED by the vendor pipeline (R0b) — rendered from title_template.
- Templates use ``{column}`` placeholders; a missing column renders as ""
  (logged) rather than failing the publish.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Mapping

import structlog
from pydantic import BaseModel

from .schemas import IngestDocument, IngestMetadata

log = structlog.get_logger(__name__)


class CollectionSpec(BaseModel):
    """One opted-in table's rendering contract (from app.ragaas_flags)."""

    table: str
    collection: str
    pk_column: str
    opt_in: bool = True
    title_template: str
    doc_template: str
    accesslevel: list[str] = []
    doctype: str = ""
    description_template: str = ""
    # The owning workbook's SharePoint URL (from app.table_registry.sharepoint_path).
    workbook_url: str = ""
    # secure_query Filter-list JSON (row predicate; evaluated by the publisher).
    row_filter: list[dict[str, Any]] = []


class _SafeRow(dict):
    """format_map helper: unknown columns render empty instead of raising."""

    def __init__(self, table: str, row: Mapping[str, Any]) -> None:
        super().__init__(row)
        self._table = table

    def __missing__(self, key: str) -> str:
        log.warning("ragaas_template_missing_column", table=self._table, column=key)
        return ""


def doc_id(table: str, pk: Any) -> str:
    return f"se-engine://{table}/{pk}"


def _render(template: str, table: str, row: Mapping[str, Any]) -> str:
    safe = _SafeRow(table, {k: ("" if v is None else v) for k, v in row.items()})
    return template.format_map(safe)


def _last_updated(row: Mapping[str, Any]) -> str:
    """YYYY-MM-DD from the row's _ingested_at (the v1 lastupdateddate proxy)."""
    v = row.get("_ingested_at")
    if isinstance(v, (datetime, date)):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, str) and v:
        return v[:10]
    return date.today().strftime("%Y-%m-%d")


def render_document(spec: CollectionSpec, row: Mapping[str, Any], user_id: str) -> IngestDocument:
    pk = row[spec.pk_column]
    url = f"{spec.workbook_url}#{spec.table}/{pk}" if spec.workbook_url else doc_id(spec.table, pk)
    return IngestDocument(
        action="add",
        user_id=user_id,
        id=doc_id(spec.table, pk),
        url=url,
        text=_render(spec.doc_template, spec.table, row),
        lastupdateddate=_last_updated(row),
        additional_metadata=IngestMetadata(
            title=_render(spec.title_template, spec.table, row),
            description=(
                _render(spec.description_template, spec.table, row)
                if spec.description_template
                else ""
            ),
            source=url,
            status="active",
            accesslevel=list(spec.accesslevel),
            doctype=spec.doctype or spec.collection,
        ),
    )
