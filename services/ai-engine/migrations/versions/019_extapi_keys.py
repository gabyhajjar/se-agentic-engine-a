"""Cross-engine external REST API (P8-12): key metadata + the app_api role.

The public ``/v1`` surface (``se_engine.extapi``, container ``api-gateway``)
reuses the R5 static hashed bearer plane from migration 006 — same
``app.api_tokens`` table, same ``sha256(pepper || raw)`` hashing, same
"a token only NAMES an already-provisioned ``app.users`` principal, it never
widens access" rule. Two deltas:

1. **Key metadata columns.** ``name`` (a human label for the key) and
   ``engine`` (the owning FY26 portfolio tenant slug, validated against the
   canonical ten in ``se_engine.engines``). Both nullable — pre-existing MCP
   tokens simply carry NULLs.

2. **A write-capable gateway role, ``app_api``.** ``06-mcp-gateway.md``
   § Mutations prescribed the write profile as "a *distinct* deployment, not a
   flag flip": ``app_mcp`` stays a hard SELECT-only ceiling for the MCP
   surface, and the /v1 surface gets its OWN least-privilege login role =
   app_mcp's read/control plane PLUS the write surface the seven mutating
   actions need:

   * SELECT on ``data.*`` + full DML (INSERT/UPDATE/DELETE) — existing tables
     looped + future tables via default privileges from BOTH ``app_owner`` and
     ``app_rw`` (runtime ``data.*`` tables are created by app_rw, R1), tables
     AND sequences (``_id BIGSERIAL``).
   * SELECT on ``app.api_tokens`` / ``app.users`` / ``app.user_roles`` /
     ``app.roles`` / ``app.permissions`` (bearer resolution + authz) and on
     ``app.table_registry`` / ``app.settings`` (runtime kill switches) /
     ``app.taxonomy_values`` / ``app.sla_settings`` / ``app.dictionary_keys``
     (GET /v1/taxonomies + the dictionary write-validator) /
     ``app.ragaas_flags`` (search_knowledge access levels) /
     ``app.nudge_log``-free — not needed.
   * SELECT + INSERT + UPDATE on ``app.dashboards`` (create_dashboard,
     versioning) — no DELETE (the sweep is the worker's job).
   * append-only INSERT on ``audit.events`` (+ sequence). NO history SELECT.
   * NO UPDATE on ``app.api_tokens`` — ``last_used_at`` deliberately stays
     unwritten on this surface too (MCP parity; a per-request write is not
     worth the hot-path cost — revisit as an explicit feature).

Idempotent (ADD COLUMN IF NOT EXISTS / re-appliable GRANT / guarded CREATE
ROLE): a safe re-apply on every deploy. Fresh stacks create the role in
``ops/db-init/03_roles.sh``; only a pre-existing stack missing the role reads
``APP_API_PASSWORD`` (mirrors 006's ``APP_MCP_PASSWORD`` dance).

Revision ID: 019_extapi_keys
Revises: 018_dashboards_settings_grant
Create Date: 2026-07-21
"""

from __future__ import annotations

import os
from typing import Sequence, Union

import psycopg2
from alembic import op

revision: str = "019_extapi_keys"
down_revision: Union[str, None] = "018_dashboards_settings_grant"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_ROLE = "app_api"
_PASSWORD_ENV = "APP_API_PASSWORD"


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
            f"vars to create the {_ROLE} role. Only the superuser has CREATEROLE."
        )
    owner = os.environ.get("POSTGRES_DSN_APP_OWNER") or os.environ.get("POSTGRES_DSN", "")
    host = owner.rpartition("@")[2].partition("/")[0] or "postgres:5432"
    return f"postgresql://{pu}:{pp}@{host}/{pdb}"


