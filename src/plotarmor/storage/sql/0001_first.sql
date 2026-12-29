-- The first tables of the service. docs/storage.md says why they look like this.
--
-- Every row belongs to one project of one organization. Every primary and unique key starts with both,
-- and a policy on every table shows a session only the rows of the project that it has named in
-- plotarmor.org_id and plotarmor.project_id. A session that has named none sees nothing.

DO $$
BEGIN
    -- A role belongs to the whole server, so another database may have made it at this moment.
    CREATE ROLE plotarmor_service NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
EXCEPTION WHEN duplicate_object OR unique_violation THEN
    NULL;
END
$$;

CREATE TABLE plotarmor.api_keys (
    org_id text NOT NULL CHECK (org_id <> ''),
    project_id text NOT NULL CHECK (project_id <> ''),
    key_id text NOT NULL CHECK (key_id <> ''),
    -- The key itself is never stored. It is 32 random bytes, so a plain hash cannot be guessed back.
    key_sha256 text NOT NULL CHECK (key_sha256 ~ '^[0-9a-f]{64}$'),
    scopes text[] NOT NULL CHECK (cardinality(scopes) > 0 AND scopes <@ ARRAY['ingest', 'read', 'assess', 'admin']),
    label text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at timestamptz,
    revoked_at timestamptz,
    PRIMARY KEY (org_id, project_id, key_id),
    UNIQUE (org_id, project_id, key_sha256)
);
CREATE INDEX api_keys_by_hash ON plotarmor.api_keys (key_sha256);

-- Events are stored once, by run and seq. `event` is the canonical JSON of the record, kept as text:
-- jsonb cannot hold every string that a tool may return, and would write numbers in its own way.
CREATE TABLE plotarmor.events (
    org_id text NOT NULL CHECK (org_id <> ''),
    project_id text NOT NULL CHECK (project_id <> ''),
    run_id text NOT NULL,
    seq bigint NOT NULL CHECK (seq > 0),
    sha256 text NOT NULL,
    event text NOT NULL,
    received_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (org_id, project_id, run_id, seq)
);
CREATE INDEX events_by_age ON plotarmor.events (org_id, project_id, received_at);

-- One row for each permitted write: the memory of the Shield. `record` is the ActionRecord.
CREATE TABLE plotarmor.action_slots (
    org_id text NOT NULL CHECK (org_id <> ''),
    project_id text NOT NULL CHECK (project_id <> ''),
    action_key text NOT NULL,
    slot integer NOT NULL CHECK (slot > 0),
    target_key text NOT NULL,
    effect_id text,
    state text NOT NULL CHECK (state IN ('claimed', 'uncertain', 'done', 'failed')),
    record text NOT NULL,
    changed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (org_id, project_id, action_key, slot)
);
-- A read-back finds the effects of every action on the same thing, so they are looked up together.
CREATE INDEX action_slots_by_target ON plotarmor.action_slots (org_id, project_id, target_key, effect_id);
-- The writes that a person may have to settle, and the results that are due to be forgotten.
CREATE INDEX action_slots_by_state ON plotarmor.action_slots (org_id, project_id, state, changed_at);

-- Everything that is computed from events, and what people upload. `fields` holds the values that a
-- list can be filtered by, as text. `position` orders a list: the newest record has the highest.
CREATE TABLE plotarmor.records (
    org_id text NOT NULL CHECK (org_id <> ''),
    project_id text NOT NULL CHECK (project_id <> ''),
    kind text NOT NULL,
    record_id text NOT NULL,
    position bigint GENERATED ALWAYS AS IDENTITY,
    run_id text,
    final boolean NOT NULL DEFAULT true,
    sha256 text NOT NULL,
    fields jsonb NOT NULL,
    record text NOT NULL,
    stored_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (org_id, project_id, kind, record_id)
);
CREATE INDEX records_newest ON plotarmor.records (org_id, project_id, kind, position DESC);
CREATE INDEX records_by_run ON plotarmor.records (org_id, project_id, kind, run_id, position DESC)
    WHERE run_id IS NOT NULL;

-- FORCE: the owner of the tables is held to the policies too. Only a superuser and a role with
-- BYPASSRLS are not, and the service refuses to start as one of those.
ALTER TABLE plotarmor.api_keys ENABLE ROW LEVEL SECURITY;
ALTER TABLE plotarmor.api_keys FORCE ROW LEVEL SECURITY;
ALTER TABLE plotarmor.events ENABLE ROW LEVEL SECURITY;
ALTER TABLE plotarmor.events FORCE ROW LEVEL SECURITY;
ALTER TABLE plotarmor.action_slots ENABLE ROW LEVEL SECURITY;
ALTER TABLE plotarmor.action_slots FORCE ROW LEVEL SECURITY;
ALTER TABLE plotarmor.records ENABLE ROW LEVEL SECURITY;
ALTER TABLE plotarmor.records FORCE ROW LEVEL SECURITY;

CREATE FUNCTION plotarmor.is_mine(org_id text, project_id text) RETURNS boolean
    LANGUAGE sql STABLE PARALLEL SAFE
    RETURN org_id = current_setting('plotarmor.org_id', true)
       AND project_id = current_setting('plotarmor.project_id', true);

CREATE POLICY tenant ON plotarmor.events
    USING (plotarmor.is_mine(org_id, project_id)) WITH CHECK (plotarmor.is_mine(org_id, project_id));
CREATE POLICY tenant ON plotarmor.action_slots
    USING (plotarmor.is_mine(org_id, project_id)) WITH CHECK (plotarmor.is_mine(org_id, project_id));
CREATE POLICY tenant ON plotarmor.records
    USING (plotarmor.is_mine(org_id, project_id)) WITH CHECK (plotarmor.is_mine(org_id, project_id));
-- A request names its key before anyone knows whose it is. With the hash of a key, a session can
-- read the one row of that key, and nothing else.
CREATE POLICY tenant ON plotarmor.api_keys
    USING (plotarmor.is_mine(org_id, project_id)) WITH CHECK (plotarmor.is_mine(org_id, project_id));
CREATE POLICY own_key ON plotarmor.api_keys FOR SELECT
    USING (key_sha256 = current_setting('plotarmor.key_sha256', true));

GRANT USAGE ON SCHEMA plotarmor TO plotarmor_service;
GRANT SELECT ON plotarmor.migrations TO plotarmor_service;
GRANT SELECT, INSERT, UPDATE ON plotarmor.api_keys TO plotarmor_service;
GRANT SELECT, INSERT, UPDATE, DELETE ON plotarmor.events, plotarmor.action_slots, plotarmor.records
    TO plotarmor_service;
GRANT EXECUTE ON FUNCTION plotarmor.is_mine(text, text) TO plotarmor_service;
