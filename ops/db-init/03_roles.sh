#!/usr/bin/env bash
# Create application roles and grant the privilege pattern from
# architecture/02-data-model.md + the redesign role→grant matrix
# (architecture-redesign/03-topology-and-compose.md §3):
#   - app_owner  : owns schemas; used by the one-shot `migrate` ONLY.
#   - app_rw     : DML on app + data, INSERT-only on audit, and CREATE ON
#                  SCHEMA data (R1) so the worker creates data.* at runtime
#                  under app_rw instead of app_owner. Used by `worker` (and
#                  minimal receive-audit for `bot-adapter`).
#   - app_ro     : SELECT on data + app.dashboards + app.table_registry.
#                  PURE read (R2): used by the `dashboard` role.
#   - app_admin  : used by the `admin` role. SELECT across schemas + targeted
#                  DML on identity/registry/dashboards + INSERT on audit.
#                  NO DML on data.* row contents.
#   - app_api    : the /v1 api-gateway role (P8-12). app_mcp's read/control plane
#                  PLUS full DML on data.* (the write actions) — the "distinct
#                  app_rw write profile" 06-mcp-gateway.md § Mutations deferred to.
#                  Schema-level + default-privilege grants here; the specific app.*
#                  table grants land in migration 019 (idempotent, a hard dependency
#                  of the api-gateway container).
#   - app_mcp    : read-only MCP-gateway role (P6). MIRRORS app_ro's read surface
#                  (SELECT on data.* + app.dashboards + app.table_registry) PLUS the
#                  control-plane reads the gateway needs (SELECT on app.api_tokens /
#                  app.users / app.user_roles / app.permissions) and append-only
#                  INSERT on audit.events. Kept SEPARATE from app_ro so the public
#                  `dashboard` role stays pure (it can never read token hashes). The
#                  data.* SELECT + schema USAGE + audit-INSERT default privileges are
#                  set here; the SPECIFIC app.* table SELECTs are granted by migration
#                  006 — those tables do not exist yet (04_app_tables.sql runs after
#                  this script, and app.api_tokens is created by the migration). 006
#                  is idempotent and a hard dependency of the mcp-gateway container.
#                  Used by the `mcp-gateway` role.
#
# R2: the old standalone sweeper role is RETIRED — the hourly ephemeral-dashboard
#     TTL DELETE moved into `worker` (already app_rw, which has DELETE on
#     app.dashboards via default privileges below). No sweeper role/password.
#
# Runs once during postgres image first-boot via /docker-entrypoint-initdb.d.

set -euo pipefail

: "${APP_OWNER_PASSWORD:?APP_OWNER_PASSWORD must be set}"
: "${APP_RW_PASSWORD:?APP_RW_PASSWORD must be set}"
: "${APP_RO_PASSWORD:?APP_RO_PASSWORD must be set}"
: "${APP_ADMIN_PASSWORD:?APP_ADMIN_PASSWORD must be set}"
: "${APP_MCP_PASSWORD:?APP_MCP_PASSWORD must be set}"
: "${APP_API_PASSWORD:?APP_API_PASSWORD must be set}"

psql --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -v ON_ERROR_STOP=1 \
  -v app_owner_pw="$APP_OWNER_PASSWORD" \
  -v app_rw_pw="$APP_RW_PASSWORD" \
  -v app_ro_pw="$APP_RO_PASSWORD" \
  -v app_admin_pw="$APP_ADMIN_PASSWORD" \
  -v app_mcp_pw="$APP_MCP_PASSWORD" \
  -v app_api_pw="$APP_API_PASSWORD" \
  <<'EOSQL'

-- Roles
CREATE ROLE app_owner LOGIN PASSWORD :'app_owner_pw';
CREATE ROLE app_rw    LOGIN PASSWORD :'app_rw_pw';
CREATE ROLE app_ro    LOGIN PASSWORD :'app_ro_pw';
CREATE ROLE app_admin LOGIN PASSWORD :'app_admin_pw';
CREATE ROLE app_mcp   LOGIN PASSWORD :'app_mcp_pw';
CREATE ROLE app_api   LOGIN PASSWORD :'app_api_pw';

-- Schemas owned by app_owner so it can create/alter tables.
ALTER SCHEMA app   OWNER TO app_owner;
ALTER SCHEMA audit OWNER TO app_owner;
ALTER SCHEMA data  OWNER TO app_owner;

-- USAGE on schemas.
GRANT USAGE ON SCHEMA app, audit, data TO app_rw;
GRANT USAGE ON SCHEMA app, data        TO app_ro;
GRANT USAGE ON SCHEMA app, audit, data TO app_admin;
GRANT USAGE ON SCHEMA app, audit, data TO app_mcp;
GRANT USAGE ON SCHEMA app, audit, data TO app_api;

