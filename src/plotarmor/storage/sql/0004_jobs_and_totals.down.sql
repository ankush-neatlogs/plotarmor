-- The older code cannot read a slot with a job, a number or the reason of a doubt, and without the slot its
-- write could be made again. So the way back is closed while there is one.
ALTER TABLE plotarmor.action_slots NO FORCE ROW LEVEL SECURITY;
DO $$
BEGIN
    IF EXISTS (
        SELECT FROM (
            SELECT state, replace(replace(record, '\\', ''), '\u0000', '')::json AS data
            FROM plotarmor.action_slots
        ) AS stored
        WHERE state = 'accepted' OR data -> 'job' IS NOT NULL OR data -> 'uncertain_reason' IS NOT NULL
            OR data #> '{attempt,total}' IS NOT NULL OR data ->> 'confirmed_by' IN ('job', 'total')
    ) THEN
        RAISE EXCEPTION 'a stored write needs migration 0004, and going back would forget it';
    END IF;
END $$;
ALTER TABLE plotarmor.action_slots DROP COLUMN tool, DROP COLUMN job_id, DROP COLUMN total_key,
    DROP COLUMN settles_at_ms;
ALTER TABLE plotarmor.action_slots DROP CONSTRAINT action_slots_state_check;
ALTER TABLE plotarmor.action_slots ADD CONSTRAINT action_slots_state_check
    CHECK (state IN ('claimed', 'uncertain', 'done', 'failed'));
ALTER TABLE plotarmor.action_slots FORCE ROW LEVEL SECURITY;
