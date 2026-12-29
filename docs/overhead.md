# Overhead

## Plain result from the 29 December 2026 run

The run used one Apple M5 Pro laptop with macOS 27.0.1 arm64 and Python 3.13.15.
The load average was 1.99, 2.20, 2.34 before the run and 2.92, 2.53, 2.44 after it.
Other laptop work was present, so these are not quiet-machine numbers.
A plain read adds 0.15 ms.
An observed write adds 0.18 ms.
A guarded SQLite write adds 22.77 ms at p50 and 28.06 ms at p95, so it is too slow for the 10 ms budget.
The run took 82.6 seconds and made no model calls or network calls.

| Measurement | Calls or runs | Median | P95 | Result |
|---|---:|---:|---:|---|
| Direct local MCP call | 40 | 0.146 ms | 0.172 ms | Baseline |
| MCP observe call | 40 | 24.000 ms wrapped | 27.657 ms wrapped | +23.854 ms p50 versus direct p50 |
| MCP guarded call | 40 | 25.910 ms wrapped | 39.644 ms wrapped | +25.764 ms p50 versus direct p50 |
| `armor.check`, small final message | 12 | 1.570 ms | 1.783 ms | 1 recorded call per run |
| `armor.check`, long final message | 12 | 16.952 ms | 17.104 ms | 40 recorded calls per run |
| SQLite event store | 242 events | 7.70 ms/event-equivalent | 7.70 ms/event-equivalent | 129.9 events/second; event append was not isolated in this run |
| SQLite guarded writes | 80 writes | 22.772 ms | 28.065 ms | 43.0 writes/second |
| `plotarmor show` list, 10 runs | 3 | 3.505 ms | 4.183 ms | measured |
| `plotarmor show` list, 1,000 runs | 3 | 292.442 ms | 292.923 ms | measured |
| `plotarmor show` list, 10,000 runs | 3 | 3,094.545 ms | 3,223.610 ms | measured |
| `plotarmor show` report, 10 runs | 3 | 1.041 ms | 1.112 ms | measured |
| `plotarmor show` report, 1,000 runs | 3 | 1.064 ms | 1.265 ms | measured |
| `plotarmor show` report, 10,000 runs | 3 | 0.961 ms | 1.223 ms | measured |

A list of 10,000 runs takes about 3.1 seconds.
This is a user-visible finding, so PERF-014 tracks the repair.

The list address is `/v1/passports`.
The report address is `/v1/runs/{run_id}/result`.

The SQLite event result uses total wall time divided by events because the old run did not isolate append calls.
The next quiet run records append p50 and p95 directly.
SQLite uses WAL with `synchronous=NORMAL`, so each event does not force a full disk flush.
The MCP gap comes from the proxy process, worker thread, and stdio round trip, not a different SQLite store.

PERF-013 stays open.
The Postgres store was not assessed because `PLOTARMOR_TEST_POSTGRES` was not set.

The recorded rehearsal was read from `rehearsal-deepseek-1214/bench/runs.jsonl`.
It was not run again.
The added time and cost use paired raw rows and 95% block-bootstrap intervals.

| Subject | Paired rows | Added time median | 95% interval | Added cost median |
|---|---:|---:|---:|---:|
| Raw | 150 | 0 ms | 0 to 0 ms | 0 micro-USD |
| Observe | 150 | 3 ms | 1 to 8 ms | 0 micro-USD |
| Guard | 135 | 51 ms | 37.95 to 70 ms | 0 micro-USD |
| Full | 135 | 54 ms | 43.95 to 78.30 ms | 0 micro-USD |

These measurements use synthetic local systems.
They do not make a production claim.

### The question before a write

Asking a decision model [before a write](ask-before.md) is off by default. It costs a call over the network. In 251 questions of two recorded benchmark runs on 29 December 2026 it took 246 ms in the middle, 633 ms at p95 and 834 ms at most, and one question cost about 0.004 cents. Each one was answered within the second that PlotArmor waits.

### Repeat the measurements

