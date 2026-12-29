# Runbook: operate the PlotArmor service

You operate the PlotArmor service for a team. This page says how to start it, change its settings, make and stop keys, back it up, restore it, upgrade it, read its signals, and handle the failures that need a person.

The service is one process in front of Postgres 16. It is the memory of the writes that the Shield permits, and it stores the runs, passports, results and receipts of the team. [service.md](service.md) explains the design. [storage.md](storage.md) explains the tables. [observability.md](observability.md) explains the log, spans and metrics. [security.md](security.md) explains the access rules.

## Prerequisites

- Docker with Compose, and a checkout of this repository. The compose file is [compose.yaml](../compose.yaml).
- A Postgres 16 database for the service. Compose starts one.
- For access from other machines, a reverse proxy with TLS in front of the service port. The service speaks plain HTTP, and a key without TLS can be read on the way.
- For the service without Docker: Python 3.11 or later, and the extra `service` (`uv pip install -e '.[service]'`).

## Start the service

Run these commands from the root of the checkout.

```sh
docker compose up --detach --wait
docker compose logs setup
docker compose ps
```

Compose starts these services:

- `secrets` creates the database passwords in the Docker volume `plotarmor_secrets`, and writes only the service URL into the read-only volume `plotarmor_api_access`.
- `db` runs Postgres 16 with the data in the Docker volume `plotarmor_data`.
- `setup` runs the migrations, sets the password of `plotarmor_service`, and makes the first key when the project has none.
- `api` runs the service. It receives only `plotarmor_api_access`, and it never mounts `plotarmor_secrets`.

The service answers on `http://127.0.0.1:8080` by default. Set `PLOTARMOR_PORT` before the first start to publish another port. The first key belongs to the project `default` of the organization `local`. Set `PLOTARMOR_ORGANIZATION` and `PLOTARMOR_PROJECT` before the first start to name the project yourself.

`docker compose logs setup` shows one line `migrated: NAME` for each migration that ran, and the first key. The key starts with `pa_`. It is shown once. Keep it like a password. A later `docker compose run --rm setup` prints `The project PROJECT of ORGANIZATION has a key already. None was made.` and makes no second key.

Check the service and its database with the health address. It needs no key.

```sh
curl --fail http://127.0.0.1:8080/healthz
```

The answer is `{"status": "ok"}`. A successful health check writes no log line. A failed database gives `503` with code `store_failed`.

Without Docker, run these steps:

1. Install the extra: `uv pip install -e '.[service]'`.
2. Set `PLOTARMOR_ADMIN_DATABASE_URL` to the URL of the administrator of the database.
3. Set `PLOTARMOR_SERVICE_PASSWORD` to a new password for `plotarmor_service`.
4. Run `python -m plotarmor.service migrate`.
5. Set `PLOTARMOR_DATABASE_URL=postgresql://plotarmor_service:PASSWORD@HOST/DATABASE`.
6. Run `python -m plotarmor.service serve`.

The service refuses to start as a superuser or a role with `BYPASSRLS`. It also refuses a role that is not a member of `plotarmor_service`. Row-level security is the protection between projects, and those roles can pass it. The startup prints `PlotArmor serves http://HOST:PORT` after it binds the port.

## Settings

The service reads the three database settings from environment variables or matching `_FILE` variables. The three settings are `PLOTARMOR_ADMIN_DATABASE_URL`, `PLOTARMOR_DATABASE_URL` and `PLOTARMOR_SERVICE_PASSWORD`. A `_FILE` variable names a file, and the service trims the space around its text. Other settings do not have a `_FILE` form.

