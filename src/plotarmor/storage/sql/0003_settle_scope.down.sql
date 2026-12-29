-- The older code does not know the scope, so the keys that have it go. An owner who is not a superuser is
-- held to the policies too, and would not see them.
ALTER TABLE plotarmor.api_keys NO FORCE ROW LEVEL SECURITY;
DELETE FROM plotarmor.api_keys WHERE 'settle' = ANY (scopes);
ALTER TABLE plotarmor.api_keys FORCE ROW LEVEL SECURITY;
ALTER TABLE plotarmor.api_keys DROP CONSTRAINT api_keys_settle_names_a_person;
ALTER TABLE plotarmor.api_keys DROP CONSTRAINT api_keys_scopes_check;
ALTER TABLE plotarmor.api_keys ADD CONSTRAINT api_keys_scopes_check
    CHECK (cardinality(scopes) > 0 AND scopes <@ ARRAY['ingest', 'read', 'assess', 'admin']);