```sh
PYTHONPATH=src .venv/bin/python -m measurements.overhead --output measurements/overhead/results/perf-pack.json
```

The command writes the result file and prints the existing budget table.
It reads the recorded rehearsal without rerunning it.


The measurement warms up first. It interleaves each wrapped call with the same plain function. It gives a 95% interval for p50 and p95 by block bootstrap, because neighboring calls are not independent. The command takes about one minute and uses one core for most work. It runs its child processes one at a time.

## Machine and load

The three runs below use the base commit `bd9105c`. The machine is an Apple M5 Pro with macOS 27.0.1 arm64 and Python 3.13.15. Other agents use the same laptop, so the load average is not zero:

| Run | Date (UTC) | Load average at start | Duration |
|---|---|---:|---:|
| 1 | 2026-12-28 16:24 | 2.06 | 63.8 s |
| 2 | 2026-12-28 16:25 | 2.55 | 59.8 s |
| 3 | 2026-12-28 16:26 | 2.33 | 76.0 s |

The result files are in `measurements/overhead/results/`. The tables below state the smallest and largest value of the three runs. All three runs are in the JSON files. The command prints the load average with each measurement.

## Added time per call

The baseline is the same function without PlotArmor. The added time is the wrapped call minus the plain call. The unit is milliseconds.

| Call | Added p50 (min–max) | Added p95 (min–max) | Added p99 (min–max) | 95% CI for p95 (all runs) |
|---|---:|---:|---:|---:|
| Read in observe mode | 0.143–0.156 | 0.170–0.211 | 0.216–0.272 | 0.164–0.221 |
| Write in observe mode | 0.140–0.156 | 0.169–0.195 | 0.190–0.235 | 0.164–0.200 |
| Write in guard mode, SQLite claims | 22.500–24.967 | 34.408–58.307 | 44.748–70.914 | 28.220–61.529 |
| Repeated write from the record | 0.352–0.364 | 0.434–1.294 | 3.013–6.858 | 0.419–3.858 |
| Write with read-back, without read-back time | 20.212–26.895 | 34.972–55.787 | 41.049–70.156 | 32.692–61.808 |
| Tool read-back alone, user system | 0.001 | 0.003 | 0.003–0.004 | 0.002–0.003 |

The tool read-back alone is the time of the user's system. It is not PlotArmor cost. The scenario read-back returns a small list from a dictionary. The measured read-back time is below 0.004 ms. PlotArmor still pays its own guarded-write time in that scenario.

## Added time per run

One run has opening, 10 read calls, closing, reading the record and `check_run`. The baseline has the 10 plain calls only.

| Run phase | p50 (min–max) | p95 (min–max) |
|---|---:|---:|
| Total added per run | 5.01–5.93 | 5.43–40.65 |
| Opening | 0.112–0.141 | 0.126–5.522 |
| 10 calls | 1.495–1.945 | 1.811–26.442 |
| Closing | 0.048–0.064 | 0.065–0.219 |
| Record read | 0.505–0.554 | 0.519–0.976 |
| `check_run` | 2.842–3.147 | 2.919–4.352 |

Run 3 has high p95 values. The load average and other agents on the laptop increase the tail of that run.

## Many runs at once

Each run makes five unique guarded writes. The check compares requested writes with real writes. A loss or a double write stops the command with an error. All three runs have zero errors and equal requested and real write counts.

| Mode | Runs | Calls per second (min–max) | p95 ms (min–max) | Errors |
|---|---:|---:|---:|---:|
| Threads | 1 | 11.6–49.0 | 21.0–134.4 | 0 |
| Threads | 8 | 17.6–46.8 | 209.0–531.2 | 0 |
| Threads | 32 | 35.7–40.1 | 882.9–1131.8 | 0 |
| Asyncio | 1 | 31.5–42.1 | 24.6–36.0 | 0 |
| Asyncio | 8 | 35.0–43.7 | 225.6–287.1 | 0 |
| Asyncio | 32 | 34.8–43.5 | 727.4–1180.9 | 0 |
| 4 processes, 8 runs, shared claims file | 8 | 32.4–38.8 | 26.2–100.3 | 0 |

