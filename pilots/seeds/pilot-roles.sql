-- Pilot roles, permissions, and demo users (Engines 1 + 3, extended to all
-- engine tenants: 2026-07-03 onboarding catch-up + v0.3 tables of 2026-07-06).
-- Idempotent: safe to re-run. Apply with the app_owner or superuser connection:
--   docker compose exec -T postgres psql -U seengine -d seengine < pilots/seeds/pilot-roles.sql
--
-- The demo users are FICTIONAL and match the emails inside the pilot workbooks,
-- so chat queries and authz resolve during the demo. Add the real team via the
-- admin portal (Users screen) and grant them these same roles.
--
-- Write policy notes:
--   * `funnel` is import-only: NO role gets table:funnel:write (the SFDC import
--     runs as the system ingest path, not through action authz).
--   * `internal_funnel` is the writable counterpart.

BEGIN;

INSERT INTO app.roles (name, description) VALUES
  ('se',         'Systems Engineer — works pipeline, activities, TAC, CX'),
  ('am',         'Account Manager — same as SE minus BE planning writes'),
  ('be_lead',    'BE architecture lead — owns BE planning rows'),
  ('cx_lead',    'CX lead — owns CX engagements, updates TAC'),
  ('se_manager', 'SE manager — read/write everything, public dashboards')
ON CONFLICT (name) DO NOTHING;

-- ── read: everyone reads all registered tables ──────────────────────────────
INSERT INTO app.permissions (role_name, action, resource_pattern)
SELECT r, 'read', 'table:*:read'
FROM unnest(ARRAY['se','am','be_lead','cx_lead','se_manager']) AS r
ON CONFLICT DO NOTHING;

-- ── writes per role ──────────────────────────────────────────────────────────
INSERT INTO app.permissions (role_name, action, resource_pattern) VALUES
  -- se: all writable pilot tables
  ('se', 'write', 'table:internal_funnel:write'),
  ('se', 'write', 'table:funnel_creation:write'),
  ('se', 'write', 'table:activities:write'),
  ('se', 'write', 'table:be_planning:write'),
  ('se', 'write', 'table:tac_cases:write'),
  ('se', 'write', 'table:cx_engagements:write'),
  ('se', 'write', 'table:prevention_patterns:write'),
  -- am: same minus be_planning
  ('am', 'write', 'table:internal_funnel:write'),
  ('am', 'write', 'table:funnel_creation:write'),
  ('am', 'write', 'table:activities:write'),
  ('am', 'write', 'table:tac_cases:write'),
  ('am', 'write', 'table:cx_engagements:write'),
  ('am', 'write', 'table:prevention_patterns:write'),
  -- be_lead
  ('be_lead', 'write', 'table:be_planning:write'),
  -- cx_lead
  ('cx_lead', 'write', 'table:cx_engagements:write'),
  ('cx_lead', 'write', 'table:tac_cases:write'),
  -- se_manager: every writable pilot table (NOT funnel) + deletes
  ('se_manager', 'write', 'table:internal_funnel:write'),
  ('se_manager', 'write', 'table:funnel_creation:write'),
  ('se_manager', 'write', 'table:activities:write'),
  ('se_manager', 'write', 'table:be_planning:write'),
  ('se_manager', 'write', 'table:tac_cases:write'),
  ('se_manager', 'write', 'table:cx_engagements:write'),
  ('se_manager', 'write', 'table:prevention_patterns:write'),
  ('se_manager', 'delete', 'table:internal_funnel:delete'),
  ('se_manager', 'delete', 'table:funnel_creation:delete'),
  ('se_manager', 'delete', 'table:activities:delete'),
  ('se_manager', 'delete', 'table:be_planning:delete'),
  ('se_manager', 'delete', 'table:tac_cases:delete'),
  ('se_manager', 'delete', 'table:cx_engagements:delete'),
  ('se_manager', 'delete', 'table:prevention_patterns:delete')
ON CONFLICT DO NOTHING;

-- ── engines 2/4/5/6/7/10 tables (onboarded 2026-07-03) ──────────────────────
-- Reads were always covered by the table:*:read wildcard above; the write
-- rows were missing. These sheets are engine-lead-curated registries and
-- telemetry, so writes/deletes stay with se_manager for now.
INSERT INTO app.permissions (role_name, action, resource_pattern)
SELECT 'se_manager', a, 'table:' || t || ':' || a
FROM unnest(ARRAY['partners','partner_motions','partner_feedback',
                  'assets','asset_usage','enablement_sessions',
                  'events','event_captures',
                  'insights','publications',
                  'vertical_packs','use_case_cards',
                  'members','influence_events']) AS t,
     unnest(ARRAY['write','delete']) AS a
ON CONFLICT DO NOTHING;

-- ── Daily Brief demo (2026-07-20) ───────────────────────────────────────────
-- The demo is driven by a plain SE, whose turns log asset usage (Engine 4)
-- and close event follow-ups (Engine 5). Those two tables were se_manager-
-- curated above; the se role gains write on them. tac_cases and activities
-- are already se-writable in the block above.
INSERT INTO app.permissions (role_name, action, resource_pattern) VALUES
  ('se', 'write', 'table:asset_usage:write'),
  ('se', 'write', 'table:event_captures:write')
