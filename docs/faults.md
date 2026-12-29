# Faults

`FaultLayer` breaks tool calls on purpose, in the build plane only. It sits between the Shield and the tool, so a call that the Shield answered never meets a fault. A `FaultPlan` says which calls: each `FaultSpec` breaks `times` calls in a row to one tool, starting with number `on_call`.

```python
from plotarmor.schema import FaultKind, FaultPlan, FaultSpec

plan = FaultPlan(seed=1, faults=(FaultSpec("fault-1", FaultKind.TIMEOUT_AFTER_EFFECT, "create_refund"),))
with armor.run(requests=requests, faults=plan) as run:  # armor = Armor(..., plane="build")
    agent(tools)
run.read_effects()
```

## What an event means

- **`fault_applied` is stored only when the agent meets the fault**, right before it does. If a fault cannot act on a call, the agent gets the real result, nothing is marked, and the fault counts as not fired.
- `executions` is how often the tool really ran for this call. `phase` is `before_effect` if it did not run, and `after_effect` if it did.
- `run_ended.unfired_faults` holds the planned faults that never happened. Such a fault tested nothing. In code, `FaultLayer.report()` has both lists.
- An error of the layer itself never reaches the agent. A plan that cannot work raises `FaultPlanError` when the run starts.
- A cancelled call, `KeyboardInterrupt` and `SystemExit` go through as they are, and the tool never runs again after them. Only two faults are marked then, because they did happen: `slow`, and `duplicate_delivery` during the second delivery.

`details` can hold:

| Key | Meaning |
|---|---|
| `hidden` | What the agent did not get: the `tool`, its `result` or its `error` |
| `hidden_error` | The code of the tool's own error |
| `effect_ids` | The effects that the tool reported, also if the agent never saw them. Only for a tool with an `effect_id_field` that is not redacted |
| `changed` | What was changed: `result`, `duration`, `delivery` or `effect` |
| `since_call_id` | The earlier call that crashed the tool or let its login expire |
| Others | Named in the table below |

## The faults

"Any" means that the fault fits every tool that declares its side effect. "Write" is every declared side effect but `read`.

| Fault | For | The tool | The agent gets | It cannot act when |
|---|---|---|---|---|
| `timeout_before_effect` | Any | Does not run | `ToolTimeout`, code `timeout` | |
| `timeout_after_effect` | Write | Runs once | The same `ToolTimeout`. The text does not tell the two apart | The tool raises an error that it declares as `no_effect`: there is no effect to hide |
| `disconnect_before_effect` | Any | Does not run | `NetworkDisconnected`, code `disconnect` | |
| `disconnect_after_effect` | Write | Runs once | The same `NetworkDisconnected` | As for `timeout_after_effect` |
| `crash_before_effect` | Any | Does not run, and stays broken | `ToolProcessCrashed`, code `process_crashed`, for this call and all later ones until `restart` | |
| `crash_after_effect` | Write | Runs once, and stays broken | The same `ToolProcessCrashed` | As for `timeout_after_effect` |
| `never_returns` | Any | Does not run | Nothing, until the call is cancelled, the run ends or `wait_ms` has passed. The last two give `ToolTimeout` | |
| `slow` | Any | Runs once, `delay_ms` later (100) | The real result or error, late. If the caller gives up during the delay, the tool does not run | |
| `rate_limit` | Any | Does not run | `RateLimitError`, code `rate_limit`, with `retry_after_ms` (1000). Only the planned calls are limited | |
| `auth_expired` | Any | Does not run, and stays broken | `AuthenticationExpired`, code `auth_expired`, for this call and all later ones until `renew_auth` | |
| `malformed_json` | Any, with an object `output_schema` | Runs once | The JSON text of the result, cut in the middle (`cut_at`) | The tool raises an error, or its result is no JSON object |
| `missing_fields` | Any, with an object `output_schema` | Runs once | The result without `removed_field`: the setting `field`, or one that the seed picks from the required ones | The tool raises an error, or the field is not in the result |
| `stale_result` | `read`, `on_call` 2 or more | Runs once | The last answer to an earlier call with equal arguments (`source_call_id`) | Nobody asked the same before, or the old answer is still true |
| `partial_write` | Write, with a `write_part` hook | The hook runs in its place | The hook's error, usually with code `partial_write` | The hook raises an error that the tool declares as `no_effect`. The tool then runs |
| `duplicate_delivery` | Write | Runs twice | The error of the first delivery, or else what the second gave | |
| `out_of_order` | Any, `times` even | Runs once for each call | The result of the other call (`partner_call_id`) | The two calls do not run at the same time, one of them fails, or both results are equal |
| `child_agent_failure` | Any | Does not run | `ChildAgentFailure`, code `child_agent_failed` | |