| Setting | Used by | Meaning |
|---|---|---|
| `PLOTARMOR_PORT` | `compose.yaml` | Host port of the service, mapped to `127.0.0.1` by default. Default: `8080` |
| `PLOTARMOR_ORGANIZATION` | `setup` | Organization of the first key. Default: `local` |
| `PLOTARMOR_PROJECT` | `setup` | Project of the first key. Default: `default` |
| `PLOTARMOR_ADMIN_DATABASE_URL` | `migrate`, `setup` | Database URL of the administrator for migrations. The migrations use a statement timeout of 600 seconds |
| `PLOTARMOR_SERVICE_PASSWORD` | `migrate`, `setup` | Password for `plotarmor_service`. `migrate` sets it when it migrates to the newest version |
| `PLOTARMOR_DATABASE_URL` | `serve`, `create-key` | Database URL of the service role `plotarmor_service` |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | `serve` | Address of the OpenTelemetry collector. Empty sends nothing |
| `OTEL_SERVICE_NAME` | `serve` | Service name in spans and metrics. Default: `plotarmor` |

`OTEL_TRACES_SAMPLER`, `OTEL_EXPORTER_OTLP_HEADERS` and the other OpenTelemetry variables work as OpenTelemetry documents them. `OTEL_TRACES_EXPORTER=none` turns off spans, and `OTEL_METRICS_EXPORTER=none` turns off metrics. `compose.yaml` passes `OTEL_EXPORTER_OTLP_ENDPOINT` to the API container. From inside a container on Docker Desktop, a collector on the host is `http://host.docker.internal:4318`.

The `serve` command takes `--host` (default `127.0.0.1`), `--port` (default `8080`) and `--log-level` (`info`, `warning` or `error`; default `info`). The container runs `serve --host 0.0.0.0 --port 8080`. The published port is on `127.0.0.1` by default.

The service holds these limits:

- 16 database connections in the pool.
- 2 seconds to wait for a connection.
- 5 seconds for a statement or a lock wait.
- 2 MiB for a request body.
- 1,000 events in one request.
- 200 records on one page, and 50 when the request names no `limit`.

Keep the database server clock slewed, not stepped. A clock that jumps forward can take a running write for lost, and the write can be made twice.

## Keys

A key belongs to one organization and one project. The service takes the project of a request from the key, and never from the request body. The service stores only the SHA-256 of the key. A key is shown once, when it is made.

| Scope | For | What it may do |
|---|---|---|
| `ingest` | Agents | Claim and finish writes, send events, find the slots of an action. It receives the stored result of a write for the agent that repeats it. Keep it as secret as the results of the tools |
| `read` | People and the web app | Read runs, events, passports, results, receipts and action receipts. It never gets the stored result of a write |
| `settle` | A person who decides about a write in doubt | Find the slots of an action without the stored result, and end a write with a settlement. It cannot store a result. It can do nothing else |
| `assess` | Assessment owners | Store assessments, certificates and stored evidence. It cannot change trusted signing keys |
| `admin` | Project administrators | Change trusted signing keys, revoke certificates and revoke API keys |

The first key has `ingest` and `read`. Give each agent a key with `ingest` only. Never give an agent a key with `settle`. With a `settle` key, the word of the agent counts as the word of a person. A key with `settle` needs a label. The label is the name of the person who decides with it.

Make a key for an agent:

```sh
docker compose run --rm setup create-key --organization acme --project support --scopes ingest
```

Make a key for a person who settles writes:

```sh
docker compose run --rm setup create-key --organization acme --project support --scopes settle --label Ana
```

`create-key` prints three lines: `A key for the project PROJECT of ORGANIZATION, with SCOPES.`, `It is shown once, here. Keep it like a password:`, and the key. Add `--if-none` to make no key when the project already has a usable key. Without Docker, run `python -m plotarmor.service create-key` with `PLOTARMOR_DATABASE_URL` set to the service role. The command needs the `PLOTARMOR_DATABASE_URL` setting, and not the administrator URL.

`assess` keys store assessments and certificates. An `admin` key is also needed when a request changes trusted certificate keys. The service reads the `RunResult` files that `plotarmor assess` writes.

There is no command that creates a certificate in the service. Run `plotarmor assess --key KEY_FILE --dir DIR` on the laptop, then send its assessment, records, certificate and `keys.json` to `POST /v1/assessments` and `POST /v1/certificates`. The service reads stored evidence and does not run the agent.


## Back up and restore

The database is the memory of every write. **If it is lost, a repeated write is a new write.** Never remove the Docker volume `plotarmor_data`.

