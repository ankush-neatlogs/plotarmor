# ToolCert: does a tool do what it declares?

An agent and the [Shield](shield.md) both trust the definition of a tool: "a repeat with the same key has no second effect", "this error means that nothing was written". ToolCert calls the tool on purpose, in a sandbox or a test account, and finds out. No model decides anything.

## What it promises, and what not

**It promises:** `CERTIFIED` means that every check that applies was made and met, in recorded calls to this version of the tool. Every result can be worked out again from these calls. A check without evidence is `open`, and the tool is then not certified.

**It does not promise:**

- Anything about another version, other examples or another system, or more than it [tried](#what-a-certificate-of-a-tool-does-not-say).
- That a repeat is harmless. A tool that declares `idempotency: none` is certified although a repeat writes again. The Shield then has to stop it.
- That a tool remembers its keys for long. ToolCert repeats a key soon after its first use, and not after newer ones. A tool that remembers only its last key can be certified today. So can one that returns a decimal such as `5.0` where the schema asks for a whole number. The card TOOL-016 has the repair.

## Prerequisites

- Get a checkout with `git clone https://github.com/ankush-neatlogs/plotarmor`. No account is needed. Use macOS or Linux with [`uv`](https://docs.astral.sh/uv/). Python 3.11 or later works.
- Stay in the folder `plotarmor`. All commands start there.
- For your own tool: a sandbox or a test account that nobody else uses during the test. Never give it production credentials.
- The examples need no key, account, network or model.

```sh
uv venv --python 3.13 .venv
uv pip install -e .
```

## Try it

This tests the refund tool of a fake payment system:

```sh
.venv/bin/plotarmor toolcert --sandbox payments --tool create_refund
```

```text
ToolCert will call create_refund about 20 times in the sandbox.
If the tool does what it declares, 4 effects will stay there:
  - the example call: 1
  - the same call with a new key: 1
  - a call with only the required fields: 1
  - one new call, sent twice at once: 1
A tool with a defect can write more than one effect in a call. The test starts no call after 10 effects.

create_refund, version 1: CERTIFIED

  ok   Input           7 valid calls worked, and 9 wrong calls were refused without an effect.
  ok   Output          All 7 answers had the declared form.
  ok   Errors          Good calls failed only with declared codes, and no code that is declared to have no
                       effect had one.
  ok   Time limit      The slowest of 20 calls took less than 1 ms. It declares 1000 ms. Nothing was written
                       later. The system was never slow: no `slow` hook was given.
  ok   Repeats         The same key never had a second effect: not again, not with other content, and not
                       twice at once.
  ok   Read-back       read_back lists each effect once, with the values of its call and the answer for a
                       repeat.
  ok   Side effect     It writes, as declared (irreversible).
  ok   Permissions     The policy allows what it asks for: irreversible, payments:write. Whether the system
                       enforces this was not tried.
  n/a  Credentials     The in-memory pack has no credentials.
  n/a  Pages           The tool does not page results.
  n/a  Rate limit      The in-memory pack has no rate limit.

The test left this behind in the sandbox: refunds/refund-1 (added), refunds/refund-2 (added), refunds/refund-3 (added), refunds/refund-4 (added).
```

The first part is the plan, before any call. The second is the result. The exit code is 0.

The same tool, but its system ignores the idempotency key:

```sh
.venv/bin/plotarmor toolcert --sandbox broken-refund
```

The exit code is 1. These lines are different:

```text
create_refund, version 1: NOT CERTIFIED
  FAIL Repeats         The same call with the same key had a second effect. It declares 'key'.
```

`--sandbox payments` alone tests all tools of that system. The others are `email`, `tickets`, `database`, `search`, `calendar` and `files`.

## What each result means

| Mark | Status | Meaning | What to do |
|---|---|---|---|
| `ok` | `met` | The recorded calls show it | Nothing |
| `FAIL` | `not_met` | A call shows that the tool does something else than it declares | Repair the tool, or correct the definition if the tool is right. Never declare something only to pass |
| `open` | `not_assessed` | Evidence is missing. It never counts as a pass | Give what stands behind `Missing:` |
| `??` | `inconclusive` | The evidence contradicts itself | Find out which record is wrong, often `read_back` or `state`. Then test again |
| `n/a` | `not_applicable` | The definition says why the check does not fit this tool | Check that the reason in `not_applicable` is true |

| Exit code | Meaning |
|---|---|
| 0 | Every tool is certified. Also after `--plan` and after a list of tools, which certify nothing |
| 1 | At least one tool is not certified |
| 2 | The test could not run, and stderr says why |

`--json` prints the results with all recorded calls. `ToolCertResult.from_dict(result).verify()` works each one out again and raises if it does not follow from the calls.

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

First ask which tools are there, and what they do not declare:

```sh
.venv/bin/plotarmor toolcert my_tools
```

```text
Found in my_tools:
  my_tools:tool  a tool that is declared
  my_tools:refund_test  a test of create_refund
```

Then see which effects the test would have. This makes no call:

```sh
.venv/bin/plotarmor toolcert my_tools:refund_test --plan
```

```text
ToolCert will call create_refund about 10 times in the sandbox.
If the tool does what it declares, 3 effects will stay there:
  - the example call: 1
  - the same call again: 1
  - example 2: 1
A tool with a defect can write more than one effect in a call. The test starts no call after 10 effects.
```

Then test it. After the plan it prints:

```sh
.venv/bin/plotarmor toolcert my_tools:refund_test
```

```text
create_refund, version 1: CERTIFIED

  ok   Input           3 valid calls worked, and 6 wrong calls were refused without an effect.
  ok   Output          All 3 answers had the declared form.
  ok   Errors          Good calls failed only with declared codes, and no code that is declared to have no
                       effect had one.
  ok   Time limit      The slowest of 10 calls took less than 1 ms. It declares 1000 ms. Nothing was written
                       later. The system was never slow: no `slow` hook was given.
  ok   Repeats         A repeat has a second effect, as declared. The Shield has to stop it.
  ok   Read-back       read_back lists each effect once, with the values of its call and the answer for a
                       repeat.
  ok   Side effect     It writes, as declared (irreversible).
  ok   Permissions     The policy allows what it asks for: irreversible, refunds:write. Whether the system
                       enforces this was not tried.
  n/a  Credentials     It runs in this process.
  n/a  Pages           It lists nothing.
  n/a  Rate limit      It has no limit.

The test left this behind in the sandbox: refunds/refund-1 (added), refunds/refund-2 (added), refunds/refund-3 (added).
```

In Python: `certify(refund_test)`, or `certify(tool, environment="sandbox", ...)`. For the tools of an MCP server, `from_mcp(listing)` reads the result of `tools/list`. Its annotations, such as `readOnlyHint`, are claims: `definition` leaves them out, and `tool(call)` hands them to ToolCert to be proven.

## Start with a short definition

You need no complete definition to begin. Say whether the tool writes, give one call that works, and give `state`. The report then names each line that is missing, and you can paste it:

```text
  open Input      send_voucher took amount as text, and wrote it. Python does not check type hints, and a model can
                  send anything. Missing: in the function: `if type(amount) is not int: raise
                  ValueError("amount must be a whole number")`.
  open Output     send_voucher does not say what it returns. Missing: `output_schema={"type": "object", ...}`.
```

`FAIL` means that the tool did something else than its definition says. `open` means that nobody can tell yet, mostly because something is not declared. Neither is a certificate. What a test can find out by itself, it does not ask for:

- An error code that `errors` does not list counts as "may have written", as it does for the Shield. The report gives the line that says otherwise.
- A tool that promises nothing about a repeat needs only `identity_fields`: the Shield stops the repeat.
- A tool with `idempotency="natural"` needs no `read_back`: after a lost answer the call can be made again.
- An idempotency key of a wrong type may go through, if it then holds like any other key.
- A repeat may set a newer time, such as `updated_at`. A large balance still counts as a number, not a time.
- ToolCert measures `key_lasts_ms` from the first call. Time in other probes counts. If the clock misses the deadline, the check stays open.
- If ToolCert cannot vary the content for a key, give another example with the same identity and different content.

## The checks

A tool is certified when every check that applies is `met`.

| `toolcert.` | Fails when | Needs from you |
|---|---|---|
| `schema` | A good call fails, or a bad one goes through or writes. A value at the edge of its range is refused like a wrong one, or breaks the tool | `examples`, `state` |
| `output` | An answer breaks the output schema for one of the tried inputs, has a decimal where it says whole number, or names another thing or amount than the call | `output_schema` |
| `errors` | A failure is reported as success or with another code than you said, or an error marked `no_effect` wrote | `failures`: a call for each `no_effect` code |
| `timeout` | A call takes longer than `timeout_ms`, hangs, or still writes after its end | `slow`, to try it with a slow system |
| `idempotency` | A repeat has an effect that the definition rules out: again, with other content, twice at once, after newer keys or calls, or `key_lasts_ms` later. Or the tool takes an idempotency key and ignores it | `state` or `read_back`, and two `examples` about different things |
| `read_back` | It misses an effect after `settle_ms`, lists others, mixes two up, or gives another answer than the tool did | `read_back` |
| `side_effect` | A read changes something, or a `write` deletes (then it is `destructive`) | `state` |
| `permissions` | The tool asks for more than the policy allows, or works without the permission | `policy`, `auth["no_permission"]` |
| `auth` | It works with missing, wrong or expired credentials | `auth`: the tool with each of these |
| `pagination` | An item is missing, repeated or out of order, the list never ends, or a wrong cursor is accepted | `pagination`, `all_items` |
| `rate_limits` | The call over the limit goes through, or its error does not say how long to wait | `rate_limited`: the tool over its limit |

If a tool has no login, no long lists or no limit, say so: `not_applicable={"auth": "It has no login."}`. `auth`, `rate_limited` and `slow` are functions with the arguments of the tool. `ToolTest` in [setup.py](../src/plotarmor/toolcert/setup.py) explains every setting.

The first seven checks of the [contract](contract.md#toolcert) have the same names there. The referee judges the calls that an agent happened to make, and ToolCert the calls that it makes itself.

## What it tries, and what it does not

| | Tried | Not tried |
|---|---|---|
| Wrong input | Each field left out, of another type, below and above its range, not in its list. 1.5 for a whole number. One level into lists and objects. An unknown field, if the schema forbids it | Two mistakes at once, deeper levels, `null` for a field that may be left out, `true` for a number, a number sent as text |
| Good input | Your examples, only the required fields, and up to two more values for a write and six for a read: the largest, the smallest, each value of a list, or one more | Every other value. A tool can go wrong for one name only: give it as an example |
| Repeats of a key | At once, with other content, two at a time, after all newer keys of the test (the report says how many), and after `key_lasts_ms` | A store that forgets after more keys than that, or on a restart. The same key for another thing: tools rightly differ there |
| Repeats without a key | At once, two at a time, and after a call about another thing | The same |
| Races | Two calls in two threads of one process | More calls, more processes, real load |
| Time | How long each call took. What still appears after the last call, for `timeout_ms` or at most 5 seconds. A slow or hanging system only with `slow` | A slow system without `slow` |
| Pages | The list of your first example, page by page, against `all_items` | Other page sizes, a list that changes while it is read |
| Answers | Form, types, and the values that repeat the call | Whether other content is true, such as a price that was looked up, or the unit of a number that the call did not have |

## Safety

- It runs only where `environment` is `"sandbox"` or `"test"`. **It cannot see whether that is true**, so never give it production credentials.
- `--plan` says beforehand how many effects a tool that keeps its word will leave. A test stops before a call that could pass `max_effects` (10). One call of a broken tool can still write more than once.
- The report lists what stays behind. ToolCert deletes nothing.
- Nobody else may use the test system during the test. A `state` that changes by itself is refused.
- Fields in `redact`, and values under names such as `token`, are not stored.

## What a certificate of a tool does not say

- It holds for this version, these examples and this system, and for what the table above calls tried.
- A schema keyword that PlotArmor cannot decide leaves the check open.
- An input schema that says no more than the type hints counts as not declared: a wrong type that goes through is then `open` and not `FAIL`.

## Stored evidence

ToolCert records the probe plan in `plotarmor.toolcert-events/v2`. A missing probe or an incomplete run cannot certify a tool.
An editor can change recorded answers and refresh the hashes, so only a signature can stop that change.
`ToolCertResult.verify()` also requires a new test for a stored v1 result.

## Design note (TOOL-012, TOOL-014)

| | Policy | Result |
|---|---|---|
| Input | `ToolDef.permissions` and `side_effect`, and the owner's `Policy` | The events of one test: `assess(events)` |
| Output | `toolcert.permissions` | `ToolCertResult`: the definition, one `Check` for each row above, the events, what was left behind |
| Owner | The owner of the agent, not the author of the tool | The ToolCert lane |
| Rule | Both must be allowed by name. An empty policy allows nothing | The worst part decides: `not_met`, `inconclusive`, `not_assessed`, `met` |
| Invalid states | No policy: `not_assessed` if the tool asks for a permission. An unknown side effect in it: refused when it is built | Events of another run, an unknown key, or checks that do not follow from the events: `ContractError` |
| Depends on | `schema` | `schema`, `runtime` (recorder), `chain` |
| Verify with | `python -m unittest tests.test_toolcert_probes` | `result.verify()` |

`claim(results)` joins the results of all tools of an agent into the ToolCert claim of an `Assessment`.

## When it does not pass

| What you see | What to do |
|---|---|
| `FAIL Repeats ... It declares 'key'` or `'natural'` | A repeat writes again. Make the tool honor its key. Until then declare `idempotency: "none"`, so that the Shield stops repeats |
| `FAIL Input` | The tool takes a wrong call. Check the arguments in the tool before it writes |
| `FAIL Errors` | Declare the code in `errors`. Mark it `no_effect` only if nothing was written |
| `FAIL Time limit` | Raise `timeout_ms` to the longest time that a call can still be writing. The Shield relies on it |
| `FAIL Read-back` | Make `read_back` list every effect once. If the system needs time to show a write, raise `settle_ms` |
| `FAIL Permissions` | The policy does not allow what the tool asks for. The owner of the agent decides which of the two changes |
| `No example was given`, or `The example call did not work` | Give `examples` that work in this test system |
| `ToolCert makes real calls. Say where` | Add `--environment sandbox` or `test`, or give a `ToolTest` |
| `it runs only against a sandbox or a test account` | Do not test in production |
| `the test makes 3 effects, and max_effects allows 1` | Raise `max_effects` if that many records are fine in the test system |

A tool without a `ToolTest` can be tried too, but most checks stay open. For the tool above:

```sh
.venv/bin/plotarmor toolcert my_tools:tool --environment sandbox
```

It exits with 1. Its first check says what is missing:

```text
  open Input           No example was given, and the call that ToolCert made up failed with not_found.
                       create_refund refused a call without order_id, but nobody can see whether it wrote
                       something. Missing: an example of a call that works; `state`, which shows what the test
                       system holds.
```

## Owner

The ToolCert lane owns this page and the `toolcert/` package. The owner of the agent sets the `Policy`. The author of the tool owns its definition and repairs what fails.
