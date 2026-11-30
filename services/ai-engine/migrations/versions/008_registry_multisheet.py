"""Multi-sheet workbooks: registry uniqueness becomes (sharepoint_file_id, sheet_name).

P8-2 (architecture-portfolio/01-ecosystem-map.md). One SharePoint workbook may now
back several ``data.*`` tables — one registry row per sheet. The shared
``sharepoint_file_id`` value is the "same workbook" indicator; a new nullable
``engine`` column tags each table with its owning portfolio tenant (e.g.
``1-pipeline-activities-be``) for grouping in the admin portal.

Runtime code needs NO change for this: ``sync-detector`` already polls per registry
row (each row carries its own ``last_seen_etag``), so a changed workbook naturally
fans out one ``queue:sync`` event per registered sheet, and ``sync-ingester``
already parses the specific ``sheet_name`` of its row. The single-column UNIQUE
constraint was the only blocker.

Idempotent both ways: ``DROP CONSTRAINT IF EXISTS`` + ``ADD COLUMN IF NOT EXISTS``
+ ``CREATE UNIQUE INDEX IF NOT EXISTS``. A fresh stack creates the final shape via
``ops/db-init/04_app_tables.sql`` (updated in the same commit), after which this
revision is a pure no-op. Runs as ``app_owner`` (the alembic connection), owner of
the ``app`` schema.

Revision ID: 008_registry_multisheet
Revises: 007_api_tokens_admin_grant
Create Date: 2026-07-03
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "008_registry_multisheet"
down_revision: Union[str, None] = "007_api_tokens_admin_grant"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1. The inline UNIQUE on sharepoint_file_id gets Postgres's default name.
    #    Fresh stacks (post-change db-init) never create it -> IF EXISTS no-ops.
    op.execute(
        "ALTER TABLE app.table_registry "
        "DROP CONSTRAINT IF EXISTS table_registry_sharepoint_file_id_key"
    )
    # 2. Composite uniqueness: same workbook OK, same (workbook, sheet) is not.
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS table_registry_file_sheet_uidx "
        "ON app.table_registry (sharepoint_file_id, sheet_name)"
    )
    # 3. Portfolio tenant tag (nullable; legacy rows simply have no engine).
    op.execute("ALTER TABLE app.table_registry ADD COLUMN IF NOT EXISTS engine TEXT")


def downgrade() -> None:
    # Restoring the single-file UNIQUE would fail if multi-sheet rows exist, so
    # the downgrade only removes what upgrade added and leaves uniqueness at the
    # composite level. The engine column is dropped (additive-only data).
    op.execute("ALTER TABLE app.table_registry DROP COLUMN IF EXISTS engine")
    # Composite index stays: it is strictly safer than no uniqueness at all.
