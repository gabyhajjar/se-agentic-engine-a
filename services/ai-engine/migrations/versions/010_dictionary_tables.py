"""Runtime dictionary vocabulary: taxonomy values + SLA thresholds (P8-1).

Ground rule 11 (seed → DB → portal): ``dictionary/dictionary.yaml`` seeds these
tables on worker startup (idempotent, existing rows win), after which the admin
portal owns them. The ingest validator reads ``app.taxonomy_values`` through a
TTL cache, so a portal edit is honored at the next ingest with no restart. The
rules engine (P8-4) will read ``app.sla_settings`` the same way.

Values are deactivated (``active = false``), never deleted, once data
references them.

Grants: ``app_rw`` (worker) SELECT + INSERT (startup seeding); ``app_admin``
full DML (portal CRUD). Idempotent DDL + re-appliable GRANTs; fresh stacks
create the same shape via ``ops/db-init/04_app_tables.sql``.

Revision ID: 010_dictionary_tables
Revises: 009_runtime_settings
Create Date: 2026-07-03
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "010_dictionary_tables"
down_revision: Union[str, None] = "009_runtime_settings"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS app.taxonomy_values (
            taxonomy    TEXT NOT NULL,
            value       TEXT NOT NULL,
            active      BOOLEAN NOT NULL DEFAULT true,
            sort        INTEGER NOT NULL DEFAULT 0,
            updated_by  TEXT,
            updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (taxonomy, value)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS app.sla_settings (
            name        TEXT PRIMARY KEY,
            params      JSONB NOT NULL,
            updated_by  TEXT,
            updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("GRANT SELECT, INSERT ON app.taxonomy_values TO app_rw")
    op.execute("GRANT SELECT, INSERT ON app.sla_settings TO app_rw")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON app.taxonomy_values TO app_admin")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON app.sla_settings TO app_admin")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS app.taxonomy_values")
    op.execute("DROP TABLE IF EXISTS app.sla_settings")
