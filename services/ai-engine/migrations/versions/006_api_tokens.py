"""Add app.api_tokens + a dedicated least-privilege app_mcp role (P5 → P6).

R5 (architecture-redesign/06-mcp-gateway.md § Auth): the system has NO end-user
IdP. The MCP gateway authenticates callers with **static hashed bearer tokens**
that resolve to an existing ``app.users.webex_email``; that email then flows
through the EXISTING ``se_engine.authz`` globs. A token is only a second way to
*name* an already-authorized principal — it never widens access. (OAuth 2.1 is a
clearly-deferred future workstream, not this migration.)

The plaintext token is shown once at issuance; only ``token_hash`` =
``sha256(pepper || raw_token)`` is stored. Tokens are ISSUED by the ``admin``
process (``app_admin``); the MCP gateway RESOLVES them under its OWN read-only
role, ``app_mcp``.

P6 — dedicated MCP role. P5's earlier form of this migration granted the SHARED
``app_ro`` role (also used by the PUBLIC-facing ``dashboard`` render process) the
control-plane reads the gateway needs (``app.api_tokens`` / ``app.users`` /
``app.user_roles`` / ``app.permissions``) plus INSERT on ``audit.events``. That
violated the design hard rule ("app_ro = SELECT on data.* + app.dashboards +
app.table_registry, nothing else") and widened the exposed dashboard role's blast
radius — it could read token hashes. This migration instead gives the gateway its
OWN least-privilege login role, ``app_mcp``, and RESTORES ``app_ro`` to a pure read
role.

``app_mcp`` grant set (mirrors ``app_ro``'s read surface + the MCP control plane):
  * SELECT on ``data.*``  (existing tables looped + future via default privileges)
  * SELECT on ``app.dashboards`` + ``app.table_registry``  (same as ``app_ro``)
  * SELECT on ``app.api_tokens`` + ``app.users`` + ``app.user_roles`` +
    ``app.permissions``  (bearer resolution + authz on cache miss)
  * append-only INSERT on ``audit.events``  (audit-every-call; NO history SELECT)
Nothing else — no writes to ``data``/``app``, no audit-history SELECT.

Idempotent (``CREATE TABLE IF NOT EXISTS`` / ``CREATE INDEX IF NOT EXISTS`` /
re-appliable ``GRANT`` / no-op ``REVOKE`` / guarded ``CREATE ROLE``): a safe no-op
on a fresh stack (where ``ops/db-init/03_roles.sh`` + ``04_app_tables.sql`` already
created ``app_mcp`` and the base objects) and a real create/grant on a stack that
predates it. The GRANTs run on the alembic connection (``app_owner``, owner of the
``app`` + ``audit`` schemas). The ``CREATE ROLE`` needs a superuser psycopg2
connection (``app_owner`` lacks CREATEROLE), mirroring ``002_app_admin_role`` — but
guarded to a no-op when the role already exists, so a fresh stack (where
03_roles.sh made it) needs NO password in the migrate env; only a pre-existing
stack, missing the role, requires ``APP_MCP_PASSWORD``.

Revision ID: 006_api_tokens
Revises: 005_r1_r2_grants
Create Date: 2026-07-01
"""

from __future__ import annotations

import os
from typing import Sequence, Union

import psycopg2
from alembic import op

revision: str = "006_api_tokens"
down_revision: Union[str, None] = "005_r1_r2_grants"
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
            "vars to create the app_mcp role. Only the superuser has CREATEROLE."
        )
    owner = os.environ.get("POSTGRES_DSN_APP_OWNER") or os.environ.get("POSTGRES_DSN", "")
    host = owner.rpartition("@")[2].partition("/")[0] or "postgres:5432"
    return f"postgresql://{pu}:{pp}@{host}/{pdb}"


def _ensure_role(role: str) -> None:
    """Create a LOGIN role idempotently using a superuser connection.

    Checks existence FIRST and only reads the password (``APP_MCP_PASSWORD``) when
    it actually has to CREATE the role. So a fresh stack — where
    ``ops/db-init/03_roles.sh`` already created ``app_mcp`` on first boot — is a
    clean no-op that needs no password in the migrate env; only a pre-existing
    stack (role missing) requires ``APP_MCP_PASSWORD`` so the new role's password
    matches its DSN.
    """
    conn = psycopg2.connect(_superuser_dsn())
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
            if cur.fetchone() is None:
                password = os.environ.get("APP_MCP_PASSWORD")
                if not password:
                    raise RuntimeError(
                        "APP_MCP_PASSWORD env var must be set to create the app_mcp "
                        "role on a stack that predates it. Put it in .env and the "
                        "migrate compose job (mirrors APP_ADMIN_PASSWORD for 002)."
                    )
                pw_escaped = password.replace("'", "''")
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
                cur.execute(f"DROP OWNED BY {role}")
                cur.execute(f"DROP ROLE {role}")
    finally:
        conn.close()


