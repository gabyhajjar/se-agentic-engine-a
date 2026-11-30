-- audit schema, verbatim from architecture/02-data-model.md.
-- Append-only: app_rw has INSERT via default privileges; UPDATE/DELETE
-- are revoked explicitly as defense in depth.

SET ROLE app_owner;

CREATE TABLE audit.events (
    id          BIGSERIAL PRIMARY KEY,
    ts          TIMESTAMPTZ NOT NULL DEFAULT now(),
    request_id  TEXT NOT NULL,
    actor_email TEXT,
    service     TEXT NOT NULL,
    action      TEXT NOT NULL,
    resource    TEXT,
    payload     JSONB,
    result      TEXT NOT NULL,
    error       TEXT
);

CREATE INDEX audit_ts_idx      ON audit.events (ts DESC);
CREATE INDEX audit_actor_idx   ON audit.events (actor_email, ts DESC);
CREATE INDEX audit_request_idx ON audit.events (request_id);

RESET ROLE;

REVOKE UPDATE, DELETE ON audit.events FROM app_rw;

-- app_admin: SELECT (for the audit viewer) + INSERT (to record portal actions).
-- No UPDATE/DELETE — append-only invariant applies to the `admin` role too.
GRANT SELECT, INSERT ON audit.events TO app_admin;
GRANT USAGE, SELECT ON audit.events_id_seq TO app_admin;
