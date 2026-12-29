-- Store service changes without storing request values or API secrets.
CREATE TABLE plotarmor.audit_events (
    org_id text NOT NULL CHECK (org_id <> ''),
    project_id text NOT NULL CHECK (project_id <> ''),
    audit_id bigint GENERATED ALWAYS AS IDENTITY,
    at_ms bigint NOT NULL DEFAULT floor(extract(epoch FROM clock_timestamp()) * 1000)::bigint,
    actor_key_id text NOT NULL CHECK (actor_key_id <> ''),
    actor_label text NOT NULL DEFAULT '',
    action text NOT NULL CHECK (action <> ''),
    subject_kind text NOT NULL CHECK (subject_kind <> ''),
    subject_id text NOT NULL CHECK (subject_id <> ''),
    reason text NOT NULL CHECK (reason <> ''),
    before_sha256 text CHECK (before_sha256 IS NULL OR before_sha256 ~ '^[0-9a-f]{64}$'),
    after_sha256 text CHECK (after_sha256 IS NULL OR after_sha256 ~ '^[0-9a-f]{64}$'),
    PRIMARY KEY (org_id, project_id, audit_id)
);
CREATE INDEX audit_events_newest ON plotarmor.audit_events (org_id, project_id, audit_id DESC);
ALTER TABLE plotarmor.audit_events ENABLE ROW LEVEL SECURITY;
ALTER TABLE plotarmor.audit_events FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant ON plotarmor.audit_events
    USING (plotarmor.is_mine(org_id, project_id)) WITH CHECK (plotarmor.is_mine(org_id, project_id));
GRANT SELECT, INSERT ON plotarmor.audit_events TO plotarmor_service;

CREATE TABLE plotarmor.certificate_keys (
    org_id text NOT NULL CHECK (org_id <> ''),
    project_id text NOT NULL CHECK (project_id <> ''),
    key_id text NOT NULL CHECK (key_id <> ''),
    public_key text NOT NULL,
    withdrawn_at_ms bigint,
    withdrawn_because text NOT NULL DEFAULT '',
    PRIMARY KEY (org_id, project_id, key_id)
);
ALTER TABLE plotarmor.certificate_keys ENABLE ROW LEVEL SECURITY;
ALTER TABLE plotarmor.certificate_keys FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant ON plotarmor.certificate_keys
    USING (plotarmor.is_mine(org_id, project_id)) WITH CHECK (plotarmor.is_mine(org_id, project_id));
GRANT SELECT, INSERT, UPDATE ON plotarmor.certificate_keys TO plotarmor_service;