Make a backup with `pg_dump`:

```sh
docker compose exec -T db pg_dump --username=postgres --format=custom plotarmor > plotarmor.dump
```

**Warning:** `pg_restore --clean` deletes everything that is not in the dump, also what was written after it. Make a backup of the present state first.

To restore, stop the agents and the service. Load the dump. Start the service again.

```sh
docker compose stop api
docker compose exec -T db pg_restore --username=postgres --dbname=plotarmor --clean --if-exists < plotarmor.dump
docker compose start api
```

Writes that were made after the backup are unknown to the restored database. Check them by hand in the target system before the agents go on.

A final passport cites its result and its receipts. The record store checks the project, identity and digest on each read. A final passport without its cited result or receipt causes a storage error, also on a list request. Restore the missing evidence from a consistent backup. Do not compute a replacement from later events.

## Upgrade and go back

An upgrade runs the new migrations at `docker compose up`. Update the checkout, then run these commands:

```sh
docker compose up --detach --wait --build
docker compose logs setup
```

The setup job runs the migrations before the API starts. Each migration runs in one transaction with the row that says that it ran. One session migrates at a time. Two services that start together wait for each other, and the second finds nothing to do.

The service checks the database at startup and refuses to start when the database is not at the version of the code. A changed migration file stops the start:

- `the database is at migration N, and this code needs M. Run: python -m plotarmor.service migrate`
- `the database has migration V (NAME), which this code does not know. It was migrated by a newer PlotArmor: run that version`
- `migration NAME was changed after it ran on this database. Restore the file: what the database holds no longer follows from the migrations`

