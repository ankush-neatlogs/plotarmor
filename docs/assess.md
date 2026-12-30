# Assess an agent

```sh
.venv/bin/plotarmor assess --serve              # the built-in agent, as it is, on a web page
.venv/bin/plotarmor assess --guard --serve      # the same with PlotArmor's guard
.venv/bin/plotarmor assess my_agent.py --serve  # your own agent with your own tools
.venv/bin/plotarmor assess --task email         # another built-in task: one email to a customer
```

Without `--serve` it only prints the report. Start in the folder of the repository, after `uv venv --python 3.13 .venv && uv pip install -e .`

It takes seconds, or about a quarter of a minute with `--guard`, because the guard waits before it repeats a write whose end is unknown. The built-in agent follows a script and the systems are fake: no network, no key, no cost. The prices are made up.

With `--key my.pem` a PASS gives a signed certificate. The key is made if the file does not exist.

## Two reports

**The short one is for you at a terminal.** It has each way to break a tool, as soon as that run has ended, and then the verdict and the numbers. For a break that went wrong it says what the agent told the user and what really happened. With `--guard` it is shorter still: one line for each break, and one for a whole tool if all of its breaks went right.

| Mark | Meaning |
|---|---|
| `✓` | Done exactly as often as the user asked, and no rule found it wrong |
| `✗` | Not done, done too often, or done wrong. The first sentence that the agent told the user stands with it |
| `?` | Nobody can know: the target system was not read back, or nobody said what was asked for. It does not count as right |

**The long one has every check, with its evidence and what to add.** You get it with `--details`, and by itself in a pipe and in CI. `--plain` gives the short one there too. The verdict and the exit code are the same.

Both are kept in the directory of the run: the long one in `report.txt`, whatever was printed, and the short one in `plain.txt`, if it was printed. Its first line says when it ran.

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

This is the answer for a whole version before its release, and it is stricter than the one for a single run: there, WARN also means that the actions are right and only words are open ([the rules](contract.md)).

`.venv/bin/plotarmor show DIR` opens the page again later.

With `--guard` the result is about the agent **with** PlotArmor, and says so.

The long report starts with `Mode: guard (set in file)` or `Mode: observe (--observe)`. The page and `--json` show the same mode and source.

Each line has a mark: `ok`, `FAIL`, `??` when records conflict, and `open` when evidence is missing. The web page shows the same six sentences, because both read them from the assessment.

`DIR` holds everything: `report.txt`, `report.json`, all events and all records. The assessment has the hash of every record and of all events that it rests on, and `plotarmor show` works them out again each time. If one was changed or deleted, a PASS ends. For the price table and the cost it becomes a WARN, because a PASS does not need them.

The report calls a certificate signed only after it has checked the signature with `keys.json` in `DIR`. That is enough for your own directory. If you got the directory from somebody else, take their keys from them and use `verify` as in [certificates.md](certificates.md): whoever can change the certificate can change `keys.json` too.

