CREATE SCHEMA IF NOT EXISTS plotarmor;

CREATE TABLE IF NOT EXISTS plotarmor.schema_migrations (
    version text PRIMARY KEY,
    checksum text NOT NULL,
    down_checksum text NOT NULL,
    applied_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE IF NOT EXISTS plotarmor.event_keys (
    org_id text NOT NULL,
    project_id text NOT NULL,
    run_id text NOT NULL,
    seq bigint NOT NULL CHECK (seq > 0),
    event_sha256 char(64) NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (org_id, project_id, run_id, seq)
);

CREATE TABLE IF NOT EXISTS plotarmor.events (
    org_id text NOT NULL,
    project_id text NOT NULL,
    run_id text NOT NULL,
    seq bigint NOT NULL CHECK (seq > 0),
    at_ms bigint NOT NULL CHECK (at_ms >= 0),
    occurred_at timestamptz NOT NULL,
    event jsonb NOT NULL,
    redacted boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
) PARTITION BY RANGE (occurred_at);

CREATE TABLE IF NOT EXISTS plotarmor.events_default
    PARTITION OF plotarmor.events DEFAULT;

CREATE INDEX IF NOT EXISTS events_tenant_run_seq_idx
    ON plotarmor.events (org_id, project_id, run_id, seq);
CREATE INDEX IF NOT EXISTS events_tenant_occurred_idx
    ON plotarmor.events (org_id, project_id, occurred_at DESC);
CREATE INDEX IF NOT EXISTS event_keys_tenant_run_idx
    ON plotarmor.event_keys (org_id, project_id, run_id, seq);

CREATE TABLE IF NOT EXISTS plotarmor.action_slots (
    org_id text NOT NULL,
    project_id text NOT NULL,
    action_key char(64) NOT NULL,
    slot bigint NOT NULL CHECK (slot > 0),
    attempt_number bigint NOT NULL CHECK (attempt_number > 0),
    state text NOT NULL CHECK (state IN ('claimed', 'uncertain', 'done', 'failed')),
    tool text NOT NULL,
    content_sha256 char(64) NOT NULL,
    attempt jsonb NOT NULL,
    effect_id text,
    result jsonb,
    confirmed_by text CHECK (confirmed_by IS NULL OR confirmed_by IN ('response', 'read_back')),
    finished_at_ms bigint,
    result_expires_at_ms bigint,
    extra_effect_ids jsonb NOT NULL DEFAULT '[]'::jsonb,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (org_id, project_id, action_key, slot)
);
CREATE INDEX IF NOT EXISTS action_slots_tenant_action_idx
    ON plotarmor.action_slots (org_id, project_id, action_key, slot);
CREATE INDEX IF NOT EXISTS action_slots_retention_idx
    ON plotarmor.action_slots (org_id, project_id, updated_at);

CREATE TABLE IF NOT EXISTS plotarmor.records (
    org_id text NOT NULL,
    project_id text NOT NULL,
    kind text NOT NULL,
    record_id text NOT NULL,
    record jsonb NOT NULL,
    final boolean NOT NULL DEFAULT true,
    erased boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (org_id, project_id, kind, record_id)
);
CREATE INDEX IF NOT EXISTS records_tenant_kind_created_idx
    ON plotarmor.records (org_id, project_id, kind, created_at DESC, record_id DESC);
CREATE INDEX IF NOT EXISTS records_run_id_idx
    ON plotarmor.records (org_id, project_id, ((record->>'run_id')));

CREATE TABLE IF NOT EXISTS plotarmor.api_keys (
    org_id text NOT NULL,
    project_id text NOT NULL,
    key_id text NOT NULL,
    key_hash char(64) NOT NULL,
    display_prefix text NOT NULL,
    scopes text[] NOT NULL CHECK (cardinality(scopes) > 0),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at timestamptz,
    revoked_at timestamptz,
    PRIMARY KEY (org_id, project_id, key_id),
    UNIQUE (org_id, project_id, key_hash)
);
CREATE INDEX IF NOT EXISTS api_keys_hash_idx ON plotarmor.api_keys (key_hash);

CREATE TABLE IF NOT EXISTS plotarmor.audit_log (
    org_id text NOT NULL,
    project_id text NOT NULL,
    audit_id uuid NOT NULL,
    actor_key_id text,
    action text NOT NULL,
    resource_type text NOT NULL,
    resource_id text,
    at timestamptz NOT NULL DEFAULT clock_timestamp(),
    details jsonb NOT NULL DEFAULT '{}'::jsonb,
    PRIMARY KEY (org_id, project_id, audit_id)
);
CREATE INDEX IF NOT EXISTS audit_log_tenant_at_idx
    ON plotarmor.audit_log (org_id, project_id, at DESC);

CREATE SEQUENCE IF NOT EXISTS plotarmor.work_queue_id_seq;
CREATE TABLE IF NOT EXISTS plotarmor.work_queue (
    org_id text NOT NULL,
    project_id text NOT NULL,
    job_id bigint NOT NULL DEFAULT nextval('plotarmor.work_queue_id_seq'),
    kind text NOT NULL,
    payload jsonb NOT NULL,
    status text NOT NULL CHECK (status IN ('queued', 'claimed', 'done', 'failed')) DEFAULT 'queued',
    available_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    claimed_at timestamptz,
    finished_at timestamptz,
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    PRIMARY KEY (org_id, project_id, job_id)
);
CREATE INDEX IF NOT EXISTS work_queue_claim_idx
    ON plotarmor.work_queue (status, available_at, org_id, project_id);

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'plotarmor_service') THEN
        CREATE ROLE plotarmor_service LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOBYPASSRLS;
    END IF;
