"""Let the app_ro dashboard render process read app.settings.

The dashboard render container (DB role ``app_ro``, SELECT-only) became a
``RuntimeSettings`` reader so ``dashboards.renderer`` and
``dashboards.drill_row_limit`` are portal-editable and hot-reloadable
(ground rule 11, seed → DB → portal). ``RuntimeSettings.get`` fails open to
the env/code baseline on any DB error, so WITHOUT this grant the process would
silently ignore every override; this grant lets it actually see them.

Read-only: SELECT only, matching the role's contract. Idempotent (GRANT is a
no-op if already held); fresh stacks get the same grant via
``ops/db-init/04_app_tables.sql``.

Revision ID: 018_dashboards_settings_grant
Revises: 017_ragaas_flags
Create Date: 2026-07-17
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "018_dashboards_settings_grant"
down_revision: Union[str, None] = "017_ragaas_flags"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("GRANT SELECT ON app.settings TO app_ro")


def downgrade() -> None:
    # Additive read grant; keep on downgrade (repo convention: idempotent,
    # upgrade-only migrations).
    pass
