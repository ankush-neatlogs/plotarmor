-- The Shield follows jobs that a tool has started, and numbers that a write moves. A job id must be found
-- in all actions of a tool, and a number in all actions of a project, so both get columns.
ALTER TABLE plotarmor.action_slots NO FORCE ROW LEVEL SECURITY;
ALTER TABLE plotarmor.action_slots DROP CONSTRAINT action_slots_state_check;
ALTER TABLE plotarmor.action_slots ADD CONSTRAINT action_slots_state_check
    CHECK (state IN ('claimed', 'uncertain', 'accepted', 'done', 'failed'));
ALTER TABLE plotarmor.action_slots
    ADD COLUMN tool text,
    ADD COLUMN job_id text,
    ADD COLUMN total_key text,
    ADD COLUMN settles_at_ms bigint;
-- Nobody knows which numbers the older writes moved. A blank key says so. A stored result can hold a NUL
-- character, which Postgres does not read from JSON, so it is left out here: first the escaped backslashes,
-- so that what remains of \u0000 is one. `record` itself stays as it is.
UPDATE plotarmor.action_slots AS slot SET
    tool = data ->> 'tool',
    total_key = '',
    settles_at_ms = (data #>> '{attempt,settles_at_ms}')::bigint
FROM (
    SELECT org_id, project_id, action_key, slot,
        replace(replace(record, '\\', ''), '\u0000', '')::json AS data
    FROM plotarmor.action_slots
) AS stored
WHERE (slot.org_id, slot.project_id, slot.action_key, slot.slot)
    = (stored.org_id, stored.project_id, stored.action_key, stored.slot);
ALTER TABLE plotarmor.action_slots ALTER COLUMN tool SET NOT NULL, ALTER COLUMN settles_at_ms SET NOT NULL;
ALTER TABLE plotarmor.action_slots FORCE ROW LEVEL SECURITY;
CREATE INDEX action_slots_by_job ON plotarmor.action_slots (org_id, project_id, tool, job_id)
    WHERE job_id IS NOT NULL;
CREATE INDEX action_slots_by_total ON plotarmor.action_slots (org_id, project_id, total_key, settles_at_ms);
