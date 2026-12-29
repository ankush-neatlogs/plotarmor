# How the service keeps its data

[service.md](service.md) says how to run the service. This page says how its data is kept in Postgres, and why. The code wins if the two differ: [`sql/`](../src/plotarmor/storage/sql/) has the tables, and [`plotarmor.storage`](../src/plotarmor/storage/) has the stores.

Owner: the Storage lane. The Service lane owns HTTP: keys in requests, limits and errors.

## Tables (DATA-001)

| Table | One row is | Written by | Key, after `org_id` and `project_id` |
|---|---|---|---|
| `api_keys` | A key, as its SHA-256 with its scopes | `create_key` | `key_id`, and `key_sha256` |
| `events` | One event of a run | `PostgresEventStore` | `run_id`, `seq` |
| `run_ingest` | The explicit incomplete or final ingest boundary of a run | `PostgresEventStore` | `run_id` |
| `action_slots` | One permitted write: the memory of the Shield | `PostgresActionStore` | `action_key`, `slot` |
| `records` | A record that is computed from events, or that a person uploads | `PostgresRecordStore` | `kind`, `record_id` |
| `audit_events` | An append-only change record without payload values | `add_audit` in the same transaction as the change | `audit_id` |
| `certificate_keys` | A trusted public signing key for one project | `store_keys` | `key_id` |
| `migrations` | A migration that ran, with the hash of its file | `migrate` | `version`. It holds nothing of a tenant |

- **Input:** records of `plotarmor.schema`, which were checked when they were built. **Output:** the same records, read back through `from_dict`, so a row that no longer fits its contract cannot be read.
- A record is stored as its canonical JSON, in a `text` column. `jsonb` cannot hold every text that a tool may return, and would write numbers in its own way. A stored record has the hash that it had when it was made.
- **Invalid states, and what stops them.** A row without a project: `NOT NULL` and a check. Two rows under one key: the primary key. A row that another project can see: the policies below. A record in the wrong place, or one that cannot be read: the store raises `StorageError` and says that the store is damaged. A slot that is missing from an action: the same.
- **Depends on:** Postgres 16 or later, psycopg 3. **Verify:** `python -m unittest discover -s tests -p "test_storage*.py"`.

### Tenants (SEC-002, SEC-011)

Every table has `org_id` and `project_id` first in every key, and every query names both. Row-level security is forced on all seven tenant tables: a transaction sees and writes only the rows of the project that it named with `set_config('plotarmor.org_id', ...)` and `plotarmor.project_id`, and none if it named none. `Database.project` is the only way in which a store opens a transaction, and it names the project.

The service connects as `plotarmor_service`, which owns nothing and cannot bypass the policies, and it refuses to start as a superuser. A key is looked up by its hash: a transaction that names a hash sees the one row with that hash, and cannot change it.

[tests/test_service_isolation.py](../tests/test_service_isolation.py) proves each level with the other one taken away, and shows that each probe finds the leak when its protection is taken out.

## Indexes (DATA-003)

| Lookup | Index |
|---|---|
| The events of a run in order, and one event by its number | The primary key of `events` |
| The slots of an action, and all slots on the same thing with their effects | The primary key of `action_slots`, and `action_slots_by_target` |
| The slots of a tool with the same job id | `action_slots_by_job` |
| The writes that can have moved a total since it was read | `action_slots_by_total` |
| Writes in doubt, and stored results that are due to be forgotten | `action_slots_by_state` |
| A list of one kind of record, newest first | `records_newest` |
| The records of a run: its passport, result and receipts | `records_by_run` |
| A key by its hash | `api_keys_by_hash` |
| Events by age, for retention | `events_by_age` |

A list is filtered with `fields @> ...` on the rows that `records_newest` gives. There is no index on `fields` yet: add a GIN index when a project has more records of one kind than a filter can walk through.

## What makes a thing the same thing (DATA-007)

