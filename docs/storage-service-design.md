# Storage and service boundary

## Scope

The service owns tenant-scoped Postgres state. The storage lane owns SQL, migrations, transaction boundaries, and conversion between JSON and schema records. The service lane owns HTTP authentication, request validation, response limits, and route errors.

## DATA-001: tables

**Input:** validated PlotArmor records and store method arguments.

**Output:** tenant-scoped rows in `plotarmor.events`, `plotarmor.action_slots`, `plotarmor.records`, `plotarmor.api_keys`, `plotarmor.audit_log`, and `plotarmor.work_queue`.

**Owner:** storage. The service supplies tenant settings after API-key authentication.

**Invalid states:** a row with a missing tenant, a duplicate tenant-scoped key, an unknown migration checksum, a direct query without a tenant setting, or a record that cannot rebuild its schema type. PostgreSQL rejects the first four. Storage raises `ContractError` or `Conflict` for the last state.

**Dependencies:** `plotarmor.schema`, `plotarmor.interfaces`, PostgreSQL 16+, psycopg 3.

**Verification:** `python -m unittest discover -s tests` and the PostgreSQL integration test with `PLOTARMOR_TEST_DATABASE_URL`.

## DATA-005: retention

Events stay for 90 days. Stored action results stay for 30 days. Action slots stay for 400 days, except claimed and uncertain slots, which stay until resolution. Passports and computed records stay for 400 days. Certificates and audit rows stay for seven years. Erasure replaces payload values with a hash tombstone and keeps event sequence and identity columns.

Retention is a worker concern. The schema stores timestamps and the migration installs indexes for the cleanup predicates. Cleanup must not delete an action slot that is claimed or uncertain.

## DATA-007: deduplication

The event key is `(org_id, project_id, run_id, seq)`. The action slot key is `(org_id, project_id, action_key, slot)`. The record key is `(org_id, project_id, kind, record_id)`. The API-key hash is globally unique only after its tenant columns, so every unique constraint starts with `(org_id, project_id)` except the hash lookup index.

A repeated event batch with equal JSON is accepted. A repeated key with different JSON returns a conflict. Action claims use a PostgreSQL transaction advisory lock per tenant and action key before they inspect or create slots.

## DATA-008: partitioning

Events use monthly range partitions on `occurred_at`. A default partition protects ingestion before the worker creates a month partition. The migration runner creates the current and next month partitions. A later retention job creates future partitions and drops expired event partitions only after the retention check.

The partitioned table cannot enforce a unique key without the partition column. Storage therefore checks an existing `(org_id, project_id, run_id, seq)` row under a transaction advisory lock before insertion. The partition-local index still supports the tenant and run lookup.

## DATA-009: receipt and payload limits

Inline event payloads keep the schema limit of 256 KiB. The HTTP body limit is 1 MiB. Event batches contain at most 1,000 events. API pages contain at most 200 records. Action results use the schema `Payload` limit and are never returned by HTTP routes.

Oversize input returns 413 before record storage. Oversize stored values become hash-only payloads. Logs never include request bodies, API keys, event payloads, or action results.

## API-001: API-key authentication

**Input:** `Authorization: Bearer <token>`.

**Output:** an internal `Principal` with `org_id`, `project_id`, and scopes. The raw token never enters storage or logs. Storage keeps only SHA-256 of the complete token, plus a display prefix.

**Owner:** service authentication. The API key row is created by `create_api_key` and cannot be read across tenants.

**Invalid states:** absent, malformed, unknown, revoked, expired, or scope-missing tokens return one plain error shape. The request body never supplies tenant scope.

**Verification:** API tests use two synthetic keys and assert that the second key gets 404 for the first key's records.

## API-012: pagination

List routes accept `cursor` and `limit`. The limit defaults to 50 and is capped at 200. Cursors contain an opaque base64url JSON value with the last `(created_at, record_id)` pair. Invalid cursors return 400. The response has `records` and `next_cursor` only.

**Owner:** service validates the wire values. storage applies the cursor in SQL. Empty pages return an empty list and a null cursor.

## SEC-002: passport scope

A passport stores `org_id` and `project_id` as required columns and in its JSON record. PostgreSQL row-level security compares both columns with transaction-local settings. The service sets those settings from the API key only. A wrong-tenant lookup returns no row and the service returns 404.

## INFRA-001: local services

`docker-compose.yml` starts PostgreSQL 16 with a health check, a random host port by default, and a named volume. It uses synthetic local credentials only. Tests start a throwaway PostgreSQL container with Docker, discover its random port, and remove it in cleanup.

## Rollback

Migration `0001_core` has `0001_core.down.sql`. The runner stores the up and down checksums, takes a PostgreSQL advisory lock, and applies one migration per transaction. It refuses a changed file. Rollback is tested by applying the migration, checking the tables and policies, running the down migration, and checking that the tables are absent.
