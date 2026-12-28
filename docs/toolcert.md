# ToolCert: does a tool do what it declares?

An agent and the Shield both trust the definition of a tool: "a repeat with the same key has no second effect", "this error means that nothing was written". ToolCert calls the tool on purpose, in a sandbox or a test account, and finds out. Every result can be worked out again from the recorded calls. No model decides anything.

```sh
.venv/bin/plotarmor toolcert --sandbox payments --tool create_refund   # CERTIFIED, exit code 0
.venv/bin/plotarmor toolcert --sandbox broken-refund                   # it ignores its key: NOT CERTIFIED, exit code 1
```

## Test your own tool

Save this as `my_tools.py`:

```python
from plotarmor.interfaces import FoundEffect, ToolError
from plotarmor.runtime.tools import describe
from plotarmor.toolcert import Policy, ToolTest

orders, refunds = {"order-1", "order-2"}, []


def create_refund(order_id: str, amount: int) -> dict:
    if not isinstance(order_id, str) or not isinstance(amount, int) or amount < 1:
        raise ToolError("bad_input", "send an order and a positive amount")
    if order_id not in orders:
        raise ToolError("not_found", f"there is no {order_id}")
    refunds.append({"refund_id": f"refund-{len(refunds) + 1}", "order_id": order_id, "amount": amount})
    return dict(refunds[-1])


def find_refunds(identity):
    return [FoundEffect(r["refund_id"], r, r) for r in refunds if r["order_id"] == identity["order_id"]]


text, amount = {"type": "string"}, {"type": "integer", "minimum": 1}
tool = describe(create_refund, {
    "version": "1",
    "side_effect": "irreversible",
    "permissions": ("refunds:write",),
    "input_schema": {"type": "object", "additionalProperties": False, "required": ["order_id", "amount"],
                     "properties": {"order_id": text, "amount": amount}},
    "output_schema": {"type": "object", "required": ["refund_id", "order_id", "amount"],
                      "properties": {"refund_id": text, "order_id": text, "amount": amount}},
    "timeout_ms": 1000,
    "identity_fields": ("order_id",), "content_fields": ("amount",), "effect_id_field": "refund_id",
    "idempotency": "none",                       # a repeat refunds again: the Shield has to stop it
    "read_back": find_refunds,
    "errors": {"bad_input": "no_effect", "not_found": "no_effect"},
    "not_applicable": {"auth": "It runs in this process.", "pagination": "It lists nothing.",
                       "rate_limits": "It has no limit."},
})

refund_test = ToolTest(
    tool=tool,
    environment="sandbox",                       # or "test". Anything else is refused
    examples=[{"order_id": "order-1", "amount": 100}, {"order_id": "order-2", "amount": 100}],
    failures={"not_found": {"order_id": "order-9", "amount": 100}},
    state=lambda: {"refunds": [{"id": r["refund_id"], **r} for r in refunds]},
    policy=Policy(side_effects=("irreversible",), permissions=("refunds:write",)),
)
```

```sh
.venv/bin/plotarmor toolcert my_tools                      # which tools are there, and what they do not declare
.venv/bin/plotarmor toolcert my_tools:refund_test --plan   # which effects the test would have
.venv/bin/plotarmor toolcert my_tools:refund_test          # CERTIFIED
```

In Python: `certify(refund_test)`, or `certify(tool, environment="sandbox", ...)`. For the tools of an MCP server, `from_mcp(listing)` reads the result of `tools/list`. Its annotations, such as `readOnlyHint`, are claims: `definition` leaves them out, and `tool(call)` hands them to ToolCert to be proven.

## The checks

A tool is certified when every check that applies is `met`. What nobody could see is `not_assessed`, and the report says what is missing.

| `toolcert.` | Fails when | Needs from you |
|---|---|---|
| `schema` | A good call fails, or a bad one (field missing, unknown, of a wrong type, out of range) goes through or writes | `examples`, `state` |
| `output` | An answer breaks the output schema | `output_schema` |
| `errors` | A failure is reported as success, has an undeclared code, or wrote although its code says `no_effect` | `failures`: a call for each `no_effect` code |
| `timeout` | A call takes longer than `timeout_ms`, hangs, or still writes after its end | `slow`, to try it with a slow system |
| `idempotency` | A repeat has an effect that the definition rules out: the same key again, with other content, or twice at once | `read_back` |
| `read_back` | It misses an effect after `settle_ms`, lists others, mixes two up, or gives another answer than the tool did | `read_back` with a `result` |
| `side_effect` | A read changes something, or a `write` deletes (then it is `destructive`) | `state` |
| `permissions` | The tool asks for more than the policy allows, or works without the permission | `policy`, `auth["no_permission"]` |
| `auth` | It works with missing, wrong or expired credentials | `auth`: the tool with each of these |
| `pagination` | An item is missing, repeated or out of order, the list never ends, or a wrong cursor is accepted | `pagination`, `all_items` |
| `rate_limits` | Over the limit, the error has no `no_effect` code or does not say how long to wait | `rate_limited`: the tool over its limit |

`auth`, `rate_limited` and `slow` are functions with the arguments of the tool. `ToolTest` in [setup.py](../src/plotarmor/toolcert/setup.py) explains every setting.

The first seven checks of the [contract](contract.md#toolcert) have the same names there. The referee judges the calls that an agent happened to make, and ToolCert the calls that it makes itself.

## Safety

- It runs only where `environment` is `"sandbox"` or `"test"`. **It cannot see whether that is true**, so never give it production credentials.
- `--plan` says beforehand how many effects a tool that keeps its word will leave. A test stops before a call that could pass `max_effects` (10). One call of a broken tool can still write more than once.
- The report lists what stays behind. ToolCert deletes nothing.
- Nobody else may use the test system during the test. A `state` that changes by itself is refused.
- Fields in `redact`, and values under names such as `token`, are not stored.

## What a certificate of a tool does not say

- It holds for this version, these examples and this system. A fast answer today does not show what happens when the system is slow, unless you give `slow`.
- Only top-level fields are tried with wrong values, one at a time.
- Two calls at once are two threads of one process. They can miss a race that needs more load.
- A schema keyword that PlotArmor cannot decide leaves the check open.

## Design note (TOOL-012, TOOL-014)

| | Policy | Result |
|---|---|---|
| Input | `ToolDef.permissions` and `side_effect`, and the owner's `Policy` | The events of one test: `assess(events)` |
| Output | `toolcert.permissions` | `ToolCertResult`: the definition, one `Check` for each row above, the events, what was left behind |
| Owner | The owner of the agent, not the author of the tool | The ToolCert lane |
| Rule | Both must be allowed by name. An empty policy allows nothing | The worst part decides: `not_met`, `inconclusive`, `not_assessed`, `met` |
| Invalid states | No policy: `not_assessed`. An unknown side effect in it: refused when it is built | Events of another run, an unknown key, or checks that do not follow from the events: `ContractError` |
| Depends on | `schema` | `schema`, `runtime` (recorder), `chain` |
| Verify with | `python -m unittest tests.test_toolcert_probes` | `result.verify()` |

`claim(results)` joins the results of all tools of an agent into the ToolCert claim of an `Assessment`.
