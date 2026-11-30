"""Add app_admin role + grants for admin-portal.

Two-step migration:

1. CREATE ROLE runs on a separate psycopg2 connection opened with the postgres
   superuser DSN (`POSTGRES_DSN_SUPERUSER`, or constructed from
   POSTGRES_USER/POSTGRES_PASSWORD). Only the superuser has CREATEROLE.
2. All GRANTs run on the regular alembic connection (app_owner). app_owner
   owns the schemas so it can grant on its objects.

For fresh stacks, ops/db-init/03_roles.sh + 04_app_tables.sql + 05_audit_tables.sql
already do the same thing on first postgres boot. This migration is for stacks
that were deployed before the admin-portal addition.

Revision ID: 002_app_admin_role
Revises: 001_baseline
Create Date: 2026-05-21
"""

from __future__ import annotations

import os
from typing import Sequence, Union

import psycopg2
from alembic import op

revision: str = "002_app_admin_role"
down_revision: Union[str, None] = "001_baseline"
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
            "vars to create the app_admin role. Only the superuser has CREATEROLE."
        )
    owner = os.environ.get("POSTGRES_DSN_APP_OWNER") or os.environ.get("POSTGRES_DSN", "")
    host = owner.rpartition("@")[2].partition("/")[0] or "postgres:5432"
    return f"postgresql://{pu}:{pp}@{host}/{pdb}"


def _ensure_role(role: str, password: str) -> None:
    """Create LOGIN role idempotently using a superuser connection."""
    pw_escaped = password.replace("'", "''")
    conn = psycopg2.connect(_superuser_dsn())
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
            if cur.fetchone() is None:
                cur.execute(f"CREATE ROLE {role} LOGIN PASSWORD '{pw_escaped}'")
    finally:
        conn.close()


def _drop_role(role: str) -> None:
    conn = psycopg2.connect(_superuser_dsn())
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
            if cur.fetchone() is not None:
                cur.execute(f"DROP ROLE {role}")
    finally:
        conn.close()


def upgrade() -> None:
    password = os.environ.get("APP_ADMIN_PASSWORD")
    if not password:
        raise RuntimeError(
            "APP_ADMIN_PASSWORD env var must be set when applying "
            "002_app_admin_role. Put it in .env and the migrate compose job."
        )

    # Step 1: create the role using the superuser connection.
    _ensure_role("app_admin", password)

    # Step 2: grants on the regular alembic connection (app_owner).
    op.execute("GRANT USAGE ON SCHEMA app, audit, data TO app_admin")

    op.execute(
        "ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA app   "
        "GRANT SELECT ON TABLES TO app_admin"
    )
    op.execute(
        "ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA audit "
        "GRANT SELECT, INSERT ON TABLES TO app_admin"
    )
    op.execute(
        "ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA data  "
        "GRANT SELECT ON TABLES TO app_admin"
    )
    op.execute(
        "ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA app   "
        "GRANT USAGE, SELECT ON SEQUENCES TO app_admin"
    )
    op.execute(
        "ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA audit "
        "GRANT USAGE, SELECT ON SEQUENCES TO app_admin"
    )

    op.execute("GRANT SELECT ON ALL TABLES IN SCHEMA app TO app_admin")

    op.execute(
        """
        GRANT SELECT, INSERT, UPDATE, DELETE ON
            app.users,
            app.user_roles,
            app.roles,
            app.permissions,
            app.table_registry,
            app.dashboards
            TO app_admin
        """
    )
    op.execute(
        """
        GRANT USAGE, SELECT ON
            app.users_id_seq,
            app.permissions_id_seq,
            app.table_registry_id_seq
            TO app_admin
        """
    )

    op.execute("GRANT SELECT, INSERT ON audit.events TO app_admin")
    op.execute("GRANT USAGE, SELECT ON audit.events_id_seq TO app_admin")

    # Existing data.* tables: SELECT only. Default privileges above cover
    # tables created after this migration runs.
    op.execute(
        """
        DO $$
        DECLARE
            tbl record;
        BEGIN
            FOR tbl IN
                SELECT schemaname, tablename FROM pg_tables WHERE schemaname = 'data'
            LOOP
                EXECUTE format('GRANT SELECT ON %I.%I TO app_admin',
                               tbl.schemaname, tbl.tablename);
            END LOOP;
        END $$;
        """
    )


def downgrade() -> None:
    # Revoke grants first (app_owner can do this), then drop the role
    # (superuser only).
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_admin') THEN
                REVOKE ALL ON ALL TABLES IN SCHEMA app, audit, data FROM app_admin;
                REVOKE ALL ON ALL SEQUENCES IN SCHEMA app, audit FROM app_admin;
                REVOKE USAGE ON SCHEMA app, audit, data FROM app_admin;
                ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA app
                    REVOKE SELECT ON TABLES FROM app_admin;
                ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA audit
                    REVOKE SELECT, INSERT ON TABLES FROM app_admin;
                ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA data
                    REVOKE SELECT ON TABLES FROM app_admin;
                ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA app
                    REVOKE USAGE, SELECT ON SEQUENCES FROM app_admin;
                ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA audit
                    REVOKE USAGE, SELECT ON SEQUENCES FROM app_admin;
            END IF;
        END $$;
        """
    )
    _drop_role("app_admin")