END
$$;

GRANT USAGE ON SCHEMA plotarmor TO plotarmor_service;
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA plotarmor TO plotarmor_service;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA plotarmor TO plotarmor_service;

ALTER TABLE plotarmor.event_keys ENABLE ROW LEVEL SECURITY;
ALTER TABLE plotarmor.events ENABLE ROW LEVEL SECURITY;
ALTER TABLE plotarmor.action_slots ENABLE ROW LEVEL SECURITY;
ALTER TABLE plotarmor.records ENABLE ROW LEVEL SECURITY;
ALTER TABLE plotarmor.api_keys ENABLE ROW LEVEL SECURITY;
ALTER TABLE plotarmor.audit_log ENABLE ROW LEVEL SECURITY;
ALTER TABLE plotarmor.work_queue ENABLE ROW LEVEL SECURITY;

ALTER TABLE plotarmor.event_keys FORCE ROW LEVEL SECURITY;
ALTER TABLE plotarmor.events FORCE ROW LEVEL SECURITY;
ALTER TABLE plotarmor.action_slots FORCE ROW LEVEL SECURITY;
ALTER TABLE plotarmor.records FORCE ROW LEVEL SECURITY;
ALTER TABLE plotarmor.api_keys FORCE ROW LEVEL SECURITY;
ALTER TABLE plotarmor.audit_log FORCE ROW LEVEL SECURITY;
ALTER TABLE plotarmor.work_queue FORCE ROW LEVEL SECURITY;

DO $$
DECLARE
    table_name text;
BEGIN
    FOREACH table_name IN ARRAY ARRAY['event_keys', 'events', 'action_slots', 'records', 'audit_log', 'work_queue'] LOOP
        EXECUTE format('DROP POLICY IF EXISTS tenant_scope ON plotarmor.%I', table_name);
        EXECUTE format(
            'CREATE POLICY tenant_scope ON plotarmor.%I USING (org_id = current_setting(''plotarmor.org_id'', true) AND project_id = current_setting(''plotarmor.project_id'', true)) WITH CHECK (org_id = current_setting(''plotarmor.org_id'', true) AND project_id = current_setting(''plotarmor.project_id'', true))',
            table_name
        );
    END LOOP;
END
$$;

DROP POLICY IF EXISTS tenant_scope ON plotarmor.api_keys;
CREATE POLICY tenant_scope ON plotarmor.api_keys
    USING (
        (org_id = current_setting('plotarmor.org_id', true)
         AND project_id = current_setting('plotarmor.project_id', true))
        OR key_hash = current_setting('plotarmor.api_key_hash', true)
    )
    WITH CHECK (
        org_id = current_setting('plotarmor.org_id', true)
        AND project_id = current_setting('plotarmor.project_id', true)
    );