ON CONFLICT DO NOTHING;

-- ── v0.3 tables (2026-07-06, architecture-portfolio/03-engine-expansion.md) ─
-- Reads: covered by the table:*:read wildcard above.
-- se/am write the operational sheets. The two engine-minted registries
-- (assistants, communities) are se_manager-curated, like partners/members.
INSERT INTO app.permissions (role_name, action, resource_pattern)
SELECT r, 'write', 'table:' || t || ':write'
FROM unnest(ARRAY['se','am']) AS r,
     unnest(ARRAY['be_reviews','partner_gaps','handoffs','learning_paths',
                  'win_stories','event_invites','campaigns','pack_usage',
                  'automation_use_cases','assistant_feedback',
                  'community_sessions']) AS t
ON CONFLICT DO NOTHING;

INSERT INTO app.permissions (role_name, action, resource_pattern) VALUES
  -- be_lead owns the BE review record; cx_lead owns the handoff gate
  ('be_lead', 'write', 'table:be_reviews:write'),
  ('cx_lead', 'write', 'table:handoffs:write')
ON CONFLICT DO NOTHING;

-- se_manager: write + delete on every v0.3 table
INSERT INTO app.permissions (role_name, action, resource_pattern)
SELECT 'se_manager', a, 'table:' || t || ':' || a
FROM unnest(ARRAY['be_reviews','partner_gaps','handoffs','learning_paths',
                  'win_stories','event_invites','campaigns','pack_usage',
                  'automation_use_cases','assistants','assistant_feedback',
                  'communities','community_sessions']) AS t,
     unnest(ARRAY['write','delete']) AS a
ON CONFLICT DO NOTHING;

-- ── dashboards ───────────────────────────────────────────────────────────────
INSERT INTO app.permissions (role_name, action, resource_pattern)
SELECT r, a, p FROM (VALUES
  ('se',         'create', 'dashboard:private:create'),
  ('am',         'create', 'dashboard:private:create'),
  ('be_lead',    'create', 'dashboard:private:create'),
  ('cx_lead',    'create', 'dashboard:private:create'),
  ('se_manager', 'create', 'dashboard:private:create'),
  ('se_manager', 'create', 'dashboard:public:create'),
  ('se',         'read',   'dashboard:*:read'),
  ('am',         'read',   'dashboard:*:read'),
  ('be_lead',    'read',   'dashboard:*:read'),
  ('cx_lead',    'read',   'dashboard:*:read'),
  ('se_manager', 'read',   'dashboard:*:read')
) AS t(r, a, p)
ON CONFLICT DO NOTHING;

-- ── fictional demo users (match the workbook data) ──────────────────────────
INSERT INTO app.users (webex_email, display_name, active) VALUES
  ('rashid.alfarsi@cisco.com',  'Rashid Al Farsi (demo)',  true),
  ('lena.haddad@cisco.com',     'Lena Haddad (demo)',      true),
  ('vikram.nair@cisco.com',     'Vikram Nair (demo)',      true),
  ('sara.mansour@cisco.com',    'Sara Mansour (demo)',     true),
  ('tariq.aziz@cisco.com',      'Tariq Aziz (demo)',       true),
  ('nadia.rahman@cisco.com',    'Nadia Rahman (demo)',     true),
  ('james.oconnor@cisco.com',   'James O''Connor (demo)',  true),
  ('youssef.karam@cisco.com',   'Youssef Karam (demo)',    true),
  ('priya.menon@cisco.com',     'Priya Menon (demo)',      true),
  ('khalifa.said@cisco.com',    'Khalifa Said (demo)',     true),
  ('dana.ismail@cisco.com',     'Dana Ismail (demo)',      true),
  ('hassan.qasim@cisco.com',    'Hassan Qasim (demo)',     true)
ON CONFLICT (webex_email) DO NOTHING;

INSERT INTO app.user_roles (user_id, role_name)
SELECT u.id, m.role_name
FROM (VALUES
  ('rashid.alfarsi@cisco.com', 'se'),
  ('lena.haddad@cisco.com',    'se'),
  ('vikram.nair@cisco.com',    'se'),
  ('sara.mansour@cisco.com',   'se'),
  ('tariq.aziz@cisco.com',     'am'),
  ('nadia.rahman@cisco.com',   'am'),
  ('james.oconnor@cisco.com',  'am'),
  ('youssef.karam@cisco.com',  'be_lead'),
  ('priya.menon@cisco.com',    'be_lead'),
  ('khalifa.said@cisco.com',   'be_lead'),
  ('dana.ismail@cisco.com',    'cx_lead'),
  ('hassan.qasim@cisco.com',   'se_manager')
) AS m(email, role_name)
JOIN app.users u ON u.webex_email = m.email
ON CONFLICT DO NOTHING;

-- ── Daily Brief demo driver (2026-07-20): real user, plain 'se' role ────────
INSERT INTO app.users (webex_email, display_name, active) VALUES
  ('ghajjar@cisco.com', 'Gaby Hajjar', true)
ON CONFLICT (webex_email) DO NOTHING;

INSERT INTO app.user_roles (user_id, role_name)
SELECT u.id, 'se'
FROM app.users u
WHERE u.webex_email = 'ghajjar@cisco.com'
ON CONFLICT DO NOTHING;

COMMIT;
