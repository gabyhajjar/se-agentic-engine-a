"""Per-table RAGaaS collection flags (P8-7 R1.4).

``app.ragaas_flags`` holds one row per table opted into a CIRCUIT RAGaaS
collection: the rendering contract (title/doc/description templates), the
``row_filter`` predicate (secure_query Filter JSON — rows leaving the
predicate are unpublished, build-plan invariant 3), the ``accesslevel`` role
list stamped into each document's metadata (and from which the
``knowledge:<collection>:read`` grants are derived — invariant 7), and
``last_synced_at`` for backfill/drift bookkeeping.

Ground rule 11 (seed → DB → portal): ``ragaas:`` blocks in
``dictionary/tables/*.yaml`` seed this table on worker startup
(``ON CONFLICT DO NOTHING`` — existing rows, including portal edits, always
win), after which the admin portal owns the rows. Editing ``accesslevel`` or
a template auto-enqueues a table backfill; flipping ``opt_in`` off triggers
bulk delete of the table's documents (invariant 4 — wired in R2).

Grants: ``app_rw`` (worker) SELECT + INSERT (startup seeding) + UPDATE on
``last_synced_at``; ``app_admin`` full DML (portal CRUD). Idempotent DDL;
fresh stacks create the same shape via ``ops/db-init/04_app_tables.sql``.

Revision ID: 017_ragaas_flags
Revises: 016_mbr_snapshots
Create Date: 2026-07-15
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "017_ragaas_flags"
down_revision: Union[str, None] = "016_mbr_snapshots"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS app.ragaas_flags (
            table_name           TEXT PRIMARY KEY,
            opt_in               BOOLEAN NOT NULL DEFAULT false,
            collection           TEXT NOT NULL,
            title_template       TEXT NOT NULL,
            doc_template         TEXT NOT NULL,
            description_template TEXT NOT NULL DEFAULT '',
            row_filter           JSONB NOT NULL DEFAULT '[]',
            accesslevel          JSONB NOT NULL DEFAULT '[]',
            doctype              TEXT NOT NULL DEFAULT '',
            last_synced_at       TIMESTAMPTZ,
            updated_at           TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("GRANT SELECT, INSERT, UPDATE ON app.ragaas_flags TO app_rw")
    op.execute(
        "GRANT SELECT, INSERT, UPDATE, DELETE ON app.ragaas_flags TO app_admin"
    )


def downgrade() -> None:
    # Additive table; inert while opt_in rows are absent and the
    # features.ragaas_* switches are off. Keep on downgrade (repo convention:
    # idempotent, upgrade-only migrations).
    pass
