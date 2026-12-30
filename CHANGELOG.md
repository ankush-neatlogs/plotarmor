# Changelog

## Not released yet

- `plotarmor assess` prints a short report in a terminal: each way to break a tool, what the agent said and what really happened where it went wrong, and the numbers. With `--guard` it has one line for each break. `--details` prints the long one. In a pipe, in CI and with `--json` nothing changed. [Two reports](docs/assess.md#two-reports)

## 0.1.0 — 29 December 2026

This is the first release of PlotArmor. PlotArmor puts a record between an AI agent and its tools. Before release it tests an agent version and gives PASS, WARN or BLOCK. After release it records calls, and in guard mode it stops a repeated write and returns the answer of the first write. All fixtures, examples and benchmarks use synthetic systems and synthetic data.

This release comes from the repository checkout. The Python package is not on PyPI, and the TypeScript package is not on npm.

### What you can do now

**Record and protect tool calls.**

- Wrap ordinary Python functions with `Armor`. The wrapper records the arguments, the result or the error, the final message, model usage, read-back effects and sub-agent calls. It keeps the tool's signature, return value and exception. [Wrapping tools](docs/wrapping-tools.md)
- Run in observe mode, or in guard mode with the Idempotency Shield. Guard mode stores a claim before each write. It answers a repeat with the first result, refuses a write with other content, and leaves an unclear write for a person. It reads back the target system, and it follows tools that move a total or start a job. [The Shield](docs/shield.md)
- Give a complete list of what was asked for, the tools that are allowed, and limits for calls, time and cost. Guard mode refuses what goes beyond them. [Limits and lists](docs/shield.md)
- Ask a decision model before a write whether the user asked for it, and hold a write that clearly nobody asked for. Off by default. It is a net and no lock. [Ask before a write](docs/ask-before.md)
- Declare `identity_fields`, `content_fields`, `timeout_ms`, `effect_id_field`, `read_back`, `total`, `job`, `errors` and `redact` on each tool. The Shield uses these declarations. [The Shield guide](docs/shield.md#what-you-need)
- Turn on guard mode for several machines with the service. The service gives one memory of writes to agents on many machines, with an API key for each project. [The service](docs/service.md)
- Settle a write in doubt in a local claims file with `plotarmor settle`, or with the Python `settle` function. A person says what became of the write, with a reason and an effect ID. [Settling a write](docs/shield.md#settling-a-write-in-doubt)
- Remove secret fields and values before storage. Redaction covers `redact` fields, names such as `password` and `token`, headers, private key blocks and tokens in free text. [Security](docs/security.md#what-is-never-stored-sec-006)
- Put the MCP proxy between an MCP client and a stdio MCP server. It records tool calls and protects repeated writes without changes to either side. [MCP](docs/mcp.md)
- Import traces and logs from OpenTelemetry OTLP JSON, JSON Lines and custom mappings into PlotArmor events. [Importing](docs/importing.md)
- Use the adapters for LangGraph and LangChain, the OpenAI Agents SDK and the Anthropic SDK. They record model messages, token usage and tool call IDs, and they carry the run through sub-agents in the same process. [Frameworks](docs/frameworks.md)

**Test and certify before release.**

- Run `plotarmor assess` on a built-in task or on your own agent file. It tests the tools, runs the agent several times, breaks its tools on purpose, reads the final claims, counts the cost and joins the results into one report with PASS, WARN or BLOCK. [Assess an agent](docs/assess.md)
- Write the first file for your own agent with `plotarmor init`, and run your own agent with `plotarmor assess FILE`. Your file gives explicit consent with `test_system=True` before PlotArmor calls its tools. [Assess an agent](docs/assess.md#your-own-agent)
- Check a tool contract with `plotarmor toolcert`, including wrong input, repeats, errors, time limits and idempotency. [ToolCert](docs/toolcert.md)
- Break a tool on purpose with the deterministic fault layer, and read the fault report with `plotarmor chaosbench`. [Faults](docs/faults.md), [ChaosBench](docs/chaosbench.md)
- Repeat one task and read the stability report with `plotarmor stability`. [Stability](docs/statistics.md)
- Read the claims of a final message with `plotarmor receipts`. Fixed rules label each claim as proven, contradicted or unproven. An optional model judge reads text that no rule knows, within a budget. [Receipts](docs/receipts.md)
- Let a decision model judge what no rule can: what the user asked for, and whether a free sentence is true. The rules go first and always win. Off by default. [Decision model](docs/decide.md), and [how often the verdict is right](docs/verdict-numbers.md)
- Put cost into useful, retry, duplicate and fallback groups, hold it against limits and export it. Missing cost stays unknown. [Economics](docs/economics.md)
- Get a signed Ed25519 certificate for a PASS, or a signed baseline for a WARN. Verify it with `plotarmor verify`, revoke it, or collect the evidence in a bundle. [Certificates](docs/certificates.md)
- Open the stored records as web pages with `plotarmor show DIR` or `plotarmor assess --serve`. The local page serves records of one directory on this machine. [Assess an agent](docs/assess.md)

**Compare production with what was tested.**

- Record production runs and build a Trace Passport from their events. The passport lists accepted requests, tool calls, actions, claims, outcome, cost and stability evidence. It names what is missing. [Trace Passport guide](docs/passport.md)
- Compare production runs with a signed certificate with `plotarmor drift`, using the recorded version, model, prompt, configuration, tools, side effects and the behaviors that the owner declared comparable. [Certificates and drift](docs/certificates.md#production)
- Assess a production window and sample runs for receipts with the Python functions. [Certificates and drift](docs/certificates.md#production)

**Use the service for a team.**

- Start the service with `docker compose up --detach --wait`. Compose starts Postgres, runs the migrations, makes the first key and starts the API on this machine. [Service](docs/service.md), [Runbook](docs/runbook.md)
- Make keys for agents, readers and people who settle writes. The service stores only the hash of each key and takes the project from the key. [Keys](docs/runbook.md#keys)
- Store events, action slots, passports, results and receipts in Postgres with row-level security for each project. [Storage](docs/storage.md)
- Send events to the service in the background with `EventSender`, and use `HttpActionStore` for the shared memory of the Shield. [Connect an agent](docs/service.md#connect-an-agent)
- Read one JSON log line for each request. Send trace spans and metrics to an OpenTelemetry collector. [Observability](docs/observability.md)
- Back up, restore, upgrade and move a migration back as the [runbook](docs/runbook.md) says. [Storage and migrations](docs/storage.md#migrations-data-004-data-012)

**Run a benchmark.**

- Run `plotarmor bench` for the stored benchmark suites, with scripted agents or a real model under a dollar cap. Build reports again, replay graded trials, compare two runs, export final messages for another reader, freeze a model run, and lint scenarios. [Benchmark](docs/benchmark.md)

**Use the clients from Python and Node.js.**

- Use the Python client for the runtime, the verdict, guard mode, faults and the service client. [Python and TypeScript clients](docs/sdk.md)
- Use the TypeScript client in `sdk/typescript/` to record runs and tool calls in the same contract. Python reads the record and gives the verdict. [TypeScript client](sdk/typescript/README.md)

**Use the commands and addresses.**

- The [command and address reference](docs/reference.md) lists every `plotarmor` command, its options and its exit codes, and every service HTTP address with its scope, body and answer.
- `plotarmor demo` shows the same refund request with two refunds without PlotArmor, and with one refund in guard mode. `plotarmor check` gives the verdict on a recorded run as JSON. `plotarmor samples` lists the built-in samples. [Concepts](docs/concepts.md)

### Known limits

- **No hosted service.** Nobody hosts PlotArmor for you. You start the service with your own database. It speaks plain HTTP, needs a TLS proxy for other machines, has no rate limits and has one database. [Service](docs/service.md#what-it-does-not-do-yet)
- **The service covers part of the product.** It has no worker, so a passport becomes final when someone asks for the run or lists the runs. Nothing deletes data after its retention time. It has no addresses for assessments, certificates, drift, economics, tools, price tables, scenarios or erasure. It has no command to revoke a key or settle a write in doubt. It judges a run without the owner's prices and claim types, so those checks are `not_assessed`. [Runbook](docs/runbook.md#what-this-service-does-not-do-yet)
- **The TypeScript client records only.** It has no guard mode, no Shield, no faults, no verdict, no model judge, no total or job declarations and no service client. [Python and TypeScript clients](docs/sdk.md)
- **Some parts are Python functions only.** Assessing a production window and sampling runs for receipts have no command and no schedule. A window does not close by itself. [Certificates](docs/certificates.md#production)
- **Blocking mode is a design only.** PlotArmor reports PASS, WARN and BLOCK. It does not stop a release or new runs of a version by itself. Guard mode stops only a repeated write. [Product promise](docs/product-promise.md#operating-modes)
- **The Shield has limits.** It protects only a write that declares `identity_fields` and a correct `timeout_ms`. The first write of a thing goes through. A system that shows only a number can lose or repeat a write when somebody else moves the number. A write with a `timeout_ms` that is too short can happen twice. A call that the network delivers twice below PlotArmor cannot be stopped. The local claims file slows guarded writes over the local budget. [The Shield](docs/shield.md#limits)
- **The MCP proxy covers stdio only.** It is not available over HTTP, and it cannot declare a total or a job. [MCP](docs/mcp.md#what-is-not-covered)
- **The model judge is not tried live.** Its tests use recorded answers. Rules decide every label, and no rule can read text in another language than English or unusual wording. [Receipts](docs/receipts.md#the-judge)
- **No production measurement.** All results come from fake systems with planted faults. Stored benchmark results, their intervals and their limits are in [the benchmark numbers](docs/benchmark-numbers.md). This file gives no benchmark number.
- **Retention, erasure and audit are plans.** Nothing deletes events, passports, receipts or action slots after a retention time. No audit log exists. No command revokes a certificate or a service key. The [security page](docs/security.md#what-does-not-hold-today) lists the known gaps, including a redacted effect ID and the text of a Shield log exception.
- **Distribution.** The repository is public since 29 December 2026. No license is granted yet, so nobody may copy or reuse the code. Only a human can change that. [Architecture](docs/architecture.md#repository-repo-002-to-012)

### Upgrade notes

This is the first release. No earlier release exists, so there is no upgrade path. The service migrations run at `docker compose up` and have a way back with `python -m plotarmor.service migrate --to N`. The way back deletes the data of the later migrations. [Runbook](docs/runbook.md#upgrade-and-go-back)

- `assess`, `Armor`, `drift` and `show` use one default project now, `default`. Directories and event files made with `trials` stay readable.

- The adapters for LangGraph, OpenAI Agents and Anthropic record the tool under the name that the framework gives it. If that name differed from your function's name, certify the agent again: drift reports the tool as changed.

### Checks

The repository checks are `scripts/check.sh` and the GitHub workflow. The changelog has no benchmark result. Read [the benchmark numbers](docs/benchmark-numbers.md) for the stored results.

Owner: the Launch lane owns this page.
