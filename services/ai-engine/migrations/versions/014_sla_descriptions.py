"""SLA descriptions: what each threshold means, next to where it is edited.

``app.sla_settings`` gains a ``description`` column so the portal can show the
meaning of each threshold (which date column it measures, what happens when it
trips, whether the backing rule family is live yet) instead of a bare name +
number. Ground rule 11 (seed → DB → portal): ``dictionary/dictionary.yaml``
§ ``sla_descriptions`` fills the column on worker startup, but only where it
is NULL/empty — a description edited in the portal is never overwritten.

Idempotent DDL (``ADD COLUMN IF NOT EXISTS``); fresh stacks create the same
shape via ``ops/db-init/04_app_tables.sql``. No new grants: ``app_rw`` already
holds SELECT + INSERT and ``app_admin`` full DML on ``app.sla_settings``.

Revision ID: 014_sla_descriptions
Revises: 013_rules_import_maps
Create Date: 2026-07-06
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "014_sla_descriptions"
down_revision: Union[str, None] = "013_rules_import_maps"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE app.sla_settings ADD COLUMN IF NOT EXISTS description TEXT"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE app.sla_settings DROP COLUMN IF EXISTS description")
