# Use PlotArmor with your agent framework

PlotArmor wraps the tools of an agent. The core has no dependencies. Each adapter imports its
framework only when you use it. Without the framework, the adapter raises an `ImportError` that
names the extra that you need.

These adapters cover five frameworks:

- LangGraph and LangChain tools
- the OpenAI Agents SDK function tools
- the Anthropic SDK tool runner and a hand-written tool loop
- CrewAI function tools
- AutoGen AgentChat function tools

Each example makes a refund twice in observe mode and once in guard mode. The example uses a
scripted model, a fake ledger and a fake transport. It makes no network call and uses no key.
All data is synthetic.

An agent that reaches its tools through an MCP server needs no adapter for its framework: see [mcp.md](mcp.md).

## Prerequisites

You need macOS or Linux, `uv`, Python 3.11 or later, and this repository. Start in the repository
root:

```sh
uv venv --python 3.13 .venv
uv pip install -e .
```

Install one or more extras as you need them:

```sh
uv pip install -e '.[langgraph]'
uv pip install -e '.[openai-agents]'
uv pip install -e '.[anthropic]'
```

To install all three extras for the tests, use one command:

```sh
uv pip install -e '.[langgraph,openai-agents,anthropic]'
```

The tests skip when their extra is missing.
The main CI environment installs these three extras.
CrewAI and AutoGen use the separate environments below.
Install the three main extras with this command:

```sh
uv sync --locked --group dev --extra langgraph --extra openai-agents --extra anthropic
```

## Assess an agent that uses a framework

`plotarmor assess my_agent.py` runs it again and again and breaks its tools. In the file, give a
function that takes the run, so that the adapter can record the messages and tokens:

```python
def run_agent(run):
    result = graph.invoke({"messages": [("user", "Refund order-1, please.")]})
    record(run, result)

armor.assessment(run_agent, test_system=True, fresh=..., asked=..., says=...)
```

