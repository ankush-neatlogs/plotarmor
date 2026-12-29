# The PlotArmor service (INFRA-001, API-001)

With a file as its memory, PlotArmor protects the agents of one machine. The service is that memory for a team: agents on many machines share one record of the writes that were made, so two of them that retry the same refund make one refund. It also stores the runs, so that everybody sees them in the web app.

It is one process in front of Postgres 16. [storage.md](storage.md) says how the data is kept, and [architecture.md](architecture.md#10-service-storage-and-deployment) lists the API.

Owner: the Storage and Service lanes.

## Start it

You need Docker with Compose, and a checkout of this repository.

```sh
docker compose up --detach --wait      # Postgres, the migrations, the first key, and the service
docker compose logs setup              # shows that key. It starts with pa_
```

The service now answers on `http://127.0.0.1:8080`, from this machine only. Set `PLOTARMOR_PORT` to use another port. The key is for the project `default` of the organization `local`: set `PLOTARMOR_ORGANIZATION` and `PLOTARMOR_PROJECT` before the first start to name them yourself. The first start creates the database passwords in the Docker volume `plotarmor_secrets`.

The API never mounts `plotarmor_secrets`. Its read-only volume `plotarmor_api_access` contains only the URL for `plotarmor_service`. The setup job uses the administrator URL for migrations. On upgrade, the secrets job uses the existing passwords to create the separate API volume.

To let other machines reach it, put a proxy with TLS in front of the port. The service itself speaks plain HTTP, and a key that travels without TLS can be read on the way.

Without Docker: install the extra with `uv pip install -e '.[service]'`, then run `python -m plotarmor.service migrate` as the owner of an empty database, with its address in `PLOTARMOR_ADMIN_DATABASE_URL` and a new password for the service in `PLOTARMOR_SERVICE_PASSWORD`. Run `python -m plotarmor.service serve` with `PLOTARMOR_DATABASE_URL=postgresql://plotarmor_service:...@host/database`. The service refuses to start as a superuser, because row-level security does not hold for one.

## Get a key

A key belongs to one project, and the project of every request comes from its key. A key is shown once, when it is made, and only its hash is stored.

```sh
docker compose run --rm setup create-key --organization acme --project support --scopes ingest
```

| Scope | For | What it may do |
|---|---|---|
| `ingest` | Agents | Claim and finish writes, and send events. It gets the stored result of a write back, for the agent that repeats it, so keep it as secret as those results |
| `read` | People and the web app | Read runs, passports, results and receipts. It never gets a stored result |
| `settle` | A person who decides about a write in doubt | Find the slots of an action, without the stored result, and end a write with a `settlement`: whether it happened, why, and the id of the effect. It can store no result, since an agent would take that for the answer of the tool. Nothing else |
| `assess`, `admin` | | Nothing yet |

The first key has `ingest` and `read`. Give each agent a key with `ingest` only. A key with `ingest` cannot settle a write or say that a person confirmed it, and a key with `settle` cannot claim a write or end one in any other way. So never give an agent a key with `settle`: then its word would count as that of a person. There is no command yet that revokes a key: see below.

## Connect an agent

Save this as `try_service.py`. It needs no extra: the client uses the standard library.

```python
import os

from plotarmor.client import Client, EventSender, HttpActionStore
from plotarmor.interfaces import ToolTimeout
from plotarmor.runtime import Armor, SqliteEventStore

client = Client(os.environ["PLOTARMOR_URL"], os.environ["PLOTARMOR_KEY"])
events = EventSender(SqliteEventStore("events.db"), client)
armor = Armor(
    "refund-agent",
    "1",
    mode="guard",
    organization=client.org_id,
    project=client.project_id,
    actions=HttpActionStore(client),
    events=events,
)
refunds = []


def find_refunds(identity):
    return [refund for refund in refunds if refund["order_id"] == identity["order_id"]]


@armor.tool(
    side_effect="irreversible",
    identity_fields="order_id",
    content_fields="amount",
    effect_id_field="refund_id",
    timeout_ms=1000,
    read_back=find_refunds,
)
def create_refund(order_id, amount):
    refunds.append({"refund_id": f"refund-{len(refunds) + 1}", "order_id": order_id, "amount": amount})
    if len(refunds) == 1:
        raise ToolTimeout("no response")  # the refund was made, and its answer got lost
    return refunds[-1]


with armor.run(task_id="ticket-1"):
    for number in (1, 2):
        try:
            print("try", number, "gets", create_refund(order_id="order-1", amount=50))
        except ToolTimeout as error:
            print("try", number, "gets", error)
print(len(refunds), "refund")
print("all events are at the service:", events.close())
```

```sh
PLOTARMOR_URL=http://127.0.0.1:8080 PLOTARMOR_KEY=pa_... .venv/bin/python try_service.py
```

It prints:

```text
try 1 gets no response
try 2 gets {'refund_id': 'refund-1', 'order_id': 'order-1', 'amount': 50}
1 refund
all events are at the service: True
```

Run it again, also on another machine with the same key, and both tries get the first answer: the service still knows the refund of `ticket-1`. [shield.md](shield.md) says what to declare for a tool, and what to do when the Shield refuses.

The sender measures each request in UTF-8 bytes. If the service refuses a batch as too large, the sender tries a smaller batch. A single event that is too large stays in the local file.

**Upgrade the service first, then the clients.** The service refuses a record with a field that it does not know. Since 29 December 2026 a client writes `seen` into an `effects_read` event.

`EventSender.close()` is the explicit ingest boundary. It sends `complete: false` on ordinary batches, then sends `complete: true` after every event of every ended run is delivered, including a final empty marker when needed. The service does not treat `RunEnded` as the end of ingest, because a later `EffectsRead` event is valid. A batch that has `complete: false` is incomplete and keeps its passport open. A legacy client may omit `complete`; the service then uses the server arrival quiet period for compatibility.

`events.flush()` and `events.close()` return `False` after a timeout or if the sender loses any events. Check `events.unsent_runs` and `events.lost`. After you repair the problem, use `send_run` on a new sender with the same local file. The service ignores duplicates.

This lists the runs of the project:

```sh
curl --header "Authorization: Bearer $PLOTARMOR_KEY" http://127.0.0.1:8080/v1/passports
```

### How long the agent waits

| What | Longest wait | Then |
|---|---|---|
| A call to the service before or after a write | `Client(timeout=1.5)` seconds, and never more than `Armor(store_timeout=2.0)` | The tool's `on_shield_failure` applies: `refuse` (the default) or `allow`. While an earlier call is overdue, later ones do not wait at all |
| An event | The local file only | Events are sent in the background, in batches. If the service is down they stay in the file and are sent later |
| The service is down | No wait: the connection is refused | The same as in the first row. After `refuse`, start the task again when the service is back |

A guarded write takes 8 to 12 ms with the service (p95 10 to 21 ms), where the budget is 40 ms at p95. These are two runs of 500 writes on an Apple M5 Pro that other work shared, with the service and Postgres on the same machine and Postgres in Docker, by `python -m tests.measure_service_overhead`. The tool returns at once, so the time is that of PlotArmor: one call to the service before the write and one after it. Add two round trips on your network. Docker on macOS does not flush each commit to the drive as a server does, so expect some milliseconds more there.

## Watch it

`docker compose logs api` shows one JSON line for each request, with its organization, project, key id, route, status and time. The answer to the client has the same `request_id` in the header `X-Request-Id`. [observability.md](observability.md) has the fields, and how to send trace spans and metrics to a collector of OpenTelemetry.

## Back it up

The database is the memory of every write. **If it is lost, a repeated write is a new write.** Never remove the volume `plotarmor_data`.

```sh
docker compose exec -T db pg_dump --username=postgres --format=custom plotarmor > plotarmor.dump
```

To restore, stop the agents and the service, load the dump, and start again:

```sh
docker compose stop api
docker compose exec -T db pg_restore --username=postgres --dbname=plotarmor --clean --if-exists < plotarmor.dump
docker compose start api
```

Writes that were made after the backup are unknown to it. Check them by hand in the target system before the agents go on. Keep the clock of the database server slewed, not stepped: a clock that jumps forward can take a running write for lost.

An upgrade runs the new migrations at `docker compose up`. **Warning: make a backup first before `python -m plotarmor.service migrate --to N`; the way back deletes data from later migrations.** `python -m plotarmor.service migrate --to N` goes back to version N, and drops what the later migrations made, with the data in it.

## What it does not do yet

- **No worker.** A passport becomes final when someone asks for the run, or lists the runs, and the run is over. Nothing is deleted after its retention time ([storage.md](storage.md) has the times).
- **Stored assessments and certificates.** `assess` keys may POST an assessment with its stored ToolCert, ChaosBench, Stability, Receipts and economics records. `read` keys may list and read each part. Certificates can be stored, read and verified against project keys and revocations. Production runs stay stored events; the drift address compares them with a stored certificate. These addresses read stored evidence. They never run a customer agent or tool.
- **Revocation.** `python -m plotarmor.service revoke-key ...` and `revoke-certificate ...` take a key or certificate back with a reason. The same changes are available at `/v1/key:revoke`, `/v1/keys/{id}:revoke` and `/v1/certificates/{id}:revoke` for `admin` keys.

A certificate withdrawal applies to every verification that starts after the withdrawal is stored. A verification already in progress may still return its earlier answer.

- **A run is judged without the owner's prices and claim types.** Cost and the statements of the final message are `not_assessed`, so the verdict of a run is not a PASS.
- **Keys are made on the command line only.** There is no API address to make a key. Use `revoke-key` to revoke one. The service records key creation and revocation in its append-only audit table.
- **No command settles a write in doubt here.** `plotarmor settle` works on a local file. With a key that has the scope `settle`, it takes a few lines of Python. The action key and the slot are in the `shield_decision` event of the run:

  ```py
  store = HttpActionStore(Client(url, key_of_ana))
  settle(store, "acme", "support", action_key, 1, happened=True, person="Ana", reason="in the dashboard")
  ```

  The name must be the label of the key, so make one key for each person: `create-key ... --scopes settle --label Ana`. Another name is refused.
- **Events that were not sent when an agent's process died** stay in its local file. `EventSender.send_run` sends them, and nothing calls it by itself. A client that closes normally sends an explicit final ingest boundary; an older client without that field uses the quiet-period fallback.
- **No TLS, no rate limits, and one database.** The service does not host the web app.

## Checking it

```sh
.venv/bin/python -m unittest discover -s tests -p "test_storage*.py"       # the stores, about 20 seconds
.venv/bin/python -m unittest discover -s tests -p "test_service*.py"       # the service, about a minute
PLOTARMOR_TEST_COMPOSE=1 .venv/bin/python -m unittest tests.test_service_compose
```

The first two start Postgres in one Docker container on a free port and remove it at the end. With `PLOTARMOR_TEST_POSTGRES` set to the address of a superuser on an empty server, they use that one. The third builds the image and runs the first step of this page.
