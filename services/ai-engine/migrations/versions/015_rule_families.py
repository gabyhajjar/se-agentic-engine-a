"""Two new declarative rule families: anti-join and cross-table join (Lane K).

``app.rules`` gains a ``family`` discriminator — default ``date_threshold``,
so every existing row keeps exactly its v1 behavior — plus per-family columns:

- ``anti_join`` — "source rows lacking a matching row in ``anti_table``"
  (interaction playbook #2 chaser, #12 cadence pulses).
  ``anti_join_source_column`` = ``anti_join_target_column`` carries the
  equality match; ``anti_filters`` (secure_query Filter JSON) restricts the
  anti side. When ``anti_date_column`` is set the threshold is an anti-side
  recency window (mode a: "no fresh-enough anti row"); when NULL the source
  ages on ``date_column`` exactly like v1 and ANY anti row suppresses
  (mode b: "aged source row with no anti row at all").
- ``join`` — "source rows that DO have a matching row in ``join_table``"
  (playbook #13 sentinel joins). ``join_filters`` restricts the match;
  ``join_display_column`` feeds the ``{jdisplay}`` template field.

``date_column`` drops its NOT NULL: in anti_join mode (a) the clock lives on
the anti table, so the source date is optional (renders ``{days}`` when set).

Idempotent DDL; fresh stacks create the same shape via
``ops/db-init/04_app_tables.sql``. No grant changes.

Revision ID: 015_rule_families
Revises: 014_sla_descriptions
Create Date: 2026-07-07
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "015_rule_families"
down_revision: Union[str, None] = "014_sla_descriptions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_NEW_COLUMNS: tuple[tuple[str, str], ...] = (
    ("family", "TEXT NOT NULL DEFAULT 'date_threshold'"),
    ("anti_table", "TEXT"),
    ("anti_join_source_column", "TEXT"),
    ("anti_join_target_column", "TEXT"),
    ("anti_filters", "JSONB"),
    ("anti_date_column", "TEXT"),
    ("join_table", "TEXT"),
    ("join_source_column", "TEXT"),
    ("join_target_column", "TEXT"),
    ("join_filters", "JSONB"),
    ("join_display_column", "TEXT"),
)


def upgrade() -> None:
    for name, ddl in _NEW_COLUMNS:
        op.execute(
            f"ALTER TABLE app.rules ADD COLUMN IF NOT EXISTS {name} {ddl}"
        )
    op.execute("ALTER TABLE app.rules ALTER COLUMN date_column DROP NOT NULL")


def downgrade() -> None:
    for name, _ddl in _NEW_COLUMNS:
        op.execute(f"ALTER TABLE app.rules DROP COLUMN IF EXISTS {name}")
    # Rows that only made sense under the new families (no source date clock)
    # cannot satisfy the v1 NOT NULL — drop them before restoring it.
    op.execute("DELETE FROM app.rules WHERE date_column IS NULL")
    op.execute("ALTER TABLE app.rules ALTER COLUMN date_column SET NOT NULL")