It calls the model for each run, about 20 times or more, and a real model costs money.
[assess.md](assess.md#your-own-agent) explains each setting.

## LangGraph and LangChain

The adapter wraps `BaseTool` objects from `langchain_core.tools` and plain functions. A wrapped
tool keeps its name, description and schema for the model. It records the model tool call id from
the LangGraph config metadata. The adapter records the tool under the name that LangGraph gives it.
If that name differs from your function name, certify the agent again: drift reports the tool as changed.
`record()` reads the token usage and the final message from the
graph result.

The five lines that you need:

1. Install the extra: `uv pip install -e '.[langgraph]'`
2. Import the adapter: `from plotarmor.adapters.langgraph import record, wrap`
3. Wrap the tools before the graph starts: `tools = wrap(armor, tools, declare={"create_refund": {...}})`
4. Run the graph inside `with armor.run(...) as run:` and call `record(run, result)`.
5. Check the run with `armor.check(run, says={"create_refund": "I refunded {amount} for {order_id}."})`.

Run the example:

```sh
.venv/bin/python examples/langgraph/example.py observe
.venv/bin/python examples/langgraph/example.py guard
```

Expected output:

```text
refunds: 2
verdict: BLOCK
refunds: 1
verdict: PASS
```

The example file also exposes `run(mode, async_=...)`. It runs sync and async graphs in the tests.

What is covered:

- Sync and async `BaseTool` objects, and plain functions through `armor.wrap()` before the framework
  makes the tool.
- Parallel tool calls from one `AIMessage` in `ToolNode`, sync and async.
- The tool call id from LangGraph config metadata.
- Token usage from `usage_metadata` or `response_metadata.token_usage`, and the final message.
- Subgraphs and sub-agents in the same process, because the run follows the context.

What is not covered:

- Tools that the model provider runs itself, such as hosted search or code execution.
- A custom `BaseTool` subclass without a `func` or `coroutine` function. Wrap the function first.
- Streaming tools and token-level streaming output. The adapter covers the normal invoke path.

## OpenAI Agents SDK

The adapter wraps `FunctionTool` objects that `@function_tool` made. A wrapped tool keeps its name,
description and parameter schema. It records the model tool call id from the `ToolContext`.
The adapter records the tool under the name that OpenAI Agents gives it. If that name differs from
your function name, certify the agent again: drift reports the tool as changed.
`record()` reads `final_output` and the token usage from the `RunResult`.

The five lines that you need:

1. Install the extra: `uv pip install -e '.[openai-agents]'`
2. Import the adapter: `from plotarmor.adapters.openai_agents import record, wrap`
3. Wrap the tools before you make the agent: `tools = wrap(armor, tools, declare={"create_refund": {...}})`
4. Run the agent inside `with armor.run(...) as run:` and call `record(run, result, model="...")`.
5. Check the run with `armor.check(run, says={"create_refund": "I refunded {amount} for {order_id}."})`.

Run the example:

```sh
.venv/bin/python examples/openai_agents/example.py observe
.venv/bin/python examples/openai_agents/example.py guard
```

Expected output:

```text
refunds: 2
verdict: BLOCK
refunds: 1
verdict: PASS
```

The example uses `agents.testing.ScriptedModel`, which makes no network call and needs no key.

What is covered:

- Sync and async function tools through `Runner.run_sync()` and `Runner.run()`.
- Parallel tool calls from one model response.
- The tool call id from `ToolContext.tool_call_id`.
- Token usage and the final output through `record()`.
- Handoffs and sub-agents in the same process. Put the wrapped tools in each agent. The run follows
  the task context.

What is not covered:

- Tools that the model provider runs itself, such as `WebSearchTool`, `FileSearchTool`,
  `CodeInterpreterTool` and hosted MCP servers.
- An agent-as-tool made with `Agent.as_tool()`. Wrap the tools inside that agent instead.
- Streaming runs through `Runner.run_streamed()` and `run_events`.
- A `FunctionTool` that was not made with `function_tool`.
- A function tool that takes a `ToolContext` argument. Use a plain wrapper function around it.

## Anthropic SDK

The adapter wraps `@beta_tool` and `@beta_async_tool` objects. A wrapped tool keeps its name,
description, input schema and extras. Use the tool runner through `tool_runner()`, or use a
hand-written loop with `call()` or `acall()` for each `tool_use` block. Both paths record the
`tool_use` id. The adapter records the tool under the name that Anthropic gives it. If that name
differs from your function name, certify the agent again: drift reports the tool as changed.

The five lines that you need:

1. Install the extra: `uv pip install -e '.[anthropic]'`
2. Import the adapter: `from plotarmor.adapters.anthropic import acall, call, record, tool_runner, wrap`
3. Wrap the tools before the loop: `tools = wrap(armor, [create_refund], declare={"create_refund": {...}})`
4. For the tool runner, call `runner = tool_runner(run, client, ...)` inside `with armor.run(...) as run:`.
   For a hand-written loop, call `call(run, tool, block)` or `await acall(run, tool, block)`.
5. Call `record(run, *messages)` and then `armor.check(run, says=...)`.

Run the example:

```sh
.venv/bin/python examples/anthropic/example.py observe
.venv/bin/python examples/anthropic/example.py guard
```

Expected output with the default tool runner:

```text
refunds: 2
verdict: BLOCK
refunds: 1
verdict: BLOCK
```

The scripted client uses an `httpx2.MockTransport`. It makes no network call and needs no key.

The example refund tool returns JSON text, which is the form that the SDK tool runner expects.
Guard mode stops the second refund and returns the first answer. Its verdict is `BLOCK` because
`effect_id_field` reads an id from an object result in `read_back`, not from JSON text. The
hand-written loop has the same behavior. The tests check both the tool runner and the loop, sync
and async.

What is covered:

- `@beta_tool` and `@beta_async_tool` objects, sync and async.
- The tool runner with `stream=False`, and a hand-written loop with `client.messages.create()`.
- The `tool_use` id from the runner and from the manual loop.
- Several `tool_use` blocks in one reply, and parallel calls through `asyncio.gather()` with
  `acall()`.
- Token usage from each message and the final text through `record()`.
- Sub-agents in the same process, because the run follows the task context.

What is not covered:

- Tools that Anthropic runs on its servers, such as web search, code execution and hosted MCP
  servers.
- Streaming tool runner (`stream=True`) and eager streaming tools (`run_tools_eagerly=True`).
- Toolsets. Wrap the tools of a toolset with `wrap()`.
- The missing `effect_id_field` support for JSON text in `read_back`. This is a runtime gap, not an
  adapter gap.

## CrewAI

The adapter supports CrewAI 1.15.56 on Python 3.11 through 3.13.
It uses the current `crewai.tools.Tool`, `Agent.kickoff()` and `Agent.kickoff_async()` interfaces.
The [CrewAI tool documentation](https://docs.crewai.com/en/concepts/tools) describes function tools.

CrewAI and the pinned OpenAI Agents SDK cannot share one environment.
CrewAI requires `openai<3` and `httpx~=0.28.1`.
The OpenAI Agents SDK requires `openai>=3.48`.
The lock has separate dependency resolutions. The existing extra pins do not change.
Use a separate environment:

```sh
UV_PROJECT_ENVIRONMENT=.venv-crewai uv sync --locked --no-dev --extra crewai --python 3.13
CREWAI_DISABLE_TELEMETRY=true .venv-crewai/bin/python -m unittest tests.adapter_crewai
```

The tests use a small `BaseLLM` subclass with fixed responses.
They block network connections and use no key.
CI runs these tests separately from the other framework extras.
The `crewai` extra installs no CrewAI package on Python 3.14 or later.
Use Python 3.13 for this extra.

The five steps that you need:

1. Install `plotarmor[crewai]` in its own Python 3.13 environment.
2. Import `record` and `wrap` from `plotarmor.adapters.crewai`.
3. Pass your `@tool` objects to `wrap(armor, tools, declare=...)` before you create the agent or crew.
4. Execute the agent or crew inside `with armor.run(...) as run:`.
5. Call `record(run, result, model="...")` with the result of `kickoff()` or `await kickoff_async()`.

What is covered:

- Sync and async function tools, including CrewAI's conversion to `CrewStructuredTool`.
- Names, descriptions, argument schemas, result schemas and execution settings.
- Final text and token usage from `CrewOutput` and `LiteAgentOutput`.
- Parallel tool dispatch and helper agents in the same process.
- A lost answer followed by a retry, with one refund in guard mode.

CrewAI's ReAct actions have no model tool call id. The adapter records `None`, not an invented id.
Each call has a distinct PlotArmor call id, which connects its result to the call.
A custom dispatcher with a model call id can use `with run.calling(id):` around tool dispatch.

What is not covered:

- A custom `BaseTool` subclass without a `func` attribute. Wrap its function first.
- Streaming agent output and tools that a provider executes itself.
- Helpers in another process. They need a separate run and an explicit connection.

## AutoGen AgentChat

The adapter supports `autogen-agentchat==0.7.5` and its matching `autogen-core` package.
It uses `FunctionTool.run_json()` and `AssistantAgent.run()` from these installed packages.
The [AutoGen tool documentation](https://microsoft.github.io/autogen/stable/user-guide/core-user-guide/components/tools.html) describes this tool interface.

AutoGen requires `protobuf~=5.29.3`. The existing development environment locks `protobuf==7.37.1`.
The lock has a separate AutoGen resolution so the existing dependency pins do not change.
Use a separate environment without the development group:

```sh
UV_PROJECT_ENVIRONMENT=.venv-autogen uv sync --locked --no-dev --extra autogen
.venv-autogen/bin/python -m unittest tests.adapter_autogen
```

The tests use a small `ChatCompletionClient` subclass with fixed responses.
They block network connections and use no key.
CI runs these tests separately from the other framework extras.
The extra does not install a model provider or `autogen-ext`.
Install your own provider if your agent needs one.

The five steps that you need:

1. Install `plotarmor[autogen]` in its own environment.
2. Import `record` and `wrap` from `plotarmor.adapters.autogen`.
3. Pass your `FunctionTool` objects to `wrap(armor, tools, declare=...)` before you create the agent.
4. Execute `await agent.run(task=...)` inside `with armor.run(...) as run:`.
5. Call `record(run, result, model="...")` with the `TaskResult`.

What is covered:

- Sync and async function tools through `run_json()` and `run()`.
- Names, descriptions, argument schemas, return types and strict mode.
- The native `call_id` passed by `AssistantAgent` and `StaticWorkbench`.
- Run context in AutoGen's sync executor, without a change to native cancellation behavior.
- Token usage on each message and the final text or tool summary from `TaskResult`.
- Parallel tool calls and helper agents in the same process.
- A lost answer followed by a retry, with one refund in guard mode.

What is not covered:

- A custom `BaseTool` subclass without a Python function. Wrap its function first.
- Structured final output and streaming output. Record structured output explicitly with `run.final()`.
- Remote workbenches, tools that a provider executes itself, or helpers in another process.
- Serialized tools. Wrap them after you restore them.

## Shared adapter contract

`tests/test_adapter_contract.py` uses one scripted agent and one synthetic refund ledger.
Each framework dispatches the same tool calls through its native tool interface.
The CrewAI and AutoGen test modules select the same contract in their separate CI environments.
These explicit test modules do not enter the main test shards. They fail if their framework is absent.
The checks cover these behaviors:

- Calls and results retain their call ids and run id.
- A lost answer causes a retry. Guard mode prevents a second refund.
- Tool errors retain their error type and text.
- Parallel async calls and a helper agent retain the run context.
- Concurrent runs do not share tenant evidence, even when they use one event database.
- Final text and token usage enter the event record.
- `record()` rejects an agent result that nobody awaits.

The tool name in the framework remains the tool name in the event record.
This rule also applies when the Python function has a different name.
Run the shared checks with the framework extras installed:

```sh
.venv/bin/python -m unittest discover -s tests -p test_adapter_contract.py -v
```

## When it fails

| What you see | What it means | What to do |
|---|---|---|
| `ImportError` that names an extra | The framework package is not installed | Run `uv pip install -e '.[<extra>]'` |
| `... was called outside a run` | The tool ran outside `with armor.run(...)` | Start the agent inside the run block |
| The tool raises an exception | PlotArmor passes the same exception to the framework | Let the framework handle it as before |
| `WriteRefused` with `refuse_uncertain` | Guard mode cannot tell if the first write happened | Add a `read_back` to the tool |
| `BLOCK` with only `?` lines | Proof is missing | Follow the `->` lines in `print(report)` |
| A tool that the provider runs is not on record | PlotArmor cannot see provider-side tools | Do not use provider-side tools for writes |

Missing evidence never becomes a pass. Let `print(report)` show the reasons and what to do.

Owner of this page: the adapters lane.