-- R1: app_rw may CREATE objects in the data schema. This lets the single
-- worker create data.<table> at runtime (se_engine.sync.schema_writer) under
-- app_rw, so app_owner is never needed by a long-running process.
GRANT CREATE ON SCHEMA data TO app_rw;

-- Because runtime data.* tables are created by app_rw (R1 above) and NOT by
-- app_owner, the read roles' default privileges must cover objects app_rw
-- creates. Without this, app_ro/app_admin/app_mcp get no SELECT on newly
-- ingested tables and dashboards/queries fail with "permission denied for
-- table ...". These mirror the app_owner data-schema SELECT grants below.
ALTER DEFAULT PRIVILEGES FOR ROLE app_rw IN SCHEMA data
    GRANT SELECT ON TABLES TO app_ro;
ALTER DEFAULT PRIVILEGES FOR ROLE app_rw IN SCHEMA data
    GRANT SELECT ON TABLES TO app_admin;
ALTER DEFAULT PRIVILEGES FOR ROLE app_rw IN SCHEMA data
    GRANT SELECT ON TABLES TO app_mcp;
-- app_api reads AND writes runtime data.* tables (P8-12) — tables + their
-- _id sequences, for objects created by app_rw at runtime.
ALTER DEFAULT PRIVILEGES FOR ROLE app_rw IN SCHEMA data
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO app_api;
ALTER DEFAULT PRIVILEGES FOR ROLE app_rw IN SCHEMA data
    GRANT USAGE, SELECT ON SEQUENCES TO app_api;

-- Default privileges for objects subsequently created by app_owner.
-- app_rw gets full DML on app + data; INSERT-only on audit.
ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA app
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO app_rw;
ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA data
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO app_rw;
ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA audit
    GRANT INSERT ON TABLES TO app_rw;

ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA app
    GRANT USAGE, SELECT ON SEQUENCES TO app_rw;
ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA data
    GRANT USAGE, SELECT ON SEQUENCES TO app_rw;
ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA audit
    GRANT USAGE, SELECT ON SEQUENCES TO app_rw;

-- app_ro gets SELECT on data tables by default; app.dashboards is granted
-- explicitly in 04_app_tables.sql after the table exists.
ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA data
    GRANT SELECT ON TABLES TO app_ro;

-- app_admin: broad SELECT across app + audit + data, targeted DML on the
-- identity/registry/dashboards subset, INSERT on audit. NO DML on data.*
-- row contents (the portal manages registry metadata, not ingested rows).
-- Table-level GRANTs for the specific DML targets live in 04_app_tables.sql
-- (after the tables exist). Default privileges below grant SELECT on
-- anything app_owner creates later.
ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA app
    GRANT SELECT ON TABLES TO app_admin;
ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA audit
    GRANT SELECT, INSERT ON TABLES TO app_admin;
ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA data
    GRANT SELECT ON TABLES TO app_admin;
ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA app
    GRANT USAGE, SELECT ON SEQUENCES TO app_admin;
ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA audit
    GRANT USAGE, SELECT ON SEQUENCES TO app_admin;

-- app_mcp (P6): the DEDICATED read-only MCP-gateway role. Kept SEPARATE from
-- app_ro so the public-facing `dashboard` role (app_ro) stays pure and can never
-- read token hashes. Here we set only the SCHEMA-level, first-boot-safe grants:
--   * SELECT on data.* via default privileges (mirrors app_ro exactly).
--   * append-only INSERT on audit.events via default privileges — no SELECT, so
--     the gateway writes the audit breadcrumb but never reads audit history.
-- The SPECIFIC app.* table SELECTs (app.dashboards, app.table_registry, app.users,
-- app.user_roles, app.permissions, app.api_tokens) are granted by migration 006:
-- those tables don't exist yet here (04_app_tables.sql runs after this script, and
-- app.api_tokens is created by the migration itself). 006 is idempotent and a hard
-- dependency of the mcp-gateway container, so the grants land before it starts.
ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA data
    GRANT SELECT ON TABLES TO app_mcp;
ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA audit
    GRANT INSERT ON TABLES TO app_mcp;
ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA audit
    GRANT USAGE, SELECT ON SEQUENCES TO app_mcp;

-- app_api (P8-12): the write-capable /v1 api-gateway role. Same separation
-- rationale as app_mcp (public-facing roles never share app_ro), but with the
-- data.* WRITE surface the seven mutating actions need. Specific app.* table
-- grants (api_tokens/users/authz/table_registry/settings/taxonomies/dashboards)
-- land in migration 019 — those tables don't exist yet at this point.
ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA data
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO app_api;
ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA data
    GRANT USAGE, SELECT ON SEQUENCES TO app_api;
ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA audit
    GRANT INSERT ON TABLES TO app_api;
ALTER DEFAULT PRIVILEGES FOR ROLE app_owner IN SCHEMA audit
    GRANT USAGE, SELECT ON SEQUENCES TO app_api;

EOSQL
