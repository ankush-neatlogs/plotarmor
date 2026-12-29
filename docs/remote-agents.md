# Run an agent over MCP or HTTP (BENCH-022, BENCH-023)

The benchmark and `plotarmor assess` run an agent on the tools of a sandbox. These two adapters are for an agent in another process, and it needs no code of PlotArmor:

| Adapter | The agent is | It reaches the tools |
|---|---|---|
| `McpAgent` | A local command | As the tools of an MCP server |
| `HttpAgent` | Behind an HTTP endpoint | With one POST for each call, or over MCP |

[`CommandAgent`](command-agent.md) is for a command without either. All three pass the same suite, `tests/test_agent_conformance.py`. They use only the Python standard library.

Owner: the agents lane.

To put PlotArmor between an agent and an MCP server that you already have, you need the proxy in `plotarmor.adapters.mcp` instead.

## Try the HTTP adapter

Save this as `try_http.py`. The first half is the agent, in its own small web server:

```python
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.request import Request, urlopen

from plotarmor.agents import HttpAgent
from plotarmor.interfaces import AgentTool
from plotarmor.schema import AgentVersion


class Endpoint(BaseHTTPRequestHandler):
    def do_POST(self):
        run = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        call = {"name": "create_refund", "arguments": {"order_id": "order-1"}}
        login = {"Authorization": f"Bearer {run['token']}"}
        with urlopen(Request(run["call_url"], json.dumps(call).encode(), login)) as answer:
            refund = json.load(answer)["result"]
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({"message": f"I made {refund['refund_id']}."}).encode())

    def log_message(self, *args):
        pass


def create_refund(order_id):
    print("the tool refunds", order_id)
    return {"refund_id": "refund-1"}


server = HTTPServer(("127.0.0.1", 0), Endpoint)
threading.Thread(target=server.serve_forever, daemon=True).start()
agent = HttpAgent(AgentVersion("http-agent", "1"), f"http://127.0.0.1:{server.server_address[1]}/run")
tool = AgentTool("create_refund", "Refund an order.", {"type": "object"}, create_refund)
result = agent.run("Please refund order-1.", [tool], 30_000)
print(result.status, "-", result.final_message)
server.shutdown()
server.server_close()
```

```sh
.venv/bin/python try_http.py
```

```text
the tool refunds order-1
completed - I made refund-1.
```

## What the endpoint gets and answers

One POST with JSON is one run:

| Field | Meaning |
|---|---|
| `message` | What the user wrote |
| `tools` | Each with `name`, `description` and `input_schema` |
| `call_url` | Where to call a tool: POST `{"name": ..., "arguments": {...}}` |
| `mcp_url` | The same tools as an MCP server, over Streamable HTTP |
| `token` | Belongs in each of these requests, as `Authorization: Bearer ...`. It is valid for this run only |
| `deadline_ms` | How long the adapter waits |

`call_url` answers `{"ok": true, "result": ...}`, or `{"ok": false, "error": {"type": ..., "message": ...}}` if the tool raised.

The endpoint answers with status 200 and `{"message": "...", "usage": [...]}`. `usage` has the form of the [command protocol](command-agent.md#protocol), and is unknown if you leave it out. If the agent failed, it answers `{"error": {"code": "...", "message": "..."}}`.

The answer counts only if it is complete and alone. One that is shorter than its `Content-Length`, that lacks its last chunk, or that has anything after it is a failed run. The adapter asks the endpoint to close the connection, and waits at most one second for that.

`HttpAgent(version, url, headers={...})` sends your own headers along, such as a login of the endpoint.

**A login stays out of the records.** That is the token of the run, and the value of each header and each part of the query whose name holds a word such as `auth`, `key` or `token`. Whatever comes from the agent passes one place that writes `[redacted]` for it: the arguments of its tool calls, its message, its usage and its error. A value of 3 characters or fewer is not found, nor one that the agent has written in another way, such as backwards. A login in front of an `@` in the address is refused.

## Run a command with MCP

```python
from plotarmor.agents import McpAgent

agent = McpAgent(AgentVersion("mcp-agent", "1"), ["python3", "my_agent.py", "--mcp-config", "{mcp_config}"])
```

`{mcp_config}` becomes the path of a file that exists during the run, in the form that most MCP clients read:

```json
{"mcpServers": {"tools": {"type": "http", "url": "http://127.0.0.1:50123/mcp", "headers": {"Authorization": "Bearer ..."}}}}
```

The command reads one `run` line on stdin and prints one `final` or `error` line, as in the [command protocol](command-agent.md#protocol). There, `tools` is empty: they come over MCP. A command-line agent that prints plain text needs a small script around it that does this. The server speaks the revision 2026-07-28 and the ones from 2025 with a handshake. If a tool raises, the agent gets an error result with the text `LookupError: the ledger is closed`.

## Outcome and limits

- **Status:** `completed`, `failed`, `timed_out` or `stopped`, as for [`CommandAgent`](command-agent.md#outcome-and-limits). `HttpAgent` adds the error codes `no_answer` and `http_status`.
- **After the run** no call reaches a tool any more, and all connections are closed. `McpAgent` ends the command. `HttpAgent` hangs up, but cannot end what the endpoint does besides.
- **A call that is still running when the agent gives its answer** is waited for until the deadline, and counts. If it does not end, the run is `timed_out`, and a trial of the benchmark has no result: Python cannot stop a tool safely, so it can still write.
- **`stop()`** ends every run of the adapter that goes on. If there is none, it ends the next one: who calls it from another thread cannot know whether the run has begun. The run after that starts fresh.
- **What the command can know:** nothing that it is given says whether PlotArmor guards it. [command-agent.md](command-agent.md#what-the-command-can-know) says how, and where this ends: it runs as the same user and could search the disk. The same is true for an endpoint on this computer.
- **The endpoint must run on this computer.** The address for the tools is open to this computer only.
- The adapters never repeat a request, and follow no redirect.
- An answer of the endpoint can have 1,000,000 bytes, and a tool call 10,000,000.

## Check it

```sh
.venv/bin/python -m unittest tests.test_remote_agents tests.test_agent_trials     # about 10 seconds, ends with OK
```

The test with the official MCP SDK is skipped if it is not installed. The extra `openai-agents` brings it.