def upgrade() -> None:
    # ── (0) the dedicated read-only role (superuser; no-op if it already exists) ──
    _ensure_role("app_mcp")

    # ── (1) the table (schema verbatim from 06-mcp-gateway.md § app.api_tokens) ──
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS app.api_tokens (
            id           BIGSERIAL PRIMARY KEY,
            token_hash   TEXT NOT NULL UNIQUE,         -- sha256(pepper || raw); raw shown once
            webex_email  TEXT NOT NULL REFERENCES app.users(webex_email) ON DELETE CASCADE,
            scopes       TEXT[] NOT NULL DEFAULT '{}', -- coarse surface gate, e.g. {'mcp:read'}
            expires_at   TIMESTAMPTZ,                  -- NULL = no expiry; enforced at resolve time
            created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
            last_used_at TIMESTAMPTZ
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS api_tokens_email_idx ON app.api_tokens (webex_email)"
    )

    # ── (2) api_tokens grants ─────────────────────────────────────────────────
    # app_admin ISSUES/manages tokens (identity is app_admin's job). app_mcp only
    # READS to resolve a bearer (never writes app.api_tokens — last_used_at is left
    # for a future admin/worker updater, keeping the gateway read-only on it).
    op.execute("GRANT SELECT ON app.api_tokens TO app_mcp")
    op.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON app.api_tokens TO app_admin")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE app.api_tokens_id_seq TO app_admin")

    # ── (3) app_mcp read surface + audit breadcrumb (idempotent) ──────────────
    # This is ALSO the sole setup path for a stack that predates app_mcp: it grants
    # the FULL least-privilege set so the gateway can (1) read data.*, (2) resolve
    # the bearer -> webex_email -> actor_user_id (app.users) and evaluate authz on a
    # cache miss (app.user_roles / app.permissions), (3) render get_dashboard
    # (app.dashboards) and validate identifiers (app.table_registry), and (4) write
    # the audit breadcrumb for EVERY call (append-only INSERT on audit.events).
    # On a fresh stack, 03_roles.sh already granted USAGE + the data.* default
    # privilege, so these are harmless re-applies there.
    op.execute("GRANT USAGE ON SCHEMA app, audit, data TO app_mcp")

    # data.* SELECT — existing tables (loop) + future tables (default privilege),
    # mirroring how 002 set up app_admin and how 03_roles.sh sets up app_ro. There
    # are no data.* tables at fresh-stack migrate time (they are created at runtime
    # by the worker); the loop simply covers an existing stack's already-ingested
    # tables.
    op.execute(
        """
        DO $$
        DECLARE
            tbl record;
        BEGIN
            FOR tbl IN
                SELECT schemaname, tablename FROM pg_tables WHERE schemaname = 'data'
            LOOP
                EXECUTE format('GRANT SELECT ON %I.%I TO app_mcp',
                               tbl.schemaname, tbl.tablename);
            END LOOP;
        END $$;
        """
    )
    op.execute(
        "ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA data "
        "GRANT SELECT ON TABLES TO app_mcp"
    )

    # app.* SELECT — the same two read tables app_ro gets, plus the control-plane
    # identity tables the gateway resolves the bearer against.
    op.execute("GRANT SELECT ON app.dashboards, app.table_registry TO app_mcp")
    op.execute("GRANT SELECT ON app.users, app.user_roles, app.permissions TO app_mcp")

    # audit — append-only INSERT for the per-call breadcrumb. NO SELECT: the
    # gateway cannot read audit history (append-only from its perspective).
    op.execute("GRANT INSERT ON audit.events TO app_mcp")
    op.execute("GRANT USAGE, SELECT ON SEQUENCE audit.events_id_seq TO app_mcp")

    # ── (4) RESTORE app_ro purity (P6) ────────────────────────────────────────
    # P5 (this migration's earlier form) granted the SHARED app_ro role the control-
    # plane reads + audit INSERT above. app_ro is ALSO the PUBLIC-facing `dashboard`
    # role, so that let the dashboard role read token hashes. Those privileges now
    # live ONLY on app_mcp; revoke them from app_ro so it is once again pure
    # SELECT-on-data.*/app.dashboards/app.table_registry. Idempotent no-op on a
    # stack that never carried the interim P5 grants.
    op.execute("REVOKE SELECT ON app.api_tokens FROM app_ro")
    op.execute("REVOKE SELECT ON app.users, app.user_roles, app.permissions FROM app_ro")
    op.execute("REVOKE INSERT ON audit.events FROM app_ro")
    op.execute("REVOKE USAGE, SELECT ON SEQUENCE audit.events_id_seq FROM app_ro")
    op.execute("REVOKE USAGE ON SCHEMA audit FROM app_ro")


def downgrade() -> None:
    # Reverse (2)+(3): revoke app_mcp's grants (guarded so a missing role is fine),
    # drop the table, then drop the role. app_ro is intentionally NOT re-granted the
    # P5 privileges — "app_ro pure" is the correct pre-006 state.
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'app_mcp') THEN
                REVOKE USAGE, SELECT ON SEQUENCE audit.events_id_seq FROM app_mcp;
                REVOKE INSERT ON audit.events FROM app_mcp;
                REVOKE SELECT ON app.users, app.user_roles, app.permissions FROM app_mcp;
                REVOKE SELECT ON app.dashboards, app.table_registry FROM app_mcp;
                REVOKE SELECT ON app.api_tokens FROM app_mcp;
                ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA data
                    REVOKE SELECT ON TABLES FROM app_mcp;
                REVOKE SELECT ON ALL TABLES IN SCHEMA data FROM app_mcp;
                REVOKE USAGE ON SCHEMA app, audit, data FROM app_mcp;
            END IF;
        END $$;
        """
    )
    op.execute("REVOKE USAGE, SELECT ON SEQUENCE app.api_tokens_id_seq FROM app_admin")
    op.execute("REVOKE SELECT, INSERT, UPDATE, DELETE ON app.api_tokens FROM app_admin")
    op.execute("DROP TABLE IF EXISTS app.api_tokens")
    _drop_role("app_mcp")
