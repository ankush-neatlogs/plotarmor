DROP SCHEMA IF EXISTS plotarmor CASCADE;

-- PostgreSQL does not permit a migration to drop a role that may own objects in another schema.
-- The service role remains and can be removed by the deployment owner after this rollback.
