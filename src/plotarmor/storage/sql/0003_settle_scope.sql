-- What a person decides about a write in doubt needs a key of its own scope: the key of an agent may not
-- speak for a person. The label of such a key is the name of that person, which is stored with each
-- decision. No key gets the new scope by itself.
ALTER TABLE plotarmor.api_keys DROP CONSTRAINT api_keys_scopes_check;
ALTER TABLE plotarmor.api_keys ADD CONSTRAINT api_keys_scopes_check
    CHECK (cardinality(scopes) > 0 AND scopes <@ ARRAY['ingest', 'read', 'settle', 'assess', 'admin']);
ALTER TABLE plotarmor.api_keys ADD CONSTRAINT api_keys_settle_names_a_person
    CHECK (label <> '' OR NOT 'settle' = ANY (scopes));