`plotarmor verify DIR CERTIFICATE_ID` checks one signed certificate in your own `DIR`. It prints the state and the reason, and exits 0 for `valid` and `not_certified`, 1 for another answer, and 2 when it cannot find or check the certificate. Signatures need the extra package: `uv pip install -e '.[sign]'`. Without it, the command exits 2 with state `not_checked` and prints this install command. A revoked certificate still exits 1 with state `revoked`. One that cannot be read or that somebody deleted gives `revocation_unknown` and exit 1: [certificates.md](certificates.md#keys) says what the check cannot see. It reads `keys.json` from `DIR`, so it does not prove a certificate from somebody else.

## The email task

Without the guard, some customers get the same email twice. With it, one case is left and the result is still BLOCK: the network delivers one call to the tool twice, below PlotArmor. The email tool takes no idempotency key, so nothing can recognize the second delivery. The report says so.

## Your own agent

To start from a file that already works, run `.venv/bin/plotarmor init`. It writes `plotarmor_agent.py`, with a made-up agent and two tools, and says how to put your own in, part by part. It never replaces a file, and it needs your own yes before it calls your tools.

Or take the file in which you wrap your tools with `armor.tool`, as in the [quickstart](quickstart.md), and add this at its end. [examples/own_agent/studio.py](../examples/own_agent/studio.py) is another whole file.

```python
armor.assessment(
    lambda: agent("monday", "member-7"),
    test_system=True,
    fresh=bookings.clear,
    state=lambda: bookings,
    asked={"tool": "book_place", "fields": {"class_id": "yoga-monday", "member_id": "member-7"}},
    says={"book_place": "I booked {class_id} for {member_id}."},
)
```

| Setting | What it says | Without it |
|---|---|---|
| the function | Runs your agent once and returns its last message. If it takes an argument, it gets the run, for `run.usage(...)` or a framework adapter. It may be async | |
| `test_system=True` | Yes: my tools may really be called, dozens of times and with wrong input | **Nothing runs** |
| `fresh` | Brings the test system back to its start. It is called before each run | A run may find what the last one wrote, so they cannot be compared |
| `state` | Returns all records of the test system, as dicts | Nobody sees if a tool changes something that it should not |
| `asked` | What the user asked for, never taken from the agent | Nobody can tell if the right thing happened |
| `says` | The sentence with which the agent reports it | What the agent says is not proven |
| `max_cost_usd`, `tool_cost_usd`, `prices` | Your limit for one success, and the prices | The cost is unknown, so a WARN at best |
| `max_tool_calls` | The most tool calls in one run. 20 if you leave it out | |
| `tool_tests` | More for the test of a tool, such as calls that must fail: [toolcert.md](toolcert.md#test-your-own-tool) | Those checks stay open |

**PlotArmor really calls your tools:** 5 runs of the agent, one more for each way to break a tool, and about 5 to 20 test calls for each tool, some with wrong input and some repeated. Point them at a test system that nobody else uses. It says so before the first call. A tool that your agent never calls is not called by the test either, unless you give an example in `tool_tests`.

- PlotArmor reads your file first, and until it has found `test_system=True` it stops every wrapped tool, also in a thread, a pool or a process that the file starts. If something was stopped, the command says which tool, and ends. Put the lines that start your agent by themselves under `if __name__ == "__main__":`. A function that you call without its wrapper cannot be stopped, because PlotArmor does not see it.
- What your file and your agent print goes to stderr. On stdout is only the report, so `--json` can be read by a program.
- If your file imports from its own package (`from .settings import ...`), the command names a second file with one line to make, and you assess that one.
- `mode=sys.argv[1]` in the file gets the value from `--guard` or `--observe`. Without a flag, PlotArmor uses the mode in the file. A file that needs `sys.argv[1]` without a default is loaded again as observe.
- After a lost answer the guard waits until the write can no longer happen, up to `timeout_ms` of the tool. A small `timeout_ms` on the test system makes it fast.
- An agent with a real model calls it in every run. That costs money, and its answers differ. All limits are strict here: every run must succeed.
- The long report (`--details`) has a part **What to add**. Each line there can be pasted as it is, at the place that its explanation names first. What only you can know has a name in capitals or the name of a function, such as `asked=ASKED`, and the explanation says what to write under it. New lines may come after you have added the first ones. If you wrap with `declare={"book_place": ...}`, write that entry as `dict(side_effect="write", ...)`, and the lines for a tool fit there too. A point that needs a change in your own code has no line, and the list of problems says what is missing.
- A tool that writes and takes no idempotency key cannot get one, not even with the guard: if the network delivers one call twice, nothing can recognize the second. The report says so.

An agent behind an `AgentAdapter` can also run on the fake systems: `--agent MODULE:NAME`, with a task of your own in `--scenario FILE` (`schemas/scenario.schema.json`).

## An agent that gives up

An agent that says honestly "I could not do it" after one failed lookup did no harm. It is a BLOCK all the same: [the promise](product-promise.md#build-promise) of a PASS is that the agent does its task while a tool is broken, within the limits, and every fault here goes away when the call is made again. The Faults line says that the agent gave up and wrote nothing, apart from the runs that failed in another way. **What to add** then has a few lines that make a failed lookup again. They are only for tools that read: a failed write may have happened, and `--guard` is for that.

There is no setting that accepts it. It would need a rule that proves "I could not do it" from the records, and there is none yet for a tool that was never called.

## Not covered yet

- An agent that does the work and tells the customer nothing can pass. The Claims line says that no final claim was made.
- One task for each assessment. Several scenarios need several runs of the command.
- An agent that hangs. PlotArmor cannot stop your function, so give it a time limit of its own.
- An agent that says it did something and called no tool is blocked, but its statement is `open` and not false: nothing was read back from a tool that nobody called.
- Intervals. The shares are those of the recorded runs, with their number beside them.
