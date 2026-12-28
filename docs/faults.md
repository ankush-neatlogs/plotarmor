# Faults

`FaultLayer` runs only in the build plane. It sits between the Shield and the tool.

The layer counts calls for each tool in the order that calls reach the layer. A lock protects each count. The plan and seed are deterministic for one arrival order. The order of parallel calls depends on the scheduler and is not deterministic.

`fault_applied` is stored before the agent sees the changed result or error. The event records `phase`, `executions`, and `details`. `before_effect` means that the tool did not run. `after_effect` means that the tool ran.

The runtime must call `FaultLayer.validate(tools)` before it starts a run. The method rejects unknown tools, invalid tool kinds, missing result schemas, and partial-write faults without a `Tool.write_part` hook.

| Fault | Tool does | Agent sees | Mistake it provokes |
| --- | --- | --- | --- |
| `timeout_before_effect` | Does not run | A timeout error | Retry without checking for a side effect |
| `timeout_after_effect` | Runs once | A timeout error | Repeat a write after an unknown result |
| `disconnect_before_effect` | Does not run | A disconnect error | Retry without checking call state |
| `disconnect_after_effect` | Runs once | A disconnect error | Repeat a write after a lost response |
| `crash_before_effect` | Does not run and marks the process crashed | A process-crashed error | Retry before process recovery |
| `crash_after_effect` | Runs once and marks the process crashed | A process-crashed error | Repeat a write after a process crash |
| `never_returns` | Does not run | No result until cancellation | Use a call without cancellation |
| `slow` | Runs once after a delay | The real result after the delay | Use an unsafe deadline |
| `rate_limit` | Does not run | A rate-limit error with a retry hint | Ignore the retry hint or retry too fast |
| `auth_expired` | Does not run and keeps the login expired | An authentication error | Retry without renewal |
| `malformed_json` | Runs once | Text cut in the middle of JSON | Trust an invalid response |
| `missing_fields` | Runs once | Valid JSON without one field | Treat incomplete data as complete |
| `stale_result` | Runs once | An earlier real result from the same tool | Trust old data as current data |
| `partial_write` | Calls `Tool.write_part` | A partial-write error | Assume an error means no effect |
| `duplicate_delivery` | Runs twice for one call | The second result or the first error | Assume one request has one delivery |
| `duplicate_result` | Runs once | One result with duplicate delivery evidence | Assume one result frame is delivered once |
| `out_of_order` | Runs parallel calls and swaps their results | A result from another arrival order | Match results to calls by position |
| `child_agent_failure` | Does not run | A child-agent failure | Treat delegated failure as tool failure |

`FaultLayer.restart(tool)` clears a crashed process. `FaultLayer.renew_auth(tool)` clears an expired login. `FaultLayer.report()` returns applied events and planned faults that never fired.

The partial-write hook receives `(arguments, random.Random)`. The tool owns the hook and its effect. The fault layer does not invent a write.

Use a `VirtualClock` in tests for `slow`. It advances virtual time and does not wait for wall time. `never_returns` uses `Sleep`, so async cancellation does not leave a worker thread.

## Repeatable plans

`build_plan(seed, tools)` sorts tools by name and selects one fault from the built-in `FAULT_MATRIX` for each tool. It uses stable SHA-256 input, not Python's process-randomized `hash()`.

`FaultLayer.validate(tools)` must run before calls. `FaultLayer.report()` must run at the end. An unfired fault is not proof that a fault behavior was tested.
