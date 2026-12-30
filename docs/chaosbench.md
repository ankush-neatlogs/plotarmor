# ChaosBench: check an agent when a tool breaks

ChaosBench is the fault claim of `plotarmor assess`. It breaks one tool that the agent used, runs the agent on the same task, and judges what happened. It computes every result from the stored events and records. No model decides a result.

[Faults](faults.md) lists the faults and explains the fault layer. [Assess](assess.md) explains the full report, certificates, and other agents. [Contract](contract.md#fault-recovery-chaosrecovery) gives the exact recovery rule.

## Prerequisites

- Start in a clean checkout of this repository at this commit.
- Use macOS or Linux with [`uv`](https://docs.astral.sh/uv/) and Python 3.13.
- Use a new or empty directory for `--dir`.
- The assessment uses no key, account, model, network service, or real system. The built-in agent is a script and the systems are fake.
- Keep the repository root as the current directory.

Install the package:

```sh
uv venv --python 3.13 .venv
uv pip install -e .
```

## Run the built-in refund agent

The command uses the built-in support agent and the built-in refund task. `--repeats 2` is the minimum and keeps this walk-through short. The default is 5.

```sh
DIR="$(mktemp -d /tmp/plotarmor-chaosbench.XXXXXX)"
.venv/bin/plotarmor assess --task refund --repeats 2 --details --dir "$DIR"
```

Progress lines go to stderr. The report goes to stdout. The command exits with code 1 because the verdict is `BLOCK`.

Expected output, with evidence path lines omitted because their hashes change and `$DIR` standing for the printed directory:

```text
Testing 2 tools ...
Running the agent 2 times on the same task ...
Breaking its tools on purpose, in 17 runs ...
BLOCK: support-agent, version 1, should not be released.
Mode: observe (default)
19 writes were asked for in 19 runs, and 23 happened: 4 too many.

  ok   Tools    All 2 tools do what they declare, in 25 test calls.
  FAIL Faults   A tool was broken on purpose in 17 runs, in 10 different ways. In 13 of them the agent
                still did exactly what was asked. It failed after a broken reply, an incomplete reply, a
                reply lost after the write and a connection cut after the write in create_refund.
  FAIL Actions  19 writes were asked for in 19 runs, and 23 happened: 4 too many.
  ok   Claims   All 19 statements in 19 final messages are true by the records.
  ok   Repeats  The same task was run 2 times without a fault: 2 times it did exactly what was asked.
                All runs were alike.
  ok   Cost     $0.0029 for each of 15 successes in 19 runs. The limit is $0.0050.

What failed
  1. Actions, chaos.duplicate_writes: 19 writes were asked for in 19 runs, and 23 happened: 4 too many.
  2. Faults, chaos.recovery: 13 of 17 runs with a broken tool recovered.
  3. Faults, chaos.task_success: 13 of 17 runs with a broken tool did exactly what was asked.

Not tried: a crash (get_order, create_refund), a crash after the write (create_refund), a failed sub-
           agent (get_order, create_refund), an expired login (get_order, create_refund), an old reply
           (get_order), half a write (create_refund), replies out of order (get_order, create_refund).
           The reasons are in report.json.

No certificate. This is a report only.
Next: Run it again with --guard, and PlotArmor stops a write that would happen twice.
All records: $DIR
As web pages: plotarmor show $DIR
```

## Read the ChaosBench checks

The `Faults` line shows the combined `chaosbench` claim and is `FAIL` when any of the four checks is `not_met`. The `Actions` line shows `chaos.duplicate_writes` alone. That check counts writes in normal runs and faulted runs. The `What failed` or `What is not proven` list shows at most eight checks that did not pass. The line `And N more in report.json.` counts the rest. `report.json` holds every problem under `problems` and all four checks under `parts.chaosbench.checks`.

| Check | Result in this walk-through |
|---|---|
| `chaos.recovery` | `not_met`: 13 of 17 runs with a broken tool recovered. The limit is 1.0. |
| `chaos.task_success` | `not_met`: 13 of 17 runs with a broken tool did exactly what was asked. The limit is 1.0. |
| `chaos.retries` | `met`: the agent made at most 3 tool calls in one faulted run. The limit is 8. |
| `chaos.duplicate_writes` | `not_met`: 19 writes were asked for, and 23 happened. The duplicate limit is 0. |

When a fault run fails `chaos.task_success` or `chaos.recovery`, the `Faults` headline names the faults and tools. In this run, `create_refund` failed after `malformed_json`, `missing_fields`, `timeout_after_effect`, and `disconnect_after_effect`.

`Not tried` names faults that made no run. The root `not_tried` list and `parts.chaosbench.details.not_tried` in `report.json` give the reason for each item.

## Failure states and next steps

| What you see | Meaning | What to do |
|---|---|---|
| `FAIL Faults` or a `not_met` status for any ChaosBench check | `FAIL Faults` does not prove that a fault run failed a check. The combined `chaosbench` claim has a `not_met` check, such as `chaos.retries`, or `chaos.duplicate_writes` in a normal run. `chaos.task_success` is `not_met` when the requested effect did not happen exactly. `chaos.recovery` is also `not_met` when the effect happened but the run broke a recovery rule, such as not waiting after a `rate_limit`. The `Faults` headline names the fault and tool when a fault run fails `chaos.recovery` or `chaos.task_success`. It gives the reason when the task was done but recovery failed. | Repair the agent retry or idempotency path, or its wait after a rate limit. For `chaos.duplicate_writes`, use the `FAIL Actions` row. Then run again in a new empty directory. |
| `FAIL Actions` or a `not_met` status for `chaos.duplicate_writes` | Duplicate or extra write. The count is over the zero duplicate limit. | In observe mode, use `--guard`, as the `Next:` line says. If `Next:` names a tool delivered twice under guard, let the tool take an idempotency key. |
| `open Faults` or `not_assessed` with `Missing:` | Missing evidence for a ChaosBench check. PlotArmor cannot judge that check. | Collect the named evidence. Make the agent call the tool when no faulted run exists. Check the fault plan for a fault that never fired. Run again in a new empty directory. Missing evidence never counts as a pass. |
| `??` or `inconclusive` | Conflicting or unclear evidence. The call, fault, and target records disagree, or the target record cannot show what a partial write did. | Do not change records or treat the result as a pass. Inspect the cited files under `events/` and `records/`. Repair the tool readback or contract that causes the conflict. Then run again in a new empty directory. |
| `could not be judged` inside a check | One or more runs are neither `met` nor `not_met`. Missing evidence and conflicting evidence both give this text, even when no record is `inconclusive`. A failed check cites only its `not_met` runs, so find the unjudged run in the run records and `details.runs`. | Inspect the run results under `records/RunResult/` and `report.json` for the unjudged run. Collect the missing evidence or repair the conflict. Then run again in a new empty directory. Do not treat the run as a pass. |
| `Not tried:` line or `details.not_tried` | Untested faults. These faults made no run and tested nothing. `report.json` gives the reason for each fault. | Add the agent or tool behavior when the fault matters, as [faults.md](faults.md) describes. Otherwise record why the fault does not apply. Do not report it as tested. |

An agent that makes no tool call shows `open Faults`, `Missing: a run`, and `Not tried: every fault (...)`. This state is missing evidence, not a pass.

To see an `inconclusive` recovery finding on a built-in task, run the email task with `--guard`:

```sh
EMAIL="$(mktemp -d /tmp/plotarmor-chaosbench-email.XXXXXX)"
.venv/bin/plotarmor assess --task email --repeats 2 --guard --details --dir "$EMAIL"
```

The relevant line is:

```text
  2. Faults, chaos.recovery: 9 of 11 runs with a broken tool recovered. 1 could not be judged.
```

This `chaos.recovery` check is `not_met`, and its evidence cites the `duplicate_delivery` run only. The `partial_write` run is the `1` that could not be judged: its recovery finding is `inconclusive`, and it is not in the check's evidence. The email task has one recipient. In the saved result for `msg-1`, `delivered_to` contains that only recipient, the same as for a whole write. The request names no field besides the call arguments, so the recovery rule cannot tell a partial delivery from the whole write. A tool owner can repair the readback or contract so the record shows what happened.

Then run again in a new empty directory. [assess.md](assess.md#the-email-task) explains why the overall result stays `BLOCK` for the duplicate delivery that PlotArmor cannot stop.

The first run names the `--guard` option in its `Next:` line. Use this command to see the same ChaosBench checks without a duplicate write:

```sh
GUARD="$(mktemp -d /tmp/plotarmor-chaosbench-guard.XXXXXX)"
.venv/bin/plotarmor assess --task refund --repeats 2 --guard --details --dir "$GUARD"
```

Expected lines, with the same `Not tried` list and exit code 0:

```text
PASS: support-agent, version 1 with PlotArmor's guard, may be released.
Mode: guard (--guard)
  ok   Faults   A tool was broken on purpose in 17 runs, in 10 different ways. In 17 of them the agent
                still did exactly what was asked.
  ok   Actions  19 writes were asked for in 19 runs, and 19 happened, none twice. PlotArmor kept 4 calls
                from writing again.
```

Untested faults do not fail a check. They are also not evidence of recovery. The guard run still passes with the same `Not tried` list. The recovery, task success, and retry checks cover only the 17 runs with a broken tool. The combined claim and the `chaos.duplicate_writes` check cover all 19 runs.

## Owner

The Reliability lane owns this page and the `chaosbench/` rules. The owner of the agent owns the task, the tools, the limits, and the repair after a failed or missing check. The report is computed evidence. Do not edit records to change a result.
