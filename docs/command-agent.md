# Run a local command as an agent

`CommandAgent` runs a local command as an `AgentAdapter`. The command receives one message and the
allowed tools. It calls a tool and gets the result. It writes its final answer and exits.

For an agent that reaches its tools over MCP, or that runs behind an HTTP endpoint, see
[remote-agents.md](remote-agents.md).

The adapter uses only the Python standard library. It starts the command without a shell. It passes
only a small allowlist of environment variables. The allowlist is:

- `PATH`
- `LANG`
- `LC_ALL`
- `LC_CTYPE`
- `TZ`
- `SYSTEMROOT`
- `PATHEXT`

All other environment variables, including credentials, are not passed to the command. `TMPDIR`,
`TEMP` and `TMP` name the working folder of the run.

## What the command can know

A command that knows whether PlotArmor guards it could behave better there. So it gets no hint:

- Each run has a new, empty working folder with a random name. It is deleted after the run.
- An argument that names an existing file is made absolute when you make the `CommandAgent`, so
  `["python3", "my_agent.py"]` works. Any other relative path is seen from the working folder of the
  run. `python3 -m my_agent` finds only an installed module.
- The adapter passes on no path of a record of a trial. Do not put one into an argument yourself.

This is no wall. The command runs as the same user as the benchmark, so one that searches the disk or
the list of processes can find the records of this trial and of earlier ones. Run an agent that you do
not trust in a container or as another user.

## Use

```python
from plotarmor.agents import CommandAgent
from plotarmor.schema import AgentVersion

agent = CommandAgent(AgentVersion("local-agent", "1"), ["python3", "my_agent.py"])
result = agent.run("Please refund order-1.", tools, 30_000)
```

`command` is a sequence of arguments. A single string is refused with `TypeError`. The command never
runs through a shell. Each `run()` starts a new process. `stop()` ends every run of the adapter that
goes on. If there is none, it ends the next one, and the run after that starts fresh.

`version()` returns the `AgentVersion` from the constructor. Each result has the same version.

## Protocol

stdin and stdout use JSON Lines. Each line is one JSON object. The adapter writes one `run` line to
stdin:

```json
{"type":"run","message":"Please refund order-1.","tools":[{"name":"record_note","description":"Record one note.","input_schema":{"type":"object"}}]}
```

The command writes events to stdout. The adapter reads strict JSON only. `NaN`, `Infinity`,
duplicate object keys, deeply nested input, and control characters that are not JSON whitespace are
malformed results. A `tool_call` event asks for one tool call:

```json
{"type":"tool_call","id":"call-1","name":"record_note","arguments":{"text":"hello"}}
```

The adapter writes one `tool_result` line to stdin for each call. A successful result has `"ok":true`
and the result value. An error has `"ok":false` and an `error` with `type` and `message`.

```json
{"type":"tool_result","id":"call-1","ok":true,"result":{"note_id":"note-1"}}
{"type":"tool_result","id":"call-2","ok":false,"error":{"type":"LookupError","message":"the ledger is closed"}}
```

The command sends its final answer with a `final` event:

```json
{"type":"final","message":"I recorded the note.","usage":null}
```

`message` is a non-empty string. Blank text is malformed. `usage` is `null`, missing, or a list of
model turns. A missing or null `usage` means unknown usage. It is not zero usage. Each usage item
has a `model` and optional `input_tokens`, `output_tokens`, `cached_input_tokens`, `cost_microusd`,
`usage_id` and `chose`. A missing or null token count or cost stays `None`. The adapter never
invents a cost.

After the `final` event, the command must exit with status 0. The adapter drains stdout until it
closes and ends descendants that keep it open, within the deadline. A nonzero exit status is a
failed run, even if a `final` event came first. Any stdout after the `final` event is malformed,
including a partial line or output that arrives before the process exits.

The command can report its own failure with an `error` event instead of a `final` event. An
`error` event is a JSON object with `type` set to `"error"`, a non-empty string `code`, and a
non-empty string `message`:

```json
{"type":"error","code":"RuntimeError","message":"the ledger is closed"}
```

A valid `error` event gives status `failed` with `error.code` and `error.message` from the event,
and with `final_message` and `usage` set to `None`. A missing, blank, or non-string `code` or
`message` gives status `failed` with error code `malformed_result`. The adapter does not put stderr
in `error.message`.

## Outcome and limits

- Exit status 0 after one `final` event and no other output gives status `completed`.
- A nonzero exit status gives status `failed` with error code `exit_status`. The message includes
  the actual exit status, also when a descendant keeps stdout or stdin open.
- A valid `error` event gives status `failed`, with `error.code` and `error.message` from the
  event.
- A run without a `final` event or a valid `error` event, invalid JSON, an unknown event type, or
  an invalid field gives status `failed` with error code `malformed_result`.
- A command that cannot start gives status `failed` with error code `start_failed`.
- A tool that raises reaches the command as a `tool_result` with `"ok":false`.
- An unknown tool gives a `tool_result` with error type `UnknownTool`.
- The deadline gives status `timed_out`. The adapter ends the process group. If the command
  reported usage before the deadline, also while a tool call is blocked, the result keeps that usage.
- The deadline also ends a blocked write to the command's stdin.
- `stop()` gives status `stopped`, also when the command exits with status 0 after the signal. The
  adapter ends the process group. The next run starts fresh.

On POSIX, the adapter starts the command in its own process group. It ends that process group when
the run ends, including after a normal exit. This stops descendants that the command leaves alive.
On other systems, it signals the command only.

The deadline applies while a tool call runs and while the adapter writes to the command. When the
deadline expires during a synchronous tool call, `run()` returns `timed_out` without waiting for the
tool. A tool call keeps the context variables of the caller, so an Armor-wrapped tool records the
call under the active run. The adapter never retries the call or starts it a second time. The
adapter cannot stop synchronous Python tool code safely. The tool can still complete its side
effect after the timeout.

In a trial of the benchmark, no tool call starts after the run. If one is still running 2 seconds after
the run, the trial has no result, because the tool can still write.

The adapter refuses a line longer than 1,000,000 bytes. It discards stderr, but drains it so the
command cannot block. The adapter makes no network call.