| Thing | Same when | Sent or made again |
|---|---|---|
| Event | `run_id` and `seq` are equal | Stored once. The same event again changes nothing. Another event under the number is a conflict, and nothing of its batch is stored |
| Write | The action key is equal: project, tool, piece of work and identity fields, as [architecture.md](architecture.md#4-the-shield-idem-001-002-009-010) says | `PostgresActionStore.claim` decides with `plotarmor.shield.rules`, under a lock for the thing that is acted on, on the clock of the database |
| Effect | `target_key` and `effect_id` are equal | One effect belongs to one slot. `finish` checks it under the same lock |
| Job | Tool and job id are equal, in one project | All slots with the id are marked as shared, and the status of the job then proves nothing. The caller cannot set or remove the mark |
| Record | `kind` and `record_id` are equal | The same record again changes nothing. Another one is a conflict, but for an open passport, which its final form replaces once |
| Key | Its SHA-256 | A key cannot be made twice: it is 32 random bytes |

The lock is `pg_advisory_xact_lock` on a number that is made of the project and the `target_key`. Two things with the same number only wait for each other. A `finish` that brings a job id first takes a lock for the id, and then those of all targets that have it, in one order, so two of them cannot block each other. Every method of the action store is one transaction, and one that returns has been flushed to the disk of the server (`synchronous_commit=on`).

### Final passports (PASS-012, API-009, API-010)

The service reads the run, its sub-agents and earlier writes in one read-only Postgres snapshot (`REPEATABLE READ`). The result and action receipts use those events. Later events do not change a final passport. An explicit `complete: true` ingest boundary closes the delivery window after all batches arrive, even when `RunEnded` is not the last event. A batch with `complete: false` is incomplete and keeps the passport open. A legacy client that omits `complete` uses server `received_at` for its 24-hour quiet period, because agent event times can be stale during replay.

The record store commits the final passport, result and receipts in one transaction. If a receipt fails, the transaction rolls back. The next request can try again. A concurrent request that loses the race uses the winner's passport, not its own evidence.

The store checks the project, record identity and digest on each read. A final passport without its cited result or receipt causes a storage error, including on list requests. Restore the missing evidence from a consistent backup. Do not compute a replacement from later events.

## Limits (DATA-009, API-012)

| What | Limit | Beyond it |
|---|---|---|
| The body of a request | 2 MiB | 413, before anything is read into memory beyond the limit |
| Events in one request | 1,000 | 413 |
| Records on one page | 200. 50 if the request names no limit | A larger limit gives 200, with a cursor to the next page |
| A payload in an event | 256 KiB, by the contract of `Payload` | The recorder stores its hash only, before it is sent |
| The stored result of a write | The same | The Shield refuses a repeat as done instead of answering it |
| One statement, and the wait for a lock | 5 seconds | The request fails with 503, and the Shield follows `on_shield_failure` |
| A connection from the pool | 2 seconds | The same |

The caller of `retry` and `finish` sends a record, and only its place, its state and its attempt number are used, to say which attempt is meant. What is saved is made from the stored record. So a caller cannot remove a settlement, or change the tool, the hash of the content or the times of a slot. If the tool answered about something else, the write may have happened and no lookup can deny it. Then `retry`, and `finish` as `failed`, get 409 without a settlement: a person decides, or an effect that is found.

A person's decision has the name that is the label of the key. It is stored whole or not at all: `confirmed_by: person` needs a settlement, and its `happened` must fit the state.

The stored result of a write is given to a key with the scope `ingest` only, through the methods of the action store. No address for reading returns it, and an action receipt does not hold it.

## Retention (DATA-005)

These are the times of [architecture.md](architecture.md#8-evidence-retention-and-redaction). **Nothing enforces them yet:** the service has no worker, so today everything is kept.

| Data | Kept | Then | The rule for the worker |
|---|---|---|---|
| Events | 90 days after `received_at`. Longer while a valid certificate cites them | Payload values are removed, while hashes and `seq` stay. By run or by task | Never a run with an open passport |
| The stored result of a `done` slot | 30 days after `changed_at`, set for each project | `result` is removed from the record. A repeat is refused as done | Only `state = 'done'` |
| A `done` or `failed` slot | 400 days | Deleted. A repeat is new work | Never a slot that is `claimed` or `uncertain`: those stay until someone resolves them |
| Passports, receipts, results | 400 days | Deleted | |
| Keys | For good, also when revoked | | The audit of who could do what |

**Owner:** the worker of the Service lane, when it exists. **Invalid state:** a slot in doubt that was deleted, since its write could then be made again. The rule above forbids it, and the test of the worker must plant such a slot.

## Partitions (DATA-008)

The tables are not partitioned. A project of a million runs has about 20 GB of events, which one table carries, and retention deletes by `events_by_age`.

When PERF-009 misses its limits, `events` is partitioned by month of the run's first event. That needs one more table, which holds the month of each run: a primary key of a partitioned table must contain the column that it is partitioned by, and a run must stay in one partition for `(run_id, seq)` to stay unique. The other tables stay as they are: `action_slots` must never lose a row by a dropped partition.

## Keys of the API (API-001)

- **Input:** `Authorization: Bearer <key>`. **Output:** the organization, the project and the scopes of the key, and nothing else of the request decides those.
- A key is `pa_` and 32 random bytes. It is shown once, by `python -m plotarmor.service create-key`, and stored as its SHA-256. A plain hash is enough for a random key of this length, and it lets the service find the row with one lookup.
- **Invalid states:** no key, an unknown one, a revoked one and an expired one get the same 401. A key without the scope of an address gets 403. `/v1/actions:finish` needs `settle` for what a person decides, and `ingest` for everything else. A record that names another project than the key gets 403, and a record of another project is not found: 404, the same as for one that does not exist.
- **Verify:** `python -m unittest tests.test_service_api tests.test_service_actions tests.test_service_isolation`.

## Migrations (DATA-004, DATA-012)

Plain SQL files in [`sql/`](../src/plotarmor/storage/sql/), numbered without a gap. Each runs in one transaction with the row that says it ran. One session migrates at a time, so two services that start together are safe. The service does not start on a database whose migration files were changed after they ran, or that a newer version has migrated.

Every migration has a `.down.sql`. **Warning: make a backup first.** Going back drops or deletes the data that the later migration made. `migrate --to N` goes back to version N, and each step runs its `.down.sql` file in one transaction.

Back from `0001_first` drops all four base tables. Back from `0002_run_ingest` drops the ingest boundary table. Back from `0003_settle_scope` deletes keys with the `settle` scope. Back from `0004_jobs_and_totals` is refused while a slot has a job or total. Back from `0005_audit_and_certificate_keys` drops audit events and trusted certificate keys. [tests/test_storage_migrations.py](../tests/test_storage_migrations.py) goes back and forward again, and plants a migration that fails half way.
