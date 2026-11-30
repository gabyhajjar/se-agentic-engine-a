"""Add app.table_registry.pk_strategy.

Distinguishes a caller-supplied natural primary key ('natural') from a
server-managed surrogate key ('surrogate_seq'). For surrogate tables,
ai-engine's insert_row assigns the next id (advisory-lock + max(pk)+1) and
writes it back to the SharePoint file, so new rows keep a populated key.

For fresh stacks, ops/db-init/04_app_tables.sql already declares the column.
This migration is for stacks deployed before the surrogate-PK feature.

Revision ID: 003_table_registry_pk_strategy
Revises: 002_app_admin_role
Create Date: 2026-05-25
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "003_table_registry_pk_strategy"
down_revision: Union[str, None] = "002_app_admin_role"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE app.table_registry "
        "ADD COLUMN IF NOT EXISTS pk_strategy TEXT NOT NULL DEFAULT 'natural'"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE app.table_registry DROP COLUMN IF EXISTS pk_strategy")