The threads and asyncio cases share one process and one SQLite claims file. A call holds the claims lock to write a claim and a result. At 32 runs, calls queue behind the lock, so p95 grows and throughput stays near 35–44 calls per second. The 4 processes share one claims file, and each process has its own event file. Call 3 of the threads-with-1-run case has a low rate because another agent used the laptop at that moment.

## Memory and disk

The memory measurement starts a fresh process for each count. The table states the peak memory increase over the process before the run. The after-run increase is the same as the peak in these runs.

| Recorded calls | Peak increase KiB (min–max) | After run KiB (min–max) | Disk bytes per call |
|---:|---:|---:|---:|
| 100 | 192–240 | 192–240 | 1310.7 |
| 1,000 | 2064–2160 | 2064–2160 | 1175.6 |
| 10,000 | 3296–3360 | 3296–3360 | 1167.0 |

The increase from 1,000 to 10,000 calls is about 1.2 MiB for ten times the calls. Memory does not grow in a straight line with the number of calls in this range. The event file takes about 1.2 KB per call after SQLite closes it.

An open run costs 5.0–6.0 KiB in memory. The measurement opens 32 runs in one process and divides the increase by 32.

## Against the budget

The budgets are in [architecture.md](architecture.md#overhead-budgets-arch-011). The values below are the range of the three p95 values.

| Check | Measured p95 | Budget p95 | Status |
|---|---:|---:|---|
| Read in observe mode | 0.170–0.211 ms | 2 ms | met |
| Write in observe mode | 0.169–0.195 ms | 2 ms | met |
| Guarded write, SQLite claims | 34.408–58.307 ms | 10 ms | **not met** |
| Repeated write from the record | 0.434–1.294 ms | 10 ms | met |
| Write with read-back, without read-back time | 34.972–55.787 ms | 10 ms | **not met** |
| Tool read-back alone | 0.003 ms | excluded | not assessed |
| Memory per open run | 5.0–6.0 KiB | 1024 KiB | met |
| Guarded write with service in the same region | not measured | 40 ms | not assessed |

## Where the guarded write time goes

The command also measures the parts of a guarded write. The table states p95 in milliseconds across the three runs.

| Part | Run 1 | Run 2 | Run 3 |
|---|---:|---:|---:|
| Whole call | 39.42 | 27.06 | 34.82 |
| SQLite action store | 38.54 | 26.65 | 33.90 |
| Event store | 2.64 | 0.15 | 0.35 |
| Tool function | 0.006 | 0.002 | 0.004 |
| Other runtime work | 1.14 | 0.29 | 0.78 |

The action store takes almost all of the added time. The `claim` call costs about 10–12 ms at p50 and the `finish` call costs about 10–12 ms at p50. Each one commits a SQLite transaction. `SqliteActionStore` uses a rollback journal, so each transaction waits for the disk. The event store costs less than 1 ms at p95 in two runs. The runtime and Shield code add less than 1.2 ms at p95 beyond the stores and the tool.

The budget is not met on this laptop with the default action store. The code path is unchanged, and this page reports the measured value. A fast local SSD or a different journal mode can change this value. The command measures it again on a quiet machine.

## Added model cost

PlotArmor makes no model call while it records a call or guards a write. The runtime modules and the Shield modules import no model client and make no network call. They use local code and local SQLite files. The added model cost is zero calls and zero dollars.

## What the numbers do not show

- The numbers come from one laptop with other agents active. They do not predict another machine.
- There is no network between the agent and a service. A service in the same region can add up to the 40 ms budget, but this harness does not measure it.
- The synthetic tool does little work. The added time is the time around the tool, not the time of a real payment or ticket system.
- The read-back is a small dictionary lookup, not a database or API call.
- The load cases use unique write identities. They do not measure many calls with the same identity at once.
- The load cases measure only successful stores. They do not measure a locked store, a timeout or recovery.
- The memory numbers include SQLite caches. They do not show the memory of a process with many tool definitions or large payloads.
