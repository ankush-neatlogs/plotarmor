# Assess an agent

```sh
plotarmor assess                       # the built-in support agent, as it is
plotarmor assess --guard --key my.pem  # the same with PlotArmor's guard, and a signed certificate
plotarmor assess --task email          # another task: one email to a customer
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

`DIR` holds everything: `report.txt`, `report.json`, all events and all records. The assessment has the hash of every record and of all events that it rests on, and `plotarmor show` works them out again each time. If one was changed or deleted, a PASS ends. For the price table and the cost it becomes a WARN, because a PASS does not need them.

The report calls a certificate signed only after it has checked the signature with `keys.json` in `DIR`. That is enough for your own directory. If you got the directory from somebody else, take their keys from them and use `verify` as in [certificates.md](certificates.md): whoever can change the certificate can change `keys.json` too.

`plotarmor verify DIR CERTIFICATE_ID` checks one signed certificate in your own `DIR`. It prints the state and the reason, and exits 0 for `valid` and `not_certified`, 1 for another answer, and 2 when it cannot find or check the certificate. Signatures need the extra package: `uv pip install -e '.[sign]'`. Without it, the command exits 2 with state `not_checked` and prints this install command. A revoked certificate still exits 1 with state `revoked`. If any revocation record in `DIR` cannot be read, or one that names this certificate is from another project or assessment, the state is `revocation_unknown` with exit 1. **A revocation that somebody deleted leaves no trace:** `DIR` then looks as if nobody had ever revoked. Keep revocations where only you can write, or ask your store with `certificate.revocations_of`. It reads `keys.json` from `DIR`, so it does not prove a certificate from somebody else.

## The email task

Without the guard, some customers get the same email twice. With it, one case is left and the result is still BLOCK: the network delivers one call to the tool twice, below PlotArmor. The email tool takes no idempotency key, so nothing can recognize the second delivery. The report says so.

## Your own agent

`--agent MODULE:NAME` names an `AgentAdapter`, or a function that makes one. `InProcessAgent(version, function)` turns a Python function into one. A fresh agent is made for each run if NAME is a function.

`--scenario FILE` is a task as JSON (`schemas/scenario.schema.json`) for the fake systems in `plotarmor.sandbox`. Its own faults are not used: this command chooses them. An agent that does not report its tokens has an unknown cost, and gets a WARN at best.

## Not covered yet

- An agent that does the work and tells the customer nothing can pass. The Claims line says that no final claim was made.
- One task for each assessment. Several scenarios need several runs of the command.
- Tools outside the fake systems. Test these with `plotarmor toolcert`.
- An agent that says it did something and called no tool is blocked, but its statement is `open` and not false: nothing was read back from a tool that nobody called.
- Intervals. The shares are those of the recorded runs, with their number beside them.
