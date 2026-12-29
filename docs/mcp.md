# PlotArmor in front of an MCP server (IDEM-012)

Most agents reach their tools through MCP. This proxy stands between any MCP client and any MCP server that speak over stdio. Neither is changed: the client starts the proxy in place of the server, and the proxy starts the server. Every other message goes through byte for byte, with the two exceptions [below](#what-is-not-covered). Only `tools/call` takes the way of every tool: it is recorded, and a repeated write is answered or refused by the [Shield](shield.md).

Owner: the adapters lane.

## Try it

You need Python 3.11 or later and PlotArmor from a checkout: `uv venv --python 3.13 .venv && uv pip install -e .` The example has a fake refund server that makes the first refund and dies before it answers. The client then calls again.

```sh
.venv/bin/python examples/mcp/example.py
```

```text
without PlotArmor
  call 1: no answer
  call 2: re_2
  refunds made: 2
with PlotArmor
  call 1: no answer
  call 2: re_1
  refunds made: 1
```

## Set it up

**1. Say what each tool does**, in a file such as `plotarmor-mcp.json`. This is the one of the example:

```json
{
  "agent": "refund-agent",
  "tools": {
    "create_refund": {
      "side_effect": "irreversible",
      "identity_fields": ["order_id"],
      "content_fields": ["amount"],
      "timeout_ms": 1000,
      "effect_id_field": "refund_id",
      "read_back": {"tool": "list_refunds", "items": "refunds"}
    },
    "list_refunds": {"side_effect": "read"}
  }
}
```

**2. Put the proxy into the configuration of your client**, with your server after `--`. Most clients have a form like this. Use full paths, because nobody knows in which folder a client starts its servers:

```json
{
  "mcpServers": {
    "refunds": {
      "command": "/path/to/plotarmor/.venv/bin/python",
      "args": [
        "-m", "plotarmor.adapters.mcp",
        "--config", "/path/to/plotarmor-mcp.json",
        "--task-id", "ticket-1",
        "--", "your-refund-server", "--its-options"
      ]
    }
  }
}
```

**3. Give the piece of work a name.** A second refund for one order is a repeat in one ticket and new work in another, and only you know which it is. Use `--task-id` if the client serves one task, and the same id when the work is started again. A client that serves several sends the id with each call, as `"_meta": {"plotarmor/task_id": "ticket-1"}` in the `params`. The model does not see it. Without any id, a repeat is recognized only until the proxy ends, and all calls until then count as one task.

**4. Read what it says on stderr.** Most clients keep that in a log. As soon as the client asks for the list of tools, the proxy names each one that is not protected.

## What it does with each tool

| Declared as | What happens |
|---|---|
| A write with `identity_fields` and `timeout_ms` | Protected. A repeat gets the first answer, or a refusal that says why, as an error result that the model can read |
| A write without them, or a call without its identity | Goes through each time. Recorded as `unprotected`, and reported |
| `read`, or `"idempotency": "natural"` | Goes through each time, and is recorded |
| Nothing | Goes through each time. Recorded as `unprotected`, and reported. It is never taken for safe |

`readOnlyHint` and `idempotentHint` do not change this. They are what the server says about itself, and no proof. The proxy tells you that they are there, and you decide.

## Settings

| Setting | Meaning | If you leave it out |
|---|---|---|
| `tools` | What each tool does, by its name at the server | It is needed. `{}` protects nothing |
| `mode` | `guard`, or `observe`: only record what guard would do | `guard` |
| `folder` | Where `events.db` and `claims.db` are kept, seen from the configuration file. All proxies that do the same work must use the same one, on a local disk | `.plotarmor` |
| `agent`, `agent_version` | Who calls, for the records | `mcp-client`, `undeclared` |
| `organization`, `project` | Whose records these are. Claims of another project are never seen. A client cannot change it | `local`, `default` |

For each tool, [shield.md](shield.md#what-you-need) explains `identity_fields`, `content_fields`, `timeout_ms`, `effect_id_field`, `settle_ms`, `errors`, `redact` and `on_shield_failure`. `side_effect` is needed. Two are special here:

- **`effect_id_field`** is a field of the structured content of the result. If there is none, the text is read as JSON.
- **`read_back`** names a tool of the same server that lists the effects. The proxy calls it itself, and the client sees nothing of that.

| In `read_back` | Meaning | If you leave it out |
|---|---|---|
| `tool` | The tool that lists the effects | It is needed |
| `items` | The field of its answer that holds the list | The answer is the list |
| `arguments` | Its arguments, each with the identity field that goes into it: `{"order": "order_id"}` | The identity fields under their own names |
| `fields` | Where a record has other names: `{"amount": "amount_minor"}` reads our `amount` from its `amount_minor` | The names are the same |
| `timeout_ms` | How long to wait for it | 10,000 |

The list must be complete and hold only effects with that identity. An empty one means "it did not happen", and the write is then made. If the answer has a field such as `next_cursor` or `has_more`, the proxy takes it as cut off, and refuses instead.

**Errors.** After an error nobody knows whether something was written, unless `errors` says so. The codes are the number of a protocol error as text (`"-32602"`), the field `code` in the structured content of an error result, or else `tool_error`. If a server asks the client for more input before it writes anything (revision 2026-07-28), declare `"errors": {"input_required": "no_effect"}`, or the answer to its question can be refused as a repeat.

## When an answer gets lost

| What happens | What the client gets | What a repeat gets |
|---|---|---|
| The server dies | An error result: nobody knows yet, call again with the same values. Then the proxy ends with the status of the server, and the client starts it again | The refund that was made, if `read_back` finds it. If it did not happen, it is made |
| The server is silent for `timeout_ms` | The same, and the proxy goes on | The same |
| The client gives up and cancels | Nothing, as the protocol says. The proxy still notes how the call ends | It waits until the first call ends or is past its `timeout_ms`, and then the same |
| The client dies | - | The first answer, if the server gave one. Otherwise as above |

Without `read_back`, a repeat after a lost answer is refused, and a person settles it with `plotarmor settle .plotarmor/claims.db`.

`timeout_ms` counts from the moment that the call is sent. If the server asks a person in the middle of a call, it must cover that too.

## What is not covered

- **Servers over HTTP.** Both sides are stdio.
- **Two equal writes that one task really wants.** The second is answered with the first. The proxy does not know what was asked for.
- **Batches with a tool call** (only in revision 2025-03-26), a call without an id, and a message that is not clear JSON. They are answered with an error or dropped, and never sent on: a server could find a write in them that PlotArmor did not see.
- **Two messages that do not arrive as they were sent.** A cancellation of a call that PlotArmor has not sent to the server yet is held back: the server does not know that call, and will not get it. And if a server puts an answer to PlotArmor into one batch with other messages (only in revision 2025-03-26), the others are written again as JSON without that answer, so spaces and escapes can differ.
- **Tasks**, where the server answers a call with a handle and works on. The call counts as unknown, and what becomes of the task is not recorded.
- **What a server does besides `tools/call`**, such as on `resources/read`.

It was tested with the official Python SDK 2.4.1 on both sides, in the current revision 2026-07-28 and with the older `initialize` handshake, and with scripted clients and servers.

```sh
.venv/bin/python -m unittest tests.test_adapter_mcp     # about 15 seconds, ends with OK
```