def _ensure_role(role: str) -> None:
    """Create a LOGIN role idempotently using a superuser connection (006's
    pattern verbatim): existence-checked FIRST; the password env is read only
    when the role actually has to be created."""
    conn = psycopg2.connect(_superuser_dsn())
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
            if cur.fetchone() is None:
                password = os.environ.get(_PASSWORD_ENV)
                if not password:
                    raise RuntimeError(
                        f"{_PASSWORD_ENV} env var must be set to create the "
                        f"{role} role on a stack that predates it. Put it in "
                        ".env and the migrate compose job (mirrors "
                        "APP_MCP_PASSWORD for 006)."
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


def _grant_data_plane(role: str) -> None:
    """Grant the data.* read/write surface on the SUPERUSER connection.

    The alembic connection runs as app_owner, but runtime ``data.*`` tables are
    created by app_rw (R1) — app_owner is not their owner and cannot GRANT on
    them (006's identical loop never hit this: no data.* tables existed yet at
    its migrate time). Likewise ``ALTER DEFAULT PRIVILEGES FOR ROLE app_rw``
    requires app_rw or a superuser. So the whole data-plane grant set runs
    superuser-side, like role creation. Idempotent: plain re-appliable GRANTs.
    """
    conn = psycopg2.connect(_superuser_dsn())
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                DO $$
                DECLARE
                    tbl record;
                    seq record;
                BEGIN
                    FOR tbl IN
                        SELECT schemaname, tablename FROM pg_tables
                        WHERE schemaname = 'data'
                    LOOP
                        EXECUTE format(
                            'GRANT SELECT, INSERT, UPDATE, DELETE ON %I.%I TO {role}',
                            tbl.schemaname, tbl.tablename);
                    END LOOP;
                    FOR seq IN
                        SELECT sequence_schema, sequence_name
                        FROM information_schema.sequences
                        WHERE sequence_schema = 'data'
                    LOOP
                        EXECUTE format(
                            'GRANT USAGE, SELECT ON SEQUENCE %I.%I TO {role}',
                            seq.sequence_schema, seq.sequence_name);
                    END LOOP;
                END $$;
                """
            )
            for creator in ("app_owner", "app_rw"):
                cur.execute(
                    f"ALTER DEFAULT PRIVILEGES FOR ROLE {creator} IN SCHEMA data "
                    f"GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO {role}"
                )
                cur.execute(
                    f"ALTER DEFAULT PRIVILEGES FOR ROLE {creator} IN SCHEMA data "
                    f"GRANT USAGE, SELECT ON SEQUENCES TO {role}"
                )
    finally:
        conn.close()


def _revoke_data_plane(role: str) -> None:
    conn = psycopg2.connect(_superuser_dsn())
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
            if cur.fetchone() is None:
                return
            cur.execute(f"REVOKE ALL ON ALL TABLES IN SCHEMA data FROM {role}")
            cur.execute(f"REVOKE ALL ON ALL SEQUENCES IN SCHEMA data FROM {role}")
            for creator in ("app_owner", "app_rw"):
                cur.execute(
                    f"ALTER DEFAULT PRIVILEGES FOR ROLE {creator} IN SCHEMA data "
                    f"REVOKE ALL ON TABLES FROM {role}"
                )
                cur.execute(
                    f"ALTER DEFAULT PRIVILEGES FOR ROLE {creator} IN SCHEMA data "
                    f"REVOKE ALL ON SEQUENCES FROM {role}"
                )
    finally:
        conn.close()


def upgrade() -> None:
    # ── (0) the dedicated write-capable role (superuser; no-op if present) ──
    _ensure_role(_ROLE)

    # ── (1) key metadata columns on the SHARED token table ────────────────
    op.execute("ALTER TABLE app.api_tokens ADD COLUMN IF NOT EXISTS name TEXT")
    op.execute("ALTER TABLE app.api_tokens ADD COLUMN IF NOT EXISTS engine TEXT")

    # ── (2) schema usage ──────────────────────────────────────────────────
    op.execute(f"GRANT USAGE ON SCHEMA app, audit, data TO {_ROLE}")

    # ── (3) data.* — read AND write, existing + future (SUPERUSER side:
    # runtime data.* tables are owned by app_rw, not app_owner) ────────────
    _grant_data_plane(_ROLE)

    # ── (4) app.* control plane ───────────────────────────────────────────
    op.execute(
        f"GRANT SELECT ON app.api_tokens, app.users, app.user_roles, app.roles, "
        f"app.permissions, app.table_registry, app.settings, app.taxonomy_values, "
        f"app.sla_settings, app.dictionary_keys, app.ragaas_flags TO {_ROLE}"
    )
    # create_dashboard INSERTs (and versioning UPDATEs) app.dashboards.
    op.execute(f"GRANT SELECT, INSERT, UPDATE ON app.dashboards TO {_ROLE}")

    # ── (5) audit — append-only breadcrumbs + same-tx mutation rows ───────
    op.execute(f"GRANT INSERT ON audit.events TO {_ROLE}")
    op.execute(f"GRANT USAGE, SELECT ON SEQUENCE audit.events_id_seq TO {_ROLE}")


def downgrade() -> None:
    # Additive columns are kept (repo convention: idempotent, upgrade-only
    # migrations — data-carrying columns never dropped on downgrade). The role
    # and its grants are reversible. Data-plane revokes run superuser-side for
    # the same ownership reason the grants do.
    _revoke_data_plane(_ROLE)
    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{_ROLE}') THEN
                REVOKE USAGE, SELECT ON SEQUENCE audit.events_id_seq FROM {_ROLE};
                REVOKE INSERT ON audit.events FROM {_ROLE};
                REVOKE SELECT, INSERT, UPDATE ON app.dashboards FROM {_ROLE};
                REVOKE SELECT ON app.api_tokens, app.users, app.user_roles,
                    app.roles, app.permissions, app.table_registry, app.settings,
                    app.taxonomy_values, app.sla_settings, app.dictionary_keys,
                    app.ragaas_flags FROM {_ROLE};
                REVOKE USAGE ON SCHEMA app, audit, data FROM {_ROLE};
            END IF;
        END $$;
        """
    )
    _drop_role(_ROLE)
