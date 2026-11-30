"""Canonical-key registry: dictionary structure becomes runtime data (W1).

``app.dictionary_keys`` holds the canonical-key validation patterns
(``sav_id``, ``deal_id``, ``person_email``, …) that today live only in
``dictionary/dictionary.yaml § keys``. Ground rule 11 (seed → DB → portal):
the YAML seeds this table on worker startup (``ON CONFLICT DO NOTHING`` —
existing rows, including portal edits, always win), after which the admin
portal owns the rows. The runtime dictionary validator reads them through a
TTL cache, so a pattern edited in the portal takes effect at the next ingest
with no restart. Keys without a pattern in the YAML (platform-minted
surrogate ids) are not seeded — there is nothing to validate.

Grants: ``app_rw`` (worker) SELECT + INSERT (startup seeding); ``app_admin``
full DML (portal CRUD). Idempotent DDL + re-appliable GRANTs; fresh stacks
create the same shape via ``ops/db-init/04_app_tables.sql``.

Revision ID: 012_dictionary_structure
Revises: 011_nudge_log
Create Date: 2026-07-06
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "012_dictionary_structure"
down_revision: Union[str, None] = "011_nudge_log"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS app.dictionary_keys (
            name        TEXT PRIMARY KEY,
            pattern     TEXT NOT NULL,
            sql_type    TEXT NOT NULL DEFAULT 'TEXT',
            minted_by   TEXT,
            description TEXT,
            updated_by  TEXT,
            updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("GRANT SELECT, INSERT ON app.dictionary_keys TO app_rw")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON app.dictionary_keys TO app_admin")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS app.dictionary_keys")
