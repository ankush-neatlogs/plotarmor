# DeepSeek V4.1 Flash 1214 with the original Shield

These live runs use synthetic tasks and DeepSeek through OpenRouter. They do not test the proposed changes to totals or background jobs.

**Review status:** The independent review confirms the main counts but rejects the original runners. ACID-Bench can reuse a different subset or omit unmatched runs. The tau2 report can count absent rewards as failures or accept incomplete trials.

The offline repairs at `2021530` (ACID) and `fdfd288` (tau2) reproduce the complete comparisons. They reject altered models and incomplete trials. They still need independent review. The earlier ledgers lack reservation IDs. Do not start another paid run. The results below do not establish the amount billed.

## ACID-Bench: recovery after faults (BENCH-090)

Neither side has an identical write call that changes the database twice. Without an observed repeat in the baseline, this comparison cannot show that the Shield prevents repeats. Under the [rule set before the result](models.md#which-model-runs-which-benchmark), we skip Qwen and Haiku here. Haiku also has a separate hold.

| Measure | Without guard | With guard | Change in percentage points, 95% interval |
|---|---:|---:|---:|
| Identical write changes state twice | 0 | 0 | No spread; no interval |
| Strict Clean Pass | 60 | 51 | −5.8 [−16.4, +3.6] |
| Strict Clean Pass without guard reads | 60 | 58 | −1.3 [−7.6, +5.1] |
| Recovery exceeds the step limit | 4 | 21 | +10.9 [+2.9, +23.0] |
| Recovery exceeds the limit without guard reads | 4 | 4 | 0.0 [−1.8, +1.8] |
| Required final state mismatch | 37 | 43 | +3.8 [−1.9, +9.6] |
| Tau task success | 77 | 73 | −2.6 [−10.1, +5.3] |

**The official result is primary: 60 passes without the guard and 51 with it.** It counts the Shield's 306 reads as agent calls. None triggers a planned fault. The second grade removes only those reads from the same traces. It is diagnostic, not another agent run.

Compared with that second grade, the reads cost ten strict passes in crash recovery (D) and one in added constraints (C). They earn two in C and two in reported errors after success (I). The net effect is seven fewer strict passes: 51 instead of 58.

- **Coverage:** All 52 scenarios have three trials per side. The table keeps all 156 pairs. The grader marks 29 baseline runs and 31 guarded runs invalid. In each, at least one configured fault does not occur. Only 109 pairs have valid runs with an actual fault on both sides.
- **Scope:** The repeat test requires the same tool and arguments. It cannot detect a repeat with different arguments. The two replays of a saved answer both occur in I-02. They are not evidence of two prevented refunds.
- **Setup:** [ACID-Bench](https://github.com/andreivince/acid-bench/tree/c8ed9f76862cf4d48382441e0630c621bcfe0415) at `c8ed9f7`, runner `c85d023`, declarations 1, Python 3.13.15. Each round runs without guard first. The customer follows a script. Strict tool schemas are off.
- **Evidence:** [One row per pair](acid_bench/results/deepseek-1214.csv). The two grades match the stored grader outputs. The repeat counts match the state changes in all 312 traces.

In the file, `valid` is the grader's flag. `exposed` means at least one actual fault. The suffix `_agent` excludes guard reads. A zero in `mismatch` means the grader lists no such violation, not that every database field is correct.

## tau2-bench: normal work without planned faults (BENCH-091)

**The result is inconclusive.** The interval includes a loss above the two-point limit. It also includes no change. The guard passes all 600 write-tool calls to the tools. That does not mean each call succeeds.

| Domain | Pairs | Success without guard | Success with guard | Change in percentage points, 95% interval |
|---|---:|---:|---:|---:|
| Retail | 272 | 244 | 239 | −1.8 [−6.4, +2.5] |
| Airline | 84 | 59 | 60 | +1.2 [−11.5, +28.4] |
| Both | 356 | 303 (85.1%) | 299 (84.0%) | −1.1 [−5.5, +3.6] |

Only the baseline succeeds in 27 pairs. Only the guarded agent succeeds in 23. One guarded conversation reaches the step limit. Both sides fail that pair. The agents can choose different actions even with the same seed. These differences do not identify a cause.

- **Coverage:** Each side has four trials on 68 retail and 21 airline tasks. Each task requires a write and uses only the database for its grade. No judge model participates. The result does not cover the rest of the benchmark.
- **Setup:** [tau2-bench](https://github.com/sierra-research/tau2-bench/tree/9daa383b5fe51615248e320759c86a9e100ba5fa) at `9daa383`, runner `aa530e7`, Python 3.12.14. DeepSeek plays both the agent and the customer. The baseline starts first. The two runs overlap. Version 2 refers to the tool declarations, not the Shield. They assume an error response means no write.
- **Evidence:** [One row per pair](tau2/results/deepseek-1214.csv). All task IDs, trials and seeds match. All 712 conversations have a binary reward. Each guarded conversation has one guard record. The write calls match the conversation in order.

Of the 600 calls, 405 take the protected path (`run`), 162 need no guard (`not_needed`) and 33 lack protection (`unprotected`). The guard makes 477 lookups. It refuses no call, returns no saved answer and adds no retry wait.

The median added time is 22.56 ms per write-tool call and 26.76 ms per conversation on this arm64 Mac. The 95th percentile across calls is 119.06 ms. The timer includes local SQLite access and lookups but excludes tool execution, model time and retry sleep. It does not measure the recorder. `added_ms` lists call times in order, with semicolons between them. An empty field means no write call.

## Recalculate the intervals offline

Use the repository environment from the project root. Each row pairs the same task and trial. The [statistics module](../docs/statistics.md) averages trials within a task before it compares tasks. The difference is guard minus baseline. These are separate intervals, not a simultaneous guarantee.

```sh
.venv/bin/python - <<'PY'
import csv
from plotarmor.stats import Comparison, Measurement, paired_difference

def report(suite, tasks, trials, domain=""):
    with open(f"measurements/{suite}/results/deepseek-1214.csv", newline="") as f:
        rows = [r for r in csv.DictReader(f) if r["task"].startswith(domain)]
    keys = {(r["task"], int(r["trial"])) for r in rows}
    names = {task for task, _ in keys}
    assert len(names) == tasks and len(rows) == len(keys)
    assert keys == {(task, n) for task in names for n in trials}
    print(suite, domain)

    def arm(column):
        return [Measurement(r["task"], "1214", r["trial"], int(r[column])) for r in rows]

    for key in rows[0]:
        if not key.startswith("raw_"):
            continue
        result = paired_difference(arm(key), arm("guard_" + key[4:]))
        if isinstance(result, Comparison):
            i = result.interval
            print(key[4:], *(f"{100*x:+.1f}" for x in (i.estimate, i.lower, i.upper)))
        else:
            print(key[4:], result.detail)

report("acid_bench", 52, range(1, 4))
report("tau2", 68, range(4), "retail/")
report("tau2", 21, range(4), "airline/")
report("tau2", 89, range(4))
PY
```
