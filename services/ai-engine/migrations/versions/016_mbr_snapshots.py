"""Per-MBR snapshot baseline for the exception ledger (playbook #14, Lane P).

One row per posted MBR digest: ``baseline`` captures the findings (entity
keys + rendered lines) and the pipeline tiles at post time. The next digest
diffs its findings against the LATEST row to compute the decision-closure
scorecard ("of last MBR's N exceptions, M closed"). Append-only from the
worker's perspective — closure math never mutates history.

``app_rw`` (worker) reads the latest baseline and inserts the new one;
``app_admin`` can inspect. Idempotent DDL; fresh stacks create the same
shape via ``ops/db-init/04_app_tables.sql``.

Revision ID: 016_mbr_snapshots
Revises: 015_rule_families
Create Date: 2026-07-07
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "016_mbr_snapshots"
down_revision: Union[str, None] = "015_rule_families"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS app.mbr_snapshots (
            id          BIGSERIAL PRIMARY KEY,
            taken_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            baseline    JSONB NOT NULL
        )
        """
    )
    op.execute("GRANT SELECT, INSERT ON app.mbr_snapshots TO app_rw")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE app.mbr_snapshots_id_seq TO app_rw")
    op.execute("GRANT SELECT ON app.mbr_snapshots TO app_admin")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS app.mbr_snapshots")
