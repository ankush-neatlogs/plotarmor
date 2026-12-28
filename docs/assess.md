# Assess an agent

```sh
plotarmor assess                       # the built-in support agent, as it is
plotarmor assess --guard --key my.pem  # the same with PlotArmor's guard, and a signed certificate
plotarmor assess --serve               # and show the report as web pages
```

It takes seconds, or about a quarter of a minute with `--guard`, because the guard waits before it repeats a write whose end is unknown. The built-in agent follows a script and the systems are fake: no network, no key, no cost. The prices are made up.

`--serve` and `plotarmor show DIR` need the pages once: `cd web && npm ci && npm run build`.

## What it does

1. **Tools:** calls each tool on purpose and compares it with its definition.
2. **Repeats:** runs the agent 5 times on the same task (`--repeats`), each time with a fresh agent and fresh systems.
3. **Faults:** runs it once more for each way in which a tool that it used can break. The report lists what was not tried and why.
4. **Actions:** counts every write in the target system against what was asked for.
5. **Claims:** holds each statement of the final messages against the records.
6. **Cost:** adds up all runs, with retries and failures, for each success.

The limits are fixed before the first run. By default every run must do exactly what was asked, no write may happen twice, and a run may cost at most 20% more than another. The cost limit is that of the scenario.

## The answer

| Result | Meaning | Exit code |
|---|---|---|
| PASS | Every required check was met. You get a certificate, signed if you gave a key | 0 |
| WARN | Only the cost is over its limit or unknown. You get a baseline, which is not a certificate | 0 |
| BLOCK | Something failed or could not be proven. You get the report only | 1 |
| | It could not be decided, and stderr says why | 2 |

With `--guard` the result is about the agent **with** PlotArmor, and says so.

Each line has a mark: `ok`, `FAIL`, `??` when records conflict, and `open` when evidence is missing. The web page shows the same six sentences, because both read them from the assessment.

`DIR` holds everything: `report.txt`, `report.json`, all events and all records. `plotarmor show` checks the files again each time. If one was changed or deleted, its check is open and a PASS ends.

## Your own agent

`--agent MODULE:NAME` names an `AgentAdapter`, or a function that makes one. `InProcessAgent(version, function)` turns a Python function into one. A fresh agent is made for each run if NAME is a function.

`--scenario FILE` is a task as JSON (`schemas/scenario.schema.json`) for the fake systems in `plotarmor.sandbox`. Its own faults are not used: this command chooses them. An agent that does not report its tokens has an unknown cost, and then the report is open there.

## Not covered yet

- One task for each assessment. Several scenarios need several runs of the command.
- Tools outside the fake systems. Test these with `plotarmor toolcert`.
- An agent that says it did something and called no tool is blocked, but its statement is `open` and not false: nothing was read back from a tool that nobody called.
- Intervals. The shares are those of the recorded runs, with their number beside them.
