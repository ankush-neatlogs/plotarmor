-- Record the explicit boundary after which no more events belong to a run.
CREATE TABLE plotarmor.run_ingest (
    org_id text NOT NULL CHECK (org_id <> ''),
    project_id text NOT NULL CHECK (project_id <> ''),
    run_id text NOT NULL,
    complete boolean NOT NULL,
    PRIMARY KEY (org_id, project_id, run_id)
);
ALTER TABLE plotarmor.run_ingest ENABLE ROW LEVEL SECURITY;
ALTER TABLE plotarmor.run_ingest FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant ON plotarmor.run_ingest
    USING (plotarmor.is_mine(org_id, project_id)) WITH CHECK (plotarmor.is_mine(org_id, project_id));
GRANT SELECT, INSERT, UPDATE ON plotarmor.run_ingest TO plotarmor_service;
