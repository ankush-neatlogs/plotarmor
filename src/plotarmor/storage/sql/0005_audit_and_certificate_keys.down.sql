-- WARNING: This rollback drops audit events and trusted certificate keys.
-- Make a backup first.
DROP TABLE plotarmor.certificate_keys;
DROP TABLE plotarmor.audit_events;
