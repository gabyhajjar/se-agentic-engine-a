"""Baseline. The actual DDL is in ops/db-init/*.sql; this migration is empty so
fresh stacks can `alembic upgrade head` (with init SQL having already created
the tables) and existing stacks can `alembic stamp head` to record the version.

Future migrations build forward from here as schema evolves.

Revision ID: 001_baseline
Revises:
Create Date: 2026-05-19
"""

from typing import Sequence, Union

revision: str = "001_baseline"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
