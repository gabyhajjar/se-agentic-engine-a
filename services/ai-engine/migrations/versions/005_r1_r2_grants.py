"""R1 + R2 role fixes for the redesigned 7+1 topology.

R1 — grant ``CREATE ON SCHEMA data`` to ``app_rw`` so the single ``worker``
creates ``data.*`` tables at runtime under ``app_rw`` (via
``se_engine.sync.schema_writer``) instead of dragging ``app_owner`` into a
long-running process. ``app_owner`` stays exclusive to this ``migrate`` job.

R2 — retire the ``dashboard_sweeper`` role. The hourly ephemeral-dashboard TTL
DELETE moved into ``worker`` (already ``app_rw``, which holds DELETE on
``app.dashboards`` via app-schema default privileges), so the render process is
now pure ``app_ro`` and the sweeper role is no longer used anywhere.

Idempotent: fresh stacks get R1/R2 straight from ops/db-init (which no longer
creates ``dashboard_sweeper`` and already grants CREATE on data), so this
migration is a harmless no-op there — the GRANT is re-applied (no-op) and the
DROP is skipped because the role does not exist. Existing stacks deployed before
the redesign get the grant added and the role removed.

The GRANT runs on the regular alembic connection (``app_owner`` owns the ``data``
schema, so it can grant on it). The role DROP needs a superuser connection
(``app_owner`` lacks the privilege to drop a role), mirroring 002.

Revision ID: 005_r1_r2_grants
Revises: 004_dashboards_versioning
Create Date: 2026-07-01
"""

from __future__ import annotations

import os
from typing import Sequence, Union

import psycopg2
from alembic import op

revision: str = "005_r1_r2_grants"
down_revision: Union[str, None] = "004_dashboards_versioning"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _superuser_dsn() -> str:
    explicit = os.environ.get("POSTGRES_DSN_SUPERUSER")
    if explicit:
        return explicit.replace("+asyncpg", "")
    pu = os.environ.get("POSTGRES_USER")
    pp = os.environ.get("POSTGRES_PASSWORD")
    pdb = os.environ.get("POSTGRES_DB", "seengine")
    if not (pu and pp):
        raise RuntimeError(
            "Need POSTGRES_DSN_SUPERUSER or POSTGRES_USER+POSTGRES_PASSWORD env "
            "vars to drop the dashboard_sweeper role. Only the superuser can DROP ROLE."
        )
    owner = os.environ.get("POSTGRES_DSN_APP_OWNER") or os.environ.get("POSTGRES_DSN", "")
    host = owner.rpartition("@")[2].partition("/")[0] or "postgres:5432"
    return f"postgresql://{pu}:{pp}@{host}/{pdb}"


def _retire_role(role: str) -> None:
    """Drop a LOGIN role idempotently using a superuser connection.

    DROP OWNED BY revokes the role's privileges (and drops any objects it owns)
    in the current database first, so the subsequent DROP ROLE cannot fail on a
    lingering dependency.
    """
    conn = psycopg2.connect(_superuser_dsn())
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
            if cur.fetchone() is not None:
                cur.execute(f"DROP OWNED BY {role}")
                cur.execute(f"DROP ROLE {role}")
    finally:
        conn.close()


def upgrade() -> None:
    # R1 — app_rw may create objects in the data schema (owner-granted).
    op.execute("GRANT CREATE ON SCHEMA data TO app_rw")

    # R2 — retire the sweeper role (sweep folded into worker/app_rw).
    _retire_role("dashboard_sweeper")


def downgrade() -> None:
    # Reverse R1. R2 is a retirement: the dashboard_sweeper role is intentionally
    # NOT recreated on downgrade (its password var was removed from .env and the
    # sweep no longer runs in a read-only process). Recreate it by hand if you
    # are genuinely rolling back to the pre-redesign dashboard-service.
    op.execute("REVOKE CREATE ON SCHEMA data FROM app_rw")
