-- app schema tables, verbatim from architecture/02-data-model.md.
-- Run as app_owner so the tables are owned by app_owner and the default
-- privileges set in 03_roles.sh apply.

SET ROLE app_owner;

CREATE TABLE app.users (
    id              BIGSERIAL PRIMARY KEY,
    webex_email     TEXT UNIQUE NOT NULL,
    webex_person_id TEXT UNIQUE,
    display_name    TEXT,
    active          BOOLEAN NOT NULL DEFAULT true,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE app.roles (
    name        TEXT PRIMARY KEY,
    description TEXT
);

CREATE TABLE app.user_roles (
    user_id   BIGINT NOT NULL REFERENCES app.users(id) ON DELETE CASCADE,
    role_name TEXT   NOT NULL REFERENCES app.roles(name) ON DELETE CASCADE,
    PRIMARY KEY (user_id, role_name)
);

CREATE TABLE app.permissions (
    id               BIGSERIAL PRIMARY KEY,
    role_name        TEXT NOT NULL REFERENCES app.roles(name) ON DELETE CASCADE,
    action           TEXT NOT NULL,
    resource_pattern TEXT NOT NULL,
    UNIQUE (role_name, action, resource_pattern)
);

-- Multi-sheet workbooks (P8-2 / migration 008): one registry row per SHEET.
-- Rows sharing sharepoint_file_id belong to the same workbook; uniqueness is
-- (sharepoint_file_id, sheet_name). `engine` tags the owning portfolio tenant.
CREATE TABLE app.table_registry (
    id                  BIGSERIAL PRIMARY KEY,
    internal_name       TEXT UNIQUE NOT NULL,
    sharepoint_file_id  TEXT NOT NULL,
    sharepoint_path     TEXT NOT NULL,
    sheet_name          TEXT NOT NULL DEFAULT 'Sheet1',
    pk_column           TEXT NOT NULL,
    pk_strategy         TEXT NOT NULL DEFAULT 'natural',  -- 'natural' | 'surrogate_seq'
    columns             JSONB NOT NULL,
    last_seen_etag      TEXT,
    last_synced_at      TIMESTAMPTZ,
    status              TEXT NOT NULL DEFAULT 'pending',
    engine              TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now(),
    confirmed_at        TIMESTAMPTZ
);

CREATE UNIQUE INDEX table_registry_file_sheet_uidx
    ON app.table_registry (sharepoint_file_id, sheet_name);

CREATE TABLE app.sessions (
    webex_thread_id    TEXT PRIMARY KEY,
    actor_user_id      BIGINT NOT NULL REFERENCES app.users(id),
    circuit_session_id TEXT,
    active_prompt      TEXT,
    started_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen          TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Runtime settings overrides (P8-10 / migration 009). Rows exist only for keys
-- an admin has overridden; absence = env/code baseline. The definition registry
-- (types, defaults, validation) lives in se_engine/runtime_settings.py.
CREATE TABLE app.settings (
    key         TEXT PRIMARY KEY,
    value       JSONB NOT NULL,
    updated_by  TEXT,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Runtime dictionary vocabulary (P8-1 / migration 010). Seeded from
-- dictionary/dictionary.yaml on worker startup (existing rows win); owned by
-- the admin portal afterwards. Values are deactivated, never deleted.
CREATE TABLE app.taxonomy_values (
    taxonomy    TEXT NOT NULL,
    value       TEXT NOT NULL,
    active      BOOLEAN NOT NULL DEFAULT true,
    sort        INTEGER NOT NULL DEFAULT 0,
    updated_by  TEXT,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (taxonomy, value)
);

CREATE TABLE app.sla_settings (
    name        TEXT PRIMARY KEY,
    params      JSONB NOT NULL,
    description TEXT,
    updated_by  TEXT,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Rules-engine nudge dedupe (P8-4 / migration 011): last nudge per finding.
CREATE TABLE app.nudge_log (
    rule        TEXT NOT NULL,
    entity_key  TEXT NOT NULL,
    sent_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (rule, entity_key)
);

-- Canonical-key registry (W1 / migration 012). Seeded from
-- dictionary/dictionary.yaml § keys on worker startup (existing rows win);
-- owned by the admin portal afterwards. The runtime dictionary validator
-- reads the patterns through a TTL cache — no restart on edit.
CREATE TABLE app.dictionary_keys (
    name        TEXT PRIMARY KEY,
    pattern     TEXT NOT NULL,
    sql_type    TEXT NOT NULL DEFAULT 'TEXT',
    minted_by   TEXT,
    description TEXT,
    updated_by  TEXT,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Declarative nudge/escalation rules (W2 / migration 013; families extended
-- by migration 015). Seeded from dictionary/rules.yaml on worker startup
-- (existing rows win); owned by the admin portal afterwards. Field semantics
-- documented in that file. date_column is nullable since 015: anti_join
-- mode (a) keeps the clock on the anti table.
CREATE TABLE app.rules (
    name             TEXT PRIMARY KEY,
    enabled          BOOLEAN NOT NULL DEFAULT true,
    description      TEXT,
    family           TEXT NOT NULL DEFAULT 'date_threshold',
    source_table     TEXT NOT NULL,
    id_column        TEXT NOT NULL,
    display_column   TEXT,
    account_column   TEXT,
    owner_column     TEXT,
    date_column      TEXT,
    extra_column     TEXT,
    severity_column  TEXT,
    filters          JSONB NOT NULL DEFAULT '[]',
    threshold_days   INTEGER,
    sla_ref          TEXT,
    inclusive        BOOLEAN NOT NULL DEFAULT false,
    marker           TEXT NOT NULL DEFAULT '⚪',
    escalate         BOOLEAN NOT NULL DEFAULT false,
    escalate_values  JSONB,
    entity_prefix    TEXT,
    line_template    TEXT NOT NULL,
    sort             INTEGER NOT NULL DEFAULT 0,
    -- anti_join family (migration 015): source rows LACKING a match.
    anti_table               TEXT,
    anti_join_source_column  TEXT,
    anti_join_target_column  TEXT,
    anti_filters             JSONB,
    anti_date_column         TEXT,
    -- join family (migration 015): source rows HAVING a match.
    join_table               TEXT,
    join_source_column       TEXT,
    join_target_column       TEXT,
    join_filters             JSONB,
    join_display_column      TEXT,
    updated_by       TEXT,
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Import-map specs (W2 / migration 013). Seeded from
-- dictionary/import-maps/*.yaml on worker startup (existing rows win); owned
-- by the admin portal afterwards. spec = the whole YAML document as JSONB.
CREATE TABLE app.import_maps (
    name        TEXT PRIMARY KEY,
    enabled     BOOLEAN NOT NULL DEFAULT true,
    spec        JSONB NOT NULL,
    updated_by  TEXT,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- MBR snapshot baselines (playbook #14 / migration 016): one row per posted
-- MBR digest — findings (entity keys + lines) and tiles at post time. The
-- next digest diffs against the LATEST row for the decision-closure scorecard.
CREATE TABLE app.mbr_snapshots (
    id          BIGSERIAL PRIMARY KEY,
    taken_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    baseline    JSONB NOT NULL
);

CREATE TABLE app.dashboards (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    owner_user_id   BIGINT NOT NULL REFERENCES app.users(id),
    title           TEXT NOT NULL,
    spec            JSONB NOT NULL,
    visibility      TEXT NOT NULL DEFAULT 'private',
    persistent      BOOLEAN NOT NULL DEFAULT false,
    expires_at      TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX dashboards_owner_idx     ON app.dashboards (owner_user_id);
CREATE INDEX dashboards_expiry_idx    ON app.dashboards (expires_at) WHERE persistent = false;
CREATE INDEX permissions_role_idx     ON app.permissions (role_name);

-- app_ro: read-only on app.dashboards specifically (per 02-data-model.md).
GRANT SELECT ON app.dashboards TO app_ro;
-- app_ro also reads app.table_registry so the `dashboard` role's secure_query
-- can validate identifiers at render time.
GRANT SELECT ON app.table_registry TO app_ro;
-- app_ro reads app.settings so the render process picks up the portal-editable
-- dashboards.renderer / dashboards.drill_row_limit overrides (migration 018).
GRANT SELECT ON app.settings TO app_ro;

-- R2: the dashboard TTL sweep runs in `worker` (app_rw), which already holds
-- SELECT+DELETE on app.dashboards via the app-schema default privileges set in
-- 03_roles.sh. The old standalone sweeper role is retired — no grant here.

-- app_admin (the `admin` role): broad SELECT on every app table (already covered by
-- default privileges above, but make it explicit for the existing ones), plus
-- targeted DML on the identity / registry / dashboards subset. No data.* DML.
GRANT SELECT ON ALL TABLES IN SCHEMA app TO app_admin;
GRANT SELECT, INSERT, UPDATE, DELETE ON
    app.users,
    app.user_roles,
    app.roles,
    app.permissions,
    app.table_registry,
    app.dashboards,
    app.settings,
    app.taxonomy_values,
    app.sla_settings,
    app.dictionary_keys,
    app.rules,
    app.import_maps
    TO app_admin;
-- Worker (app_rw) reads runtime-setting overrides; the admin portal writes them.
GRANT SELECT ON app.settings TO app_rw;
-- Worker reads taxonomies/SLAs for validation + rules, and seeds them at startup.
GRANT SELECT, INSERT ON app.taxonomy_values TO app_rw;
GRANT SELECT, INSERT ON app.sla_settings TO app_rw;
-- Worker seeds + reads dictionary structure, rule rows, and import-map specs.
GRANT SELECT, INSERT ON app.dictionary_keys TO app_rw;
GRANT SELECT, INSERT ON app.rules TO app_rw;
GRANT SELECT, INSERT ON app.import_maps TO app_rw;
-- Rules engine (worker) owns the nudge dedupe log; portal may inspect it.
GRANT SELECT, INSERT, UPDATE, DELETE ON app.nudge_log TO app_rw;
GRANT SELECT ON app.nudge_log TO app_admin;
-- MBR digest (worker) reads the latest baseline + appends the new one.
GRANT SELECT, INSERT ON app.mbr_snapshots TO app_rw;
GRANT SELECT ON app.mbr_snapshots TO app_admin;
-- Sequences for the BIGSERIAL PKs we INSERT into.
GRANT USAGE, SELECT ON
    app.users_id_seq,
    app.permissions_id_seq,
    app.table_registry_id_seq
    TO app_admin;

RESET ROLE;