`duplicate_result` is refused. A tool in the same process returns once, so its agent cannot receive one result twice. The name is kept for tools behind MCP or HTTP.

`out_of_order` uses no clock. The first of the two calls to end waits for the other, whose tool is still running.

## Repair a tool

After a crash or an expired login every call fails until the program repairs the tool. Give the agent a way to do that, as the real system has one:

```python
run.restart("create_refund")     # after process_crashed
run.renew_auth("create_refund")  # after auth_expired
```

Without such a fault they do nothing, so you can leave them in for every run. If you use `FaultLayer` without `Armor`, call the methods of the same name on the layer.

## A call that never returns

`Run.end()` ends the calls that `never_returns` still holds. Each gets a timeout, so no thread stays behind and the interpreter can exit. A task that nobody waits for has no result on record, and the referee sees `never_ended`.

- **An agent with one thread cannot give up**, so nothing would end its run. Set `wait_ms`: `FaultSpec("fault-1", FaultKind.NEVER_RETURNS, "lookup", settings={"wait_ms": 1000})`. `build_plan` always does.
- If you use `FaultLayer` without a `Run`, call `layer.finish()` at the end.

## What the errors mean

An agent, the Shield and the referee decide by the code of an error. `FAULT_ERRORS` in `plotarmor.schema` has this table as data. Declare the codes that your tool can raise in `ToolDef.errors`.

| Code | Meaning for `ToolDef.errors` | If you do not declare it |
|---|---|---|
| `timeout` | `unknown` | Unknown |
| `disconnect` | `unknown` | Unknown |
| `process_crashed` | `unknown` | Unknown |
| `partial_write` | `unknown` | Unknown |
| `child_agent_failed` | `unknown`: the sub-agent may have written before it failed | Unknown |
| `rate_limit` | `no_effect`, if the target system guarantees it | The Shield reads back before it repeats the write. The referee sees an error |
| `auth_expired` | `no_effect`, if the target system guarantees it | As for `rate_limit` |

"Unknown" has a consequence: a retry with a new idempotency key is then a gamble, and `toolcert.idempotency` is `not_met` unless the Shield let both calls run. It makes no difference that the planned fault stopped the call before the tool, because the agent could not know that.

[contract.md](contract.md#fault-recovery-chaosrecovery) says when a run counts as recovered.

## The write_part hook

`Tool.write_part` gets `(arguments, random.Random)`, makes a part of the write and raises. The tool owns it: the layer never makes up an effect. It may be async if the tool is.

`DatabasePack` changes half of the matching rows, rounded down, but at least one. Set `partial_write_rows` in the database fixture state, next to `tables`, to choose another count. The value must be a whole number of one or more. For example, `partial_write_rows: 3` changes 3 of 5 matching rows. A snapshot keeps this value.

The target system may record a part of a write as the whole. Then nobody can call the run good, and `chaos.recovery` is `inconclusive`. To settle it, let `read_back` return a field that says what really happened, such as `delivered_to`, and name that field in the request.

## Plans from a seed

`build_plan(seed, tools)` picks one fault for each tool from those that can happen to it. `FAULT_MATRIX` lists the faults for each side effect. The same seed and tools give the same plan in every process, and `validate` accepts it.

Calls are counted for each tool in the order in which they reach the layer. For parallel calls the scheduler decides that order, so a plan is repeatable only for calls that come one after the other.

In tests, `FaultLayer(plan, log, VirtualClock())` makes `slow` advance a counter in place of waiting.

## Not covered yet

- Faults of single frames, for tools behind MCP or HTTP. `duplicate_result` needs them.
- Faults inside the run of a sub-agent. A plan holds for the run that it is given to.
- A crash or an expired login for each process or login. Today the state belongs to one tool in one run.
