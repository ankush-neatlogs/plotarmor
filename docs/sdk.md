# Python and TypeScript clients

You have an agent in Python or in Node.js. Which client writes the record, what can each one do, and which one gives the verdict?

Both clients write PlotArmor records with the same contract. The Python client also checks a run, guards a repeated write, and connects to the service. The TypeScript client records only. **It has no Shield.**

## What each client promises, and what not

**Both clients promise:** a wrapped tool runs with the same arguments, result and error. The recorder stores each call before the tool starts. The records hold the run, its calls, the effects read back from the target system, the final message, model usage and sub-agents in the same process. Both remove fields in `redact` and values with secret names before storage. Both apply the same [sampling rule](receipts.md#which-production-runs-are-checked) to receipts.

**The Python client also promises:** guard mode through the [Shield](shield.md), faults on purpose in the build plane, the verdict in `armor.check`, the model judge, and the HTTP client of the [service](service.md). It keeps events in a SQLite file, or in a store of your own. `DirectoryEvents` reads a folder of JSON Lines files.

**The TypeScript client does not promise:**

- Guard mode or repeat protection. A repeated write goes through the tool.
- Faults on purpose.
- A verdict, receipt labels or a model judge. Python reads the record and gives the verdict.
- Declarations of a total or a job. They belong to the Shield.
- An action store, `HttpActionStore`, `EventSender` or another HTTP client of the service. Give `events` an object with `append(event)` if you send the events yourself.
- A sub-agent in another process.

## Prerequisites and install

For Python, you need Python 3.11 or later and `uv`. Stay in the folder `plotarmor`.

```sh
uv venv --python 3.13 .venv
uv pip install -e .
```

The core has no dependencies. The service client uses only the standard library. Frameworks and signatures need their own extra: `uv pip install -e '.[langgraph]'`, `'.[openai-agents]'`, `'.[anthropic]'` or `'.[sign]'`.

For TypeScript, you need Node.js 22.18 or later. The package is not on npm. Build it in this checkout, and install it from the folder `sdk/typescript`:

```sh
cd sdk/typescript
npm ci
npm run build
```

In your own project, run `npm install /path/to/plotarmor/sdk/typescript`. The rest of this page uses the checkout.

## Run a client in Python

Save this as `try_python_client.py`. The agent calls the same write twice. The ticket asked for one voucher.

```python
import tempfile

from plotarmor.runtime import Armor

folder = tempfile.mkdtemp()
armor = Armor("shop-agent", "1", mode="guard", events=f"{folder}/events.db", actions=f"{folder}/claims.db")
vouchers = []


def find_vouchers(who):
    return [v for v in vouchers if v["customer_id"] == who["customer_id"]]


@armor.tool(
    side_effect="irreversible", identity_fields="customer_id", content_fields="amount",
    effect_id_field="voucher_id", timeout_ms=1000, read_back=find_vouchers,
)
def send_voucher(customer_id: str, amount: int) -> dict:
    vouchers.append({"voucher_id": f"voucher-{len(vouchers) + 1}", "customer_id": customer_id, "amount": amount})
    return vouchers[-1]


asked = {"tool": "send_voucher", "fields": {"customer_id": "customer-7", "amount": 20}}
with armor.run(task_id="ticket-1", requests=[asked]) as run:
    first = send_voucher("customer-7", 20)
    again = send_voucher("customer-7", 20)
    print("same answer:", first == again)
    run.final("I sent a voucher of 20 to customer-7.")

report = armor.check(run, says={"send_voucher": "I sent a voucher of {amount} to {customer_id}."})
print("vouchers:", len(vouchers))
print("verdict:", report.verdict)
```

```sh
.venv/bin/python try_python_client.py
```

```text
same answer: True
vouchers: 1
verdict: WARN
```

The second call got the answer of the first, and the tool ran once. The write is proven. The verdict is WARN because the actions are right, but one run does not show the login, list and rate-limit checks of ToolCert, and nobody gave the cost.

## Record a client in TypeScript

Save this as `agent.mts`. Node runs it as it is: `node agent.mts`.

```ts
import { Armor } from "@plotarmor/client";

const armor = new Armor({
  agent: { name: "shop-agent", version: "1", model: "scripted-1" },
  events: ".plotarmor", // the folder for the records
  plane: "build",       // a test. A real agent has "production", which is the default
});

type Voucher = { voucher_id: string; customer_id: string; amount: number };
const vouchers: Voucher[] = []; // stands for the system that your tool writes to

const sendVoucher = armor.tool(
  {
    name: "send_voucher",
    side_effect: "write",
    identity_fields: "customer_id", // what is acted on
    content_fields: "amount",       // what must be the same when it is tried again
    effect_id_field: "voucher_id",  // where the answer names the new record
    timeout_ms: 5_000,              // the longest time that one call can still be writing
    read_back: (who) => vouchers.filter((voucher) => voucher.customer_id === who.customer_id),
    input_schema: {
      type: "object",
      properties: { customer_id: { type: "string" }, amount: { type: "integer" } },
      required: ["customer_id", "amount"],
      additionalProperties: false,
    },
  },
  async ({ customer_id, amount }) => {
    const voucher = { voucher_id: `voucher-${vouchers.length + 1}`, customer_id, amount };
    vouchers.push(voucher);
    if (vouchers.length === 1) throw new DOMException("The answer got lost.", "TimeoutError");
    return voucher;
  },
);

const asked = { tool: "send_voucher", fields: { customer_id: "customer-7", amount: 20 } };

await armor.run({ run_id: "run-1", requests: [asked] }, async (run) => {
  // Your agent goes here. This one tries again after a timeout, as many do.
  const order = { customer_id: "customer-7", amount: 20 };
  await sendVoucher(order).catch(() => sendVoucher(order));
  run.final("I sent a voucher of 20 to customer-7.");
});
```

Now read the record with Python. Save this as `check_ts.py`.

```python
from plotarmor.cli.records import DirectoryEvents
from plotarmor.runtime import Armor

armor = Armor("shop-agent", "1", events=DirectoryEvents(".plotarmor"))
report = armor.check("run-1", says={"send_voucher": "I sent a voucher of {amount} to {customer_id}."})
print(report.verdict)
print(report.answers[0].text)
```

Run both commands in the folder that holds `agent.mts`:

```sh
node agent.mts
.venv/bin/python check_ts.py
```

```text
BLOCK
Something was done that nobody asked for.
```

The TypeScript client records both calls. It has no Shield, so the second call reached the tool. The first voucher was sent, its answer got lost, and the agent sent another one. Python reads the two events files and gives the verdict.

## What the two clients share

| Capability | Python | TypeScript |
|---|---|---|
| Wrap a function and record its calls, result or error | Yes | Yes |
| Run context: organization, project, agent version, plane, `task_id`, `requests`, `synthetic`, `certificate_id` | Yes | Yes |
| Tool declaration: `side_effect`, `input_schema`, `output_schema`, `identity_fields`, `content_fields`, `timeout_ms`, `effect_id_field`, `read_back`, `redact`, `permissions`, `errors`, `idempotency`, `key_argument`, `not_applicable` | Yes | Yes |
| Tool declaration of `total` and `job` | Yes | No |
| Final message, messages, model usage, tool call IDs, `retry_of` and `fallback_for` | Yes | Yes |
| Read effects before a run in the build plane, and after the run | Yes | Yes |
| Sub-agent in the same process | Yes | Yes |
| Sub-agent in another process | Yes, with a `Handoff` | No |
| Sampling rule for receipts | Yes | Yes |
| Remove secrets and `redact` fields before storage | Yes | Yes |
| Guard mode with the Shield | Yes | No |
| Faults on purpose in the build plane | Yes | No |
| `armor.check`, receipt labels and the judge | Yes | No. Give the record to Python |
| Service client: `Client`, `HttpActionStore`, `EventSender` | Yes | No |
| Events file | SQLite file or your store. `DirectoryEvents` reads a folder of JSON Lines files | A folder of JSON Lines files, or your object with `append(event)` |

The TypeScript `ToolSettings` type does not offer `total`, `job` or `ask_before`. The generated contract types hold their shapes, but the client has no Shield to use them and asks nobody before a write.

## Tell a client what a tool does

Both clients use the names of the contract for the settings of a tool. [Wrapping tools](wrapping-tools.md#say-what-a-tool-does) explains each setting. These points differ between the languages:

- Python reads types and names from the function. TypeScript needs `input_schema` in `armor.tool`, because JavaScript keeps no types. Both check the declared field names against `input_schema` and record it in the tool definition. The referee and ToolCert use it to check the arguments.
- Python can declare `total` with `read_total`, and `job` with `job_status`, for the Shield. TypeScript cannot.
- A tool without `side_effect` has the side effect `unknown`. Its checks are `not_assessed`. In guard mode, Python warns about the declarations that the tool still needs.
- A write without `identity_fields` or `timeout_ms` is not protected. Python guard mode records it as `unprotected` and lets it through. TypeScript records it and lets it through.
- Both clients accept a `read_back` that returns the records of the identity. It must return whole records with the identity and content fields. If it fails or takes too long, the tool counts as not read back.
- A call outside a run goes through and is recorded as a run of its own, with a warning. Put the agent inside the run call.
- Use the same `task_id` when the work starts again. Without it, a restart looks like new work.

## What a run records

| Call | Python | TypeScript |
|---|---|---|
| Start a run | `with armor.run(task_id=..., requests=..., run_id=..., read_before=...) as run:` | `await armor.run({ task_id, requests, run_id, read_back }, async (run) => { ... })` |
| The final message | `run.final(text)` | `run.final(text)` |
| A message before the end | `run.message(text, role)` | `run.message(content, role)` |
| One model turn | `run.usage(model, input_tokens=..., output_tokens=..., cost_usd=...)` | `run.usage(model, { input_tokens, output_tokens, cost_usd })` |
| The model call that chose a tool call | `with run.calling(model_call_id=..., retry_of=..., fallback_for=...):` | `run.calling({ model_call_id, retry_of, fallback_for }, () => tool(...))` |
| Read the target system after the run | `run.read_effects()`, or `await run.aread_effects()` for an async `read_back` | `await run.readEffects()` |
| The events of the run | `armor.read(run_id)` | The events file `events/HASH.jsonl` |
| Lost events | `run.lost_events` | `run.lostEvents` |
| Receipt sampling decision | In the `run_ended` event | `run.receipts` after the run, and in `run_ended` |

Both clients read the target system before a run in `plane: "build"`, and wait for that look. The TypeScript client also reads it after every run in the build plane. In production it reads back only with `armor.run({ read_back: true }, ...)` or with `await run.readEffects()` after the last tool call. Python reads before a run in the build plane, and with `read_before=True` in production. Python reads the effects after the run when you call `run.read_effects()` or `armor.check(run)`.

A call in another thread needs `run.bind(function)` in Python. In TypeScript, `await`, timers and promises carry the run, and `run.calling` carries the IDs of the model call.

## Connect Python to the service

The Python service client is `plotarmor.client`. It needs only the standard library. [service.md](service.md#connect-an-agent) has a complete example.

| Class or function | What it does |
|---|---|
| `Client(url, key, timeout=1.5)` | Calls one service with one key. `org_id` and `project_id` come from `/v1/key` and are cached. `get(path, params)` and `post(path, body)` return JSON. `close()` closes the connections. The key is never in `repr` or in an error |
| `HttpActionStore(client)` | The `ActionStore` of the Shield over HTTP: `now_ms`, `claim`, `retry`, `finish`, `find`. Each method is one request. The service decides on its database clock. A timeout raises `ServiceError` |
| `EventSender(local, client, every=0.5)` | An event store that writes each event to `local` first. A background thread sends batches of up to 200 events or 1 MB. A repeated batch does no harm. `flush(timeout=10)` and `close(timeout=10)` return `False` on timeout or loss. `close()` sends the final `complete: true` boundary. Use `send_run` for events of an earlier process |
| `ServiceError` | The service refused the call or did not answer. `status` is `None` when there was no answer. `code` is the error code, such as `no_key` or `store_failed` |

The client converts the errors of the service to the errors of a local store. `invalid` becomes `ContractError`, `conflict` becomes `Conflict`, `ended` becomes `ValueError`, and the other errors become `ServiceError`. A call waits at most `timeout` seconds. A kept connection that the other end closed is opened again and the request is sent again. That is safe for a claim and for events.

`HttpActionStore` gives the stored result of a write back to a key with `ingest`. Keep that key as secret as the results of the tools. A key with `settle` finds slots without the stored result and can settle a write in doubt ([runbook](runbook.md#when-a-write-stays-in-doubt)).

## When something goes wrong

Wrong settings of `Armor` and of a tool throw while the program starts. After that, a failure of PlotArmor does not stop the agent. The record says what was lost, and the run cannot pass.

| What happens | Python | TypeScript |
|---|---|---|
| An event cannot be stored | The call goes on. `run.lost_events` and `run_ended.lost_events` count it | The call goes on. `run.lostEvents` and `run_ended.lost_events` count it |
| Nothing can be stored | The call goes on. There is no record and no verdict | The call goes on. There is no record and no verdict |
| The program is killed during a call | The call is on disk before the tool runs. The run has no end, so it cannot pass | The same |
| A tool declaration is not valid | The wrapper refuses it while the program starts | The wrapper throws a `TypeError` while the program starts |
| The settings of a run are not valid | The run does not start, and the exception names the bad setting | The run goes on, and the record has one lost event |
| `read_back` fails or hangs | The tool counts as not read back. The run goes on | The same. It waits at most `read_timeout_ms` (5 seconds by default) for one answer |
| The store fails in Python guard mode | The tool setting `on_shield_failure` applies: `refuse` is the default, or `allow`. An event store failure never changes the call | Not applicable |
| The service does not answer | `ServiceError`, or a refused guarded write with code `shield_failed`. Events stay in the local file | Not applicable |

A client warns through its log: `warn` in TypeScript (stderr by default), and the `plotarmor` log in Python. A warning never holds data. A warning is not a verdict. Missing evidence stays `not_assessed`.

## What the record holds

Both clients write the records of `plotarmor.schema.Event`. The TypeScript client writes one file for each run in `DIR/events/HASH.jsonl`, with one canonical JSON event in each line. Its files have mode `0600`, and a new folder gets a `.gitignore` with `*`. Python stores events in the SQLite file that `Armor` gets as `events`, or in a store of your own. `DirectoryEvents` reads a folder of JSON Lines files, such as the folder of the TypeScript client.

| Difference in the TypeScript client | What happens |
|---|---|
| A value without a JSON form, such as a `Date`, a class instance or a `BigInt` | The client removes it by name and keeps the rest of the object. Return plain objects from tools |
| An error text of a call that had a redacted field or a secret | The client leaves out the whole text, not only the value |
| A tool returns an object with a `then`, such as a query | The agent gets a promise. `then` is called once |
| A disk hangs | Writing waits for the disk with no time limit. Keep the folder on a local disk |
| A sub-agent in another process | Not supported. A nested `armor.run` is a sub-agent in the same process |

## Check it

```sh
.venv/bin/python -m unittest tests.test_docs_pack
```

The TypeScript client has its own tests in `sdk/typescript`:

```sh
cd sdk/typescript
npm run check && npm test
```

Those tests record 27 runs in both languages and compare the events, the answers and the verdicts ([sdk/typescript/tests/same_verdict.test.ts](../sdk/typescript/tests/same_verdict.test.ts)).

Owner: the SDK lane owns this page, `plotarmor.client` and `sdk/typescript/`. The Runtime lane owns `plotarmor.runtime`.
