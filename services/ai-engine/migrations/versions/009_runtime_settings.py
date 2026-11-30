"""Runtime settings store — the config-over-code backbone (P8-10).

``app.settings`` holds runtime OVERRIDES only: one JSONB value per dotted key
(e.g. ``sync.poll_interval_seconds``). Absence of a row means "use the baseline"
(env var if set, else the code default) — see ``se_engine/runtime_settings.py``
for the definition registry, validation, and the cached client with Redis
pub/sub invalidation. The admin portal is the only writer (ground rule 11 in
``architecture-portfolio/00-readme.md``); every change is audited by the route.

Grants: ``app_rw`` (worker) reads overrides; ``app_admin`` manages them
(SELECT/INSERT/UPDATE/DELETE + nothing else — there is no sequence, the key is
the PK). ``app_ro``/``app_mcp`` deliberately get nothing: the public read roles
have no business reading operational knobs.

Idempotent: ``CREATE TABLE IF NOT EXISTS`` + re-appliable GRANTs. Fresh stacks
create the same shape via ``ops/db-init/04_app_tables.sql`` (updated in the same
commit), after which this revision is a pure no-op.

Revision ID: 009_runtime_settings
Revises: 008_registry_multisheet
Create Date: 2026-07-03
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "009_runtime_settings"
down_revision: Union[str, None] = "008_registry_multisheet"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS app.settings (
            key         TEXT PRIMARY KEY,
            value       JSONB NOT NULL,
            updated_by  TEXT,
            updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("GRANT SELECT ON app.settings TO app_rw")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON app.settings TO app_admin")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS app.settings")
