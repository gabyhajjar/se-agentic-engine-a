-- Daily Brief demo — LIVE-APPLY seed (2026-07-20).
--
-- Brings an already-running stack up to the Daily Brief demo baseline without
-- a redeploy. Idempotent: safe to re-run. Apply with the app_owner or
-- superuser connection:
--   docker compose exec -T postgres psql -U seengine -d seengine < pilots/seeds/daily-brief-demo.sql
--
-- Fresh deploys do NOT need this file: pilots/seeds/pilot-roles.sql carries
-- the same user/role/permission rows, and dictionary/dictionary.yaml carries
-- the same 'positive' feedback_category value and the widened case_id
-- pattern. This script exists because the YAML seeder is ON CONFLICT DO
-- NOTHING (existing DB rows win), so a live stack never picks up YAML edits
-- on its own — the taxonomy INSERT and the dictionary_keys UPDATE below push
-- exactly those two facts into the running DB.

BEGIN;

-- ── demo driver: real user, plain 'se' role ─────────────────────────────────
INSERT INTO app.users (webex_email, display_name, active) VALUES
  ('ghajjar@cisco.com', 'Gaby Hajjar', true)
ON CONFLICT (webex_email) DO NOTHING;

INSERT INTO app.user_roles (user_id, role_name)
SELECT u.id, 'se'
FROM app.users u
WHERE u.webex_email = 'ghajjar@cisco.com'
ON CONFLICT DO NOTHING;

-- ── se writes for every table the demo turns touch ──────────────────────────
-- tac_cases and activities are normally already present from pilot-roles.sql;
-- asset_usage and event_captures are the demo additions. All four included so
-- this script is self-contained regardless of seed history.
INSERT INTO app.permissions (role_name, action, resource_pattern) VALUES
  ('se', 'write', 'table:asset_usage:write'),
  ('se', 'write', 'table:tac_cases:write'),
  ('se', 'write', 'table:event_captures:write'),
  ('se', 'write', 'table:activities:write')
ON CONFLICT DO NOTHING;

-- ── vocabulary: 'positive' feedback_category (praise capture in the demo) ───
-- sort = next slot after the existing values (0-4 on a stock stack → 5,
-- matching the YAML seed position).
INSERT INTO app.taxonomy_values (taxonomy, value, active, sort)
SELECT 'feedback_category', 'positive', true,
       COALESCE((SELECT max(sort) + 1
                 FROM app.taxonomy_values
                 WHERE taxonomy = 'feedback_category'), 0)
ON CONFLICT (taxonomy, value) DO NOTHING;

-- ── canonical key: widen case_id to 7-9 digits ──────────────────────────────
-- The demo cast uses short-form TAC SR numbers; the live row still holds the
-- original '^\d{9}$'. Pattern guard keeps re-runs as no-ops. The validator's
-- TTL cache picks this up at the next ingest — no restart needed.
UPDATE app.dictionary_keys
SET pattern     = '^\d{7,9}$',
    description = 'Cisco TAC service-request number. 7-9 digits (short-form SR numbers allowed since 2026-07-20 for the Daily Brief pilot cast).',
    updated_by  = 'daily-brief-demo-seed',
    updated_at  = now()
WHERE name = 'case_id'
  AND pattern IS DISTINCT FROM '^\d{7,9}$';

-- ── registry structure: the 7 Daily Brief columns ───────────────────────────
-- app.table_registry.columns is the runtime source of truth for ingest,
-- writeback, and secure_query. The pristine registry seed is ON CONFLICT DO
-- NOTHING, so existing rows never pick up new dictionary columns; each block
-- below appends the column entry ONLY when absent (the @> guard), preserving
-- everything else. Rule keys (taxonomy/multi_value/key/ref) are re-enriched
-- from the dictionary YAML at the next worker startup; the base entry here is
-- what ingest/secure_query need. NOTE: this updates the REGISTRY only — the
-- data.* ALTER TABLE and the sheet header come from the portal structure
-- editor or, for the demo, from the regenerated workbook upload; the worker's
-- schema writer path (POST /internal/schema/add-column) covers the ALTER.

UPDATE app.table_registry
SET columns = columns
    || '[{"name": "risk_flag", "sql_type": "BOOLEAN", "nullable": true, "source_header": "At Risk"}]'::jsonb
WHERE internal_name = 'funnel'
  AND NOT columns @> '[{"name": "risk_flag"}]'::jsonb;

UPDATE app.table_registry
SET columns = columns
    || '[{"name": "risk_reason", "sql_type": "TEXT", "nullable": true, "source_header": "Risk Reason"}]'::jsonb
WHERE internal_name = 'funnel'
  AND NOT columns @> '[{"name": "risk_reason"}]'::jsonb;

UPDATE app.table_registry
SET columns = columns
    || '[{"name": "source_capture_id", "sql_type": "BIGINT", "nullable": true, "source_header": "Source Capture ID"}]'::jsonb
WHERE internal_name = 'activities'
  AND NOT columns @> '[{"name": "source_capture_id"}]'::jsonb;

UPDATE app.table_registry
SET columns = columns
    || '[{"name": "cc_emails", "sql_type": "TEXT", "nullable": true, "source_header": "CC List"}]'::jsonb
WHERE internal_name = 'tac_cases'
  AND NOT columns @> '[{"name": "cc_emails"}]'::jsonb;

UPDATE app.table_registry
SET columns = columns
    || '[{"name": "severity_since", "sql_type": "TIMESTAMPTZ", "nullable": true, "source_header": "Severity Since"}]'::jsonb
WHERE internal_name = 'tac_cases'
  AND NOT columns @> '[{"name": "severity_since"}]'::jsonb;

UPDATE app.table_registry
SET columns = columns
    || '[{"name": "status_since", "sql_type": "TIMESTAMPTZ", "nullable": true, "source_header": "Status Since"}]'::jsonb
WHERE internal_name = 'tac_cases'
  AND NOT columns @> '[{"name": "status_since"}]'::jsonb;

UPDATE app.table_registry
SET columns = columns
    || '[{"name": "url", "sql_type": "TEXT", "nullable": true, "source_header": "Link"}]'::jsonb
WHERE internal_name = 'publications'
  AND NOT columns @> '[{"name": "url"}]'::jsonb;

COMMIT;