Upgrade the service before its clients. Readers refuse unknown fields, and older readers refuse records of a newer contract ([architecture.md](architecture.md#10-service-storage-and-deployment)).

**Warning: the way back deletes data. Make a backup first.** The command `python -m plotarmor.service migrate --to N` goes back to version N. It runs the `.down.sql` file of each later migration, and it deletes the row of that migration. Each step drops or deletes what the later migration made, with the data in it.

- Back from `0001_first` drops the base tables and their data.
- Back from `0002_run_ingest` drops the ingest boundary table.
- Back from `0003_settle_scope` deletes the keys with the scope `settle`. The older code does not know that scope.
- Back from `0004_jobs_and_totals` is refused while a slot has a job or a total. The older code cannot read such a slot, and its write could be made again. The migration raises `a stored write needs migration 0004, and going back would forget it`.
- Back from `0005_audit_and_certificate_keys` drops audit events and trusted certificate keys.

To go back with Compose, stop the API first, run the command in the setup service, and then run the older code:

```sh
docker compose stop api
docker compose run --rm setup migrate --to N
```

Without Docker, set `PLOTARMOR_ADMIN_DATABASE_URL` and run `python -m plotarmor.service migrate --to N`. The migration prints `migrated: NAME` for each step forward, and `migrated: back from NAME` for each step back. An unknown version gives exit code 2 and `there is no migration N`.

## What the log and counters say

`serve` writes one JSON object for each line to stderr. Each request has one line with these fields:

| Field | Meaning |
|---|---|
| `time`, `level`, `logger`, `message` | Always present |
| `request_id` | The ID that the client gets in the header `X-Request-Id` |
| `org_id`, `project_id`, `key_id` | Present after the key is known. A request without a valid key has none |
| `trace_id` | Present when the request belongs to a trace |
| `method`, `route`, `status`, `ms`, `error` | On a request line. `error` is the code of the answer, such as `no_key` or `not_found` |
| `run` | On a line about one run, as the first 16 characters of the SHA-256 of the run ID |
| `failure` | On a failure line, as the kind and place in the code, such as `KeyError at app.py:212` |

The log holds no body, key, header, address or query from a client. It tells an address as its route, such as `/v1/runs/{id}/passport`. It holds no run ID, because people choose run IDs. A health check that succeeds writes no line. `serve --log-level warning` leaves out request lines and keeps failures. The log names all projects, so give it to the operators of the service only.

To find a run from its hash of 16 characters, run this query as the owner of the database:

```sql
SELECT run_id FROM plotarmor.records
WHERE kind = 'Passport' AND left(encode(sha256(convert_to(run_id, 'UTF8')), 'hex'), 16) = '...';
```

Spans and metrics go to the collector that `OTEL_EXPORTER_OTLP_ENDPOINT` names, by OTLP over HTTP. Without that setting, the service sends nothing. If the collector does not answer, spans and metrics are dropped, the log says so, and no request waits. At shutdown the service tries for at most 3 seconds to send what is left. Each request is one span. Below it are a `database transaction` span for each transaction and a `judge run` span when a passport becomes final.

The metrics are:

| Metric | Labels | What it tells you | What to do |
|---|---|---|---|
| `http.server.request.duration` | `http.request.method`, `http.route`, `http.response.status_code` | Request count, time and errors. A guarded write has a budget of 40 ms at p95 for its two calls together | Watch the p95 of the claim and finish routes |
| `plotarmor.claims` | `outcome`: `run`, `replay`, `wait`, `resolve`, `conflict` | New writes and stopped repeats. `conflict` is a repeat with other content | Compare `run` and `replay` with the number of writes that the agents expect |
| `plotarmor.writes.ended` | `state`: `done`, `failed`, `uncertain`; `by`: `response`, `read_back`, `person`, `nobody` | How writes ended. A rise of `uncertain` means that a target system loses answers | Check the target systems and the writes in doubt |
| `plotarmor.events.stored` | | New events. An event that was sent twice counts once | Watch for a stop in the count while agents run |
| `plotarmor.runs.closed` | `verdict`: `pass`, `warn`, `block`, `not_judged` | Passports that became final | Look at the log when `not_judged` rises |
| `plotarmor.database.failures` | | Requests that ended with `503` because of the database | **Alert on any value above 0** |
| `plotarmor.database.connections` | `state`: `idle`, `used` | How full the connection pool is | Compare `used` with the pool of 16 connections |
| `plotarmor.database.waiting` | | Requests that wait for a connection | When it stays above 0, the pool is too small or the database is too slow |

A counter starts at 0 with the process. Two requests that close the same run at the same moment can both count it.

## The database does not answer

When the database is up but does not answer in time, or the connection fails, the service answers `503` with code `store_failed` and the message `The service cannot reach its database. Try again later.` It increments `plotarmor.database.failures` and writes an error line with the first line that Postgres gives. A statement or lock wait over 5 seconds and a wait over 2 seconds for a connection give the same answer.

Agents feel the failure like this:

- A call to the service before or after a guarded write waits at most `Client(timeout=1.5)` seconds, and never more than the `store_timeout` of `Armor` (2.0 seconds by default). The tool setting `on_shield_failure` applies: `refuse` is the default, and `allow` lets the write go on. A refused write reaches the agent as `WriteRefused` with code `shield_failed`.
- Events stay in the local event file. `EventSender` sends them in batches in the background when the service returns. `flush()` and `close()` return `False` after a timeout or loss. Check `unsent_runs` and `lost`.
- After the service returns, start the task again with the same `task_id`. An earlier write that may have happened stays in doubt until the service can settle it.

If the database container stopped but its volume is intact, start it and the service again with `docker compose up --detach --wait`. The service replaces closed connections from the pool. Check `/healthz` and watch `plotarmor.database.failures`.

If the data of the database is gone, the memory of the writes is gone. **A repeated write is a new write.** Do not remove the volume `plotarmor_data`. Stop the agents and the service. Restore the newest backup. Check by hand in the target system each write that was made after the backup. Keep the agents stopped until that check is complete.

When the store says that it is damaged, act on the message:

- `the action store is damaged: ... Stop the agents and restore the database. Without it nobody knows which writes were made`
- `the event store is damaged. Check the database before use`
- `the record store is damaged. Check the database before use`
- `a final passport lacks its evidence. Check the database before use`

Stop the agents, restore a consistent backup, and check the target systems for writes that the backup does not hold. Do not delete a slot in doubt. Its write could be made again.

## When a write stays in doubt

A write stays in doubt when the tool may have written, and no read-back, total or job status can tell what happened. A repeated call then gets `refuse_uncertain`. The Shield does not make the write again. The slot stays in the database until a person decides.

A person can settle a write in the service. The service has no command for this yet. Follow these steps:

1. Give the person a key with the scope `settle` and the label of that person. Use one key for each person: `docker compose run --rm setup create-key --organization acme --project support --scopes settle --label Ana`.
2. Find the run. Use the run ID from the agent, or find it from the log hash with the query above.
3. Read the events of the run with a key that has the scope `read`. Each `shield_decision` event names `action_key` and `slot`:

   ```sh
   curl --header "Authorization: Bearer $READ_KEY" \
     "http://127.0.0.1:8080/v1/runs/RUN_ID/events?limit=200"
   ```

4. Read the slots of that action with the key of the person. The answer holds the state, the tool, the content hash and the attempt, and no stored result:

   ```sh
   curl --header "Authorization: Bearer $KEY_OF_ANA" --header "Content-Type: application/json" \
     --data '{"action_key": "ACTION_KEY"}' http://127.0.0.1:8080/v1/actions:find
   ```

5. Look in the target system for the write. The run events show the tool call. The slot shows its state and content hash.
6. Give the decision with a few lines of Python. Use the key of the person, and not an agent key:

   ```python
   from plotarmor.client import Client, HttpActionStore
   from plotarmor.shield import settle

   client = Client("http://127.0.0.1:8080", key_of_ana)
   store = HttpActionStore(client)
   settle(
       store, "acme", "support", action_key, 1,
       happened=True, person="Ana", reason="in the dashboard", effect_id="refund-1",
   )
   ```

Set `happened=True` only when the write is in the target system. Then a repeat is refused as done. Add `effect_id` when the record has an ID. Set `happened=False` only when the write is not there, for sure. Then the next call makes it, and a wrong answer makes a second write.

The name of the person must equal the label of the key. Another name gets `403 wrong_person`. A decision before the time in which the write can still run gets `409 ended`, with the time to look again. The decision stays with the slot for good. A key with only `settle` can find slots without the stored result, and cannot claim or finish a write as a tool.

A write that PlotArmor can settle with a read-back should not reach a person. Check the tool declaration and `timeout_ms` first ([shield.md](shield.md#what-you-need)).

## When a key leaks

A leaked key can do what its scopes allow until the service refuses it. The service checks the key on each request. A revoked key stops at the next request.

1. Make a new key for the same project and the same use. Put it in the agent or in the place that holds the old key. Do not reuse the old key.
2. Find the `key_id` of the old key in the log request lines, or in the `api_keys` table of the database as its owner.
3. Revoke the old key with `python -m plotarmor.service revoke-key --organization acme --project support --key-id key-... --reason "leaked"`. Use `PLOTARMOR_DATABASE_URL` for the service role.

4. Check the runs and events of the project for calls that the old key did not make.
5. If the old key had the scope `settle`, check the settlements that name its label. The key label is the person's name, and a settlement cannot be told apart from that person's own decision.

A revoked key gets the same `401 no_key` answer as an unknown key. Keys are stored by their hash. Do not put a key in a command argument, a commit, a card or a log. The first key in `docker compose logs setup` is visible to whoever reads the log. Make a new key for real use, and revoke the first one.

The service writes an append-only audit event for key creation, key revocation, certificate changes and settlements. It stores the actor, reason, subject and before and after hashes.

## What this service does not do yet

- No worker. A passport becomes final when someone asks for the run or lists the runs. Nothing deletes data after its retention time.
- No command settles a write in doubt. Use the Python call above with a key that has the scope `settle`.
- No TLS, no rate limits and one database. Put TLS in a proxy.
- The service judges a run without the owner's prices and claim types. Those checks are `not_assessed`, so the verdict of a run is not a PASS.
- Events that were not sent before an agent process died stay in the local file. Send them with `EventSender.send_run` from a new sender with the same file.

Owner: the Service lane owns this page and the service. The person who operates the service owns its keys, backups, restores and settlements.
