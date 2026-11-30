"""Add app.dashboards.version + parent_id (dashboard lineage).

Edits/clones form a lineage instead of mutating a spec in place: a cloned/edited
dashboard is a brand-new row whose `parent_id` points at the source and whose
`version` is the parent's version + 1. The render side stays unaffected (the spec
JSON is unchanged; version/parent_id are columns, not spec fields).

Idempotent (ADD COLUMN IF NOT EXISTS) so it is a no-op on fresh stacks whose
db-init already has the columns, and a real add on stacks deployed earlier.

Revision ID: 004_dashboards_versioning
Revises: 003_table_registry_pk_strategy
Create Date: 2026-07-01
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "004_dashboards_versioning"
down_revision: Union[str, None] = "003_table_registry_pk_strategy"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE app.dashboards "
        "ADD COLUMN IF NOT EXISTS version INTEGER NOT NULL DEFAULT 1"
    )
    op.execute(
        "ALTER TABLE app.dashboards "
        "ADD COLUMN IF NOT EXISTS parent_id UUID REFERENCES app.dashboards(id)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS dashboards_parent_idx "
        "ON app.dashboards (parent_id)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS app.dashboards_parent_idx")
    op.execute("ALTER TABLE app.dashboards DROP COLUMN IF EXISTS parent_id")
    op.execute("ALTER TABLE app.dashboards DROP COLUMN IF EXISTS version")
