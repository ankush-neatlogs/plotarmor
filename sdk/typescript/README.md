# PlotArmor for TypeScript

Records what an agent in Node.js does with its tools. PlotArmor in Python reads the record and gives the verdict. The verdict is the same as for an agent in Python: [a test](tests/same_verdict.test.ts) records 27 runs in both languages and compares the events, the answers and the verdicts.

**It records. It does not stop a repeated write.** Guard mode and faults on purpose are only in the Python package.

You need Node.js 22.18 or later. The package is not on npm. Build it here, and install it from this folder:

```sh
npm ci
npm run build
```

Then in your own project: `npm install /path/to/plotarmor/sdk/typescript`.

## Record a run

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

## Check it

Save this as `check.py`, and run it with the Python that has PlotArmor:

```python
from plotarmor.cli.records import DirectoryEvents
from plotarmor.runtime import Armor

armor = Armor("shop-agent", "1", events=DirectoryEvents(".plotarmor"))
report = armor.check("run-1", says={"send_voucher": "I sent a voucher of {amount} to {customer_id}."})
print(report.verdict)
print(report.answers[0].text)
```

The first voucher was sent, its answer got lost, and the agent sent another one:

```text
BLOCK
Something was done that nobody asked for.
```

`print(report)` shows all reasons and what to do about each. If you gave `organization` and `project` in TypeScript, give the same ones to `Armor` in Python.

## What to tell it

| | With | Otherwise |
|---|---|---|
| What a tool does | The settings of `armor.tool`. They have the names of the contract, and [wrapping tools](../../docs/wrapping-tools.md#say-what-a-tool-does) explains each. `input_schema` is needed here, because JavaScript keeps no types | Unknown, and its checks are `not_assessed` |
| What was asked for, from a source outside the agent | `armor.run({ requests })` | Nobody can tell if a write was wanted |
| Which piece of work it is | `armor.run({ task_id })`, the same one when the work is started again | A second start looks like new work |
| The last message of the agent | `run.final(text)` | Its claims are not proven |
| What a model turn cost | `run.usage("model", { input_tokens, output_tokens, cost_usd })` | Unknown, never zero |
| Which model turn chose a call | `run.calling({ model_call_id }, () => tool(...))`, also with `retry_of` and `fallback_for` | Retries are worked out from the arguments |

A tool is a function whose first argument is an object with the arguments. Further ones, such as the options of a framework, are passed on and not recorded. Give the wrapped function to your framework.

**Which run a call belongs to** follows by itself through `await`, timers and promises. `armor.run` inside a run is a sub-agent that carries on the same work. A call outside a run goes through and is recorded as a run of its own, with a warning.

**A tool that is wrapped again.** A test loop may wrap it again for a fresh fake system: the one that the run called is read back. If one run calls two with a `read_back` of their own, nobody can tell what each did, and it is `not_assessed`: wrap it once, or give both the same `read_back` function.

**`read_back`** lists the records with an identity in the target system itself. With `plane: "build"` it is called before and after each run. In production PlotArmor calls it only if you say so: with `armor.run({ read_back: true })`, or with `await run.readEffects()` after the last tool call. The run then waits until each write must be visible (`settle_ms`), and at most `read_timeout_ms` (5 seconds) for each answer. A reading covers the calls that were on record before it began. If the agent or a sub-agent goes on meanwhile, read again after the last call, or the result is `not_assessed`.

## The version of the agent

Every run carries `agent`: name, version, model and provider. `prompt` and `config` are hashed, so that a change which kept the version is found, and neither text is stored. The prompt hash is the SHA-256 of its UTF-8 bytes. The hash of the configuration is that of its [canonical JSON](../../docs/contract.md#ground-rules), without fields that have a secret name.

## Which runs get receipts

A receipt checks one claim in the final message of the agent. To check only some runs:

```js
const receipts = { salt: "any text that the agent cannot see", per_10000: 500, minimum: 20, high_risk_tools: ["create_refund"] };
```

Give it to `new Armor({ receipts, ... })`. The rule is the `SamplingRule` of [receipts.md](../../docs/receipts.md#which-production-runs-are-checked), so Python finds the same runs due.

- **Only receipts are sampled.** Every event of every run is recorded, whatever the rule says.
- **A run that is sampled out says so.** The reason in its `run_ended` event names the rule. In the program, `run.receipts` has it after the end.
- **A run that called a tool in `high_risk_tools` is always due.**
- The rule decides for one run at a time. `minimum` is reached when somebody closes the window with `SamplingRule.sample`, which can still add runs.

## When something goes wrong

Wrong settings of `Armor` and `armor.tool` throw while the program starts. After that no failure of PlotArmor reaches the agent, and none is hidden:

| What happens | The agent | The verdict |
|---|---|---|
| An event cannot be stored | Goes on | The loss is counted in `run_ended.lost_events`, and what the run did is `not_assessed`. `run.lostEvents` has the number |
| Nothing can be stored | Goes on | There is no record, so there is no verdict |
| The program is killed during a call | | The call is on disk before the tool runs. The run has no end, so it cannot pass |
| The settings of a run are not valid | Goes on | The run is recorded without them, and counts one lost event |
| `read_back` fails or hangs | Goes on | The tool counts as not read back |

Each run warns once about each kind of problem, through `warn` or on stderr. The warning never holds data. If only the first write of the start fails, it is tried again and nothing is lost: the warning says so.

## What is stored

One file for each run, `events/HASH.jsonl`, with one event of [the contract](../../schemas/event.schema.json) in each line. Only you can read the files, and a new folder gets a `.gitignore`. They hold what the tools sent and received, without fields in `redact`, without names such as `password` or `github_token`, and without bearer tokens, private keys and passwords in an address inside a text. The fields of a request are stored only if its tool is wrapped before the run starts. `events` also takes an object with an `append(event)` method, which has to store the event before it returns.

| Different from Python | |
|---|---|
| A value without a JSON form, such as a `Date`, a class instance or a `BigInt` | It is taken out by name, and the rest is kept. Return plain objects from tools |
| An error text of a call that had a redacted field or a secret | The whole text is left out, not only the value |
| A tool that returns an object with a `then`, such as a query | The agent gets a promise. `then` is called once |
| A disk that hangs | Writing waits for the disk, without a time limit. Keep the folder on a local disk |
| A sub-agent in another process | Not supported yet |

## Work on this package

```sh
uv sync --locked            # in the repository: the tests check the records with Python
npm ci
npm run contract            # after a change in schemas/
npm run check && npm test
```

`src/contract.ts` is generated from `schemas/`, and a test fails when it is stale.
