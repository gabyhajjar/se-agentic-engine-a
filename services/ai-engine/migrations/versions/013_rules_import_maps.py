"""Rules and import maps become DB rows (W2).

``app.rules`` re-expresses the hardcoded nudge families as declarative rows of
the v1 "date-threshold" rule model (see ``dictionary/rules.yaml`` for the field
semantics): findings are rows of ``data.<source_table>`` matching ``filters``
(secure_query Filter JSON) whose ``date_column`` crossed ``threshold_days`` or
the SLA referenced by ``sla_ref`` (per-row when ``severity_column`` is set).
``app.import_maps`` holds one spec per import (header map, value maps,
transforms, upsert behavior), today file-loaded from
``dictionary/import-maps/*.yaml``.

Ground rule 11 (seed → DB → portal): ``dictionary/rules.yaml`` and
``dictionary/import-maps/*.yaml`` seed these tables on worker startup
(``ON CONFLICT DO NOTHING`` — existing rows, including portal edits, always
win), after which the admin portal owns the rows (CRUD + enable/disable +
preview/dry-run).

Grants: ``app_rw`` (worker) SELECT + INSERT (startup seeding); ``app_admin``
full DML (portal CRUD). Idempotent DDL + re-appliable GRANTs; fresh stacks
create the same shape via ``ops/db-init/04_app_tables.sql``.

Revision ID: 013_rules_import_maps
Revises: 012_dictionary_structure
Create Date: 2026-07-06
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "013_rules_import_maps"
down_revision: Union[str, None] = "012_dictionary_structure"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS app.rules (
            name             TEXT PRIMARY KEY,
            enabled          BOOLEAN NOT NULL DEFAULT true,
            description      TEXT,
            source_table     TEXT NOT NULL,
            id_column        TEXT NOT NULL,
            display_column   TEXT,
            account_column   TEXT,
            owner_column     TEXT,
            date_column      TEXT NOT NULL,
            extra_column     TEXT,
            severity_column  TEXT,
            filters          JSONB NOT NULL DEFAULT '[]',
            threshold_days   INTEGER,
            sla_ref          TEXT,
            inclusive        BOOLEAN NOT NULL DEFAULT false,
            marker           TEXT NOT NULL DEFAULT '⚪',
            escalate         BOOLEAN NOT NULL DEFAULT false,
            escalate_values  JSONB,
            entity_prefix    TEXT,
            line_template    TEXT NOT NULL,
            sort             INTEGER NOT NULL DEFAULT 0,
            updated_by       TEXT,
            updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS app.import_maps (
            name        TEXT PRIMARY KEY,
            enabled     BOOLEAN NOT NULL DEFAULT true,
            spec        JSONB NOT NULL,
            updated_by  TEXT,
            updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("GRANT SELECT, INSERT ON app.rules TO app_rw")
    op.execute("GRANT SELECT, INSERT ON app.import_maps TO app_rw")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON app.rules TO app_admin")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON app.import_maps TO app_admin")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS app.rules")
    op.execute("DROP TABLE IF EXISTS app.import_maps")
