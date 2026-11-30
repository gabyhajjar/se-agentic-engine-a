"""Nudge dedupe log for the rules engine (P8-4).

One row per (rule, entity) finding, upserted with the last time it was
nudged. The rules engine re-nudges only after ``rules.nudge_cooldown_hours``
(a runtime setting) — without this, every scan would re-post every open
finding. ``app_rw`` (worker) owns the writes; ``app_admin`` can inspect.

Revision ID: 011_nudge_log
Revises: 010_dictionary_tables
Create Date: 2026-07-03
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "011_nudge_log"
down_revision: Union[str, None] = "010_dictionary_tables"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS app.nudge_log (
            rule        TEXT NOT NULL,
            entity_key  TEXT NOT NULL,
            sent_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
            PRIMARY KEY (rule, entity_key)
        )
        """
    )
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON app.nudge_log TO app_rw")
    op.execute("GRANT SELECT ON app.nudge_log TO app_admin")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS app.nudge_log")
