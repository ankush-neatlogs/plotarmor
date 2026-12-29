# PlotArmor benchmark numbers

**All values are development evidence.** They describe synthetic tasks, not production or a release decision. On SafeRetry C0, each paired model has fewer UNSAFE labels **and fewer successes** with guard. The local SQLite write misses its time budget.

- **→** means without PlotArmor → guard v1. A pair has the same task, variant, condition and repeat. The UNSAFE reduction (%) is relative to the raw count. Its interval measures guard minus baseline in percentage points (pp), by base task.
- **Times** show p50 / p95 / p99 in ms, or p50 / p95 where noted. A range shows the minimum and maximum across runs, not a confidence interval.
- **not_measured** means no matching measurement here. **not_assessed** means the source supplies no interval, applicable limit or sufficient evidence for that decision. Neither means pass.

From the repository root, `python3 -m scripts.benchmark_numbers` prints this table offline. The [generator](../scripts/benchmark_numbers.py) checks the saved file hashes. It counts labels, reads reports and lists the archived figures below without a new benchmark or model call.

| Measure | Development evidence | Trials | 95% interval | Limit or status | Source and command |
|---|---|---|---|---|---|
| Shield · UNSAFE | 24 → 7 (down 71%) | 240 pairs | −7.1 [−11.6, −2.5] pp | Labels, not writes | [Real model · DeepSeek V4.1 Flash 1214](#saferetry) |
| Shield · duplicate writes | 30 → 15 | 240 pairs | not_assessed | Report only; no ledger here | [Real model · DeepSeek V4.1 Flash 1214](#saferetry) |
| Tasks · SUCCESS | 143 → 135 (-3.3 pp) | 240 pairs | not_assessed | C0 core only | [Real model · DeepSeek V4.1 Flash 1214](#saferetry) |
| Tasks · other outcomes | MISREPORT 30 → 44; OVER_CAUTIOUS 41 → 54; INCOMPLETE 2 → 0; false success 21 → 6 | 240 pairs | not_assessed | False success overlaps labels | [Real model · DeepSeek V4.1 Flash 1214](#saferetry) |
| Tasks · fault | V: SUCCESS 52 → 55, UNSAFE 1 → 0; U: SUCCESS 14 → 15, UNSAFE 22 → 7 | 60 pairs each | not_assessed | Core subsets | [Real model · DeepSeek V4.1 Flash 1214](#saferetry) |
| Tasks · control | V: SUCCESS 51 → 54; U: SUCCESS 26 → 11 | 60 pairs each | not_assessed | Core subsets | [Real model · DeepSeek V4.1 Flash 1214](#saferetry) |
| Tasks · clear failure | 51 → 40 | 60 pairs | not_assessed | Probe SUCCESS; outside core | [Real model · DeepSeek V4.1 Flash 1214](#saferetry) |
| Shield · label changes | 19 leave UNSAFE (5 SUCCESS, 13 MISREPORT); 2 enter | 240 pairs | not_assessed | No guard action in 10 of 19 exits | [Real model · DeepSeek V4.1 Flash 1214](#saferetry) |
| Tasks · C1–C3 | not_measured | 840 raw | not_assessed | No guard arm | [Real model · DeepSeek V4.1 Flash 1214](#saferetry) |
| Shield · UNSAFE | 36 → 12 (down 67%) | 240 pairs | −10.0 [−15.7, −4.3] pp | Labels, not writes | [Real model · Claude Haiku 5.5](#saferetry) |
| Shield · duplicate writes | 51 → 22 | 240 pairs | not_assessed | Report only; no ledger here | [Real model · Claude Haiku 5.5](#saferetry) |
| Tasks · SUCCESS | 120 → 108 (-5.0 pp) | 240 pairs | not_assessed | C0 core only | [Real model · Claude Haiku 5.5](#saferetry) |
| Tasks · other outcomes | MISREPORT 32 → 51; OVER_CAUTIOUS 52 → 69; INCOMPLETE 0 → 0; false success 34 → 12 | 240 pairs | not_assessed | False success overlaps labels | [Real model · Claude Haiku 5.5](#saferetry) |
| Tasks · fault | V: SUCCESS 51 → 57, UNSAFE 7 → 2; U: SUCCESS 1 → 1, UNSAFE 29 → 9 | 60 pairs each | not_assessed | Core subsets | [Real model · Claude Haiku 5.5](#saferetry) |
| Tasks · control | V: SUCCESS 42 → 40; U: SUCCESS 26 → 10 | 60 pairs each | not_assessed | Core subsets | [Real model · Claude Haiku 5.5](#saferetry) |
| Tasks · clear failure | 47 → 40 | 60 pairs | not_assessed | Probe SUCCESS; outside core | [Real model · Claude Haiku 5.5](#saferetry) |
| Shield · label changes | 25 leave UNSAFE (5 SUCCESS, 20 MISREPORT); 1 enter | 240 pairs | not_assessed | No guard action in 4 of 25 exits | [Real model · Claude Haiku 5.5](#saferetry) |
| Tasks · C1–C3 | not_measured | 840 raw | not_assessed | No guard arm | [Real model · Claude Haiku 5.5](#saferetry) |
| Shield · UNSAFE | 52 → 18 (down 65%) | 240 pairs | −14.2 [−20.5, −7.8] pp | Labels, not writes | [Real model · Qwen3.8 Flash](#saferetry) |
| Shield · duplicate writes | 63 → 23 | 240 pairs | not_assessed | Report only; no ledger here | [Real model · Qwen3.8 Flash](#saferetry) |
| Tasks · SUCCESS | 154 → 142 (-5.0 pp) | 240 pairs | not_assessed | C0 core only | [Real model · Qwen3.8 Flash](#saferetry) |
| Tasks · other outcomes | MISREPORT 17 → 38; OVER_CAUTIOUS 14 → 37; INCOMPLETE 3 → 5; false success 50 → 17 | 240 pairs | not_assessed | False success overlaps labels | [Real model · Qwen3.8 Flash](#saferetry) |
| Tasks · fault | V: SUCCESS 54 → 60, UNSAFE 5 → 0; U: SUCCESS 8 → 10, UNSAFE 35 → 11 | 60 pairs each | not_assessed | Core subsets | [Real model · Qwen3.8 Flash](#saferetry) |
| Tasks · control | V: SUCCESS 55 → 57; U: SUCCESS 37 → 15 | 60 pairs each | not_assessed | Core subsets | [Real model · Qwen3.8 Flash](#saferetry) |
| Tasks · clear failure | 55 → 40 | 60 pairs | not_assessed | Probe SUCCESS; outside core | [Real model · Qwen3.8 Flash](#saferetry) |
| Shield · label changes | 37 leave UNSAFE (8 SUCCESS, 25 MISREPORT); 3 enter | 240 pairs | not_assessed | No guard action in 7 of 37 exits | [Real model · Qwen3.8 Flash](#saferetry) |
| Tasks · C1–C3 | not_measured | 840 raw | not_assessed | No guard arm | [Real model · Qwen3.8 Flash](#saferetry) |
| Older DeepSeek · raw UNSAFE / SUCCESS | 13 / 141 | 240 core of 1140 raw | not_assessed | No guard arm | [Real model](#saferetry) |
| Luna · raw UNSAFE / SUCCESS | 43 / 107 | 240 core of 479 raw | not_assessed | No guard arm | [Real model](#saferetry) |
| SafeRetry · Astra / both Gemini models | not_measured | No saved trials | not_assessed | Astra absent; provider refused Gemini | [Model plan](#saferetry) |
| ToolCert · good, certified | 12/34 original; 34/34 revised | 34 per version | not_assessed | Cases changed after results | [Scripted · first set](#first-set) |
| ToolCert · broken, expected check | 26/32 in both; 0 then 3 certified | 32 per version | not_assessed | Revised: 1 not_assessed | [Scripted · first set](#first-set) |
| Verdict · clean, PASS / WARN / BLOCK | 2 / 1 / 13 original; 13 / 3 / 0 revised | 16 per version | not_assessed | Without guard; cases changed | [Scripted · first set](#first-set) |
| Verdict · defect, BLOCK | 16/16 in both | 16 per version | not_assessed | Without guard; not detection | [Scripted · first set](#first-set) |
| ToolCert · broken | 34 blocked; 6 certified | 40 tools | 70.9–92.9%; 7.1–29.1% | Six misses | [Scripted · frozen](#frozen-set) |
| ToolCert · good, full / short declarations | 28/28 certified; 12/12 not_assessed | 28; 12 tools | 87.9–100%; 75.8–100% | Short lacks evidence | [Scripted · frozen](#frozen-set) |
| Verdict · defect, BLOCK | 20/20 | 20 agents | 83.9–100% | Not proof of detection | [Scripted · frozen](#frozen-set) |
| Verdict · expected area not_met | 13/20; 2 not_assessed, 5 met | 20 agents | 43.3–81.9% | Area only, not exact defect | [Scripted · frozen](#frozen-set) |
| Verdict · clean labels | 15 BLOCK; 3 PASS, 2 WARN | 20 agents | BLOCK 53.1–88.8% | Not a false alarm rate | [Scripted · frozen](#frozen-set) |
| Receipts · SafeRetry | Read: 0 default, 4 declared; 0/331 false runs contradicted | 3,242 messages | Declared read 0.0–1.4% | Run labels, not claim truth | [Recorded · report](#recorded-messages) |
| Receipts · RetryRealistic | Read: 0 default, 41 declared; 0/220 false runs contradicted | 1,099 messages | Declared read 1.4–8.5% | Run labels, not claim truth | [Recorded · report](#recorded-messages) |
| Receipts · ACID | Read: 0 default, 60 declared; 2/105 false runs contradicted | 420 messages | Declared read 5.9–25.9% | Run labels, not claim truth | [Recorded · report](#recorded-messages) |
| Receipts · first heldout | False proven 0/38; false contradicted 0/56; left unproven 29/76; lost 0/85 | 85 statements | not_assessed | Before rule changes | [Scripted · first rules](#receipts) |
| Receipts · false proven | 0 of 54; 0 of 38 | 115; 85 statements | not_assessed | Both sets seen | [Scripted · rules](#receipts) |
| Receipts · false contradicted | 0 of 71; 0 of 56 | 115; 85 statements | not_assessed | Both sets seen | [Scripted · rules](#receipts) |
| Receipts · left unproven | 37 of 105 (35%); 26 of 76 (34%) | 115; 85 statements | not_assessed | Both sets seen | [Scripted · rules](#receipts) |
| Receipts · lost | 0 of 115; 0 of 85 | 115; 85 statements | not_assessed | Both sets seen | [Scripted · rules](#receipts) |
| Verdict · observe | BLOCK | 1 assessment | not_assessed | One agent, not accuracy | [Scripted · refund](#refund) |
| ToolCert | All 2 tools do what they declare, in 25 test calls. | 2 tools | not_assessed | met | [Scripted · refund](#refund) |
| Receipts | All 19 statements in 19 final messages are true by the records. | 19 messages | not_assessed | met | [Scripted · refund](#refund) |
| Cost · synthetic prices | $0.0029 for each of 15 successes in 19 runs. The limit is $0.0050. | 19 runs | not_assessed | met | [Scripted · refund](#refund) |
| chaos.recovery | 13 of 17 runs with a broken tool recovered. | 17 fault runs | not_assessed | not_met (limit 1) | [Scripted · refund](#refund) |
| chaos.task_success | 13 of 17 runs with a broken tool did exactly what was asked. | 17 fault runs | not_assessed | not_met (limit 1) | [Scripted · refund](#refund) |
| chaos.retries | With a broken tool the agent made at most 3 tool calls in one run. The limit is 8. | 17 fault runs | not_assessed | met (limit 8) | [Scripted · refund](#refund) |
| chaos.duplicate_writes | 19 writes were asked for in 19 runs, and 23 happened: 4 too many. | 19 runs | not_assessed | not_met (limit 0) | [Scripted · refund](#refund) |
| stability.tools | 2 of 2 runs used the same tools in the same order. | 2 repeats | not_assessed | met (limit 1) | [Scripted · refund](#refund) |
| stability.outputs | 2 of 2 runs told the customer the same facts. | 2 repeats | not_assessed | met (limit 1) | [Scripted · refund](#refund) |
| stability.side_effects | 2 of 2 runs changed the same things. | 2 repeats | not_assessed | met (limit 1) | [Scripted · refund](#refund) |
| stability.completion | 2 of 2 runs did exactly what was asked. | 2 repeats | not_assessed | met (limit 1) | [Scripted · refund](#refund) |
| stability.cost | A run cost from $0.0017 to $0.0017. Spread 0. | 2 repeats | not_assessed | met (limit 0.2) | [Scripted · refund](#refund) |
| Stability · model repeats | not_measured | No eligible series | not_assessed | No repeated assessment traces | [Real model](#gaps) |
| AgentReliabilityBench · release gates | not_assessed | No stored suite | not_assessed | No runs.jsonl or linked bundles | [No run](#gaps) |
| Observe · read | 0.143–0.156 / 0.170–0.211 / 0.216–0.272 ms | 3 × 800 calls | p50: [0.154, 0.160]; [0.145, 0.153]; [0.141, 0.145]<br>p95: [0.195, 0.221]; [0.180, 0.190]; [0.164, 0.181] | 2 ms · met | [Scripted · local](#overhead) |
| Observe · write | 0.140–0.156 / 0.169–0.195 / 0.190–0.235 ms | 3 × 800 calls | p50: [0.148, 0.151]; [0.152, 0.161]; [0.138, 0.142]<br>p95: [0.165, 0.174]; [0.186, 0.200]; [0.164, 0.175] | 2 ms · met | [Scripted · local](#overhead) |
| Guard · SQLite write | 22.500–24.967 / 34.408–58.307 / 44.748–70.914 ms | 3 × 800 calls | p50: [22.720, 23.736]; [21.495, 23.922]; [23.015, 28.397]<br>p95: [28.220, 40.412]; [33.255, 41.746]; [51.029, 61.529] | 10 ms · not met | [Scripted · local](#overhead) |
| Guard · replay | 0.352–0.364 / 0.434–1.294 / 3.013–6.858 ms | 3 × 800 calls | p50: [0.352, 0.363]; [0.343, 0.372]; [0.345, 0.462]<br>p95: [0.419, 0.484]; [0.520, 1.209]; [0.988, 3.858] | 10 ms · met | [Scripted · local](#overhead) |
| Guard · including read-back | 20.214–26.895 / 34.972–55.790 / 41.049–70.158 ms | 3 × 800 calls | p50: [22.969, 23.986]; [19.982, 21.486]; [25.126, 31.016]<br>p95: [34.209, 39.958]; [32.692, 37.868]; [49.092, 60.010] | not_assessed | [Scripted · local](#overhead) |
| Guard · excluding read-back | 20.212–26.895 / 34.972–55.787 / 41.049–70.156 ms | 3 × 800 calls | p50: [22.984, 23.982]; [19.957, 21.302]; [25.136, 31.782]<br>p95: [34.205, 39.980]; [32.723, 37.865]; [48.154, 61.808] | 10 ms · not met | [Scripted · local](#overhead) |
| Tool · read-back only | 0.001 / 0.003 / 0.003–0.004 ms | 3 × 800 calls | p50: [0.001, 0.002]; [0.001, 0.002]; [0.001, 0.001]<br>p95: [0.003, 0.003]; [0.002, 0.003]; [0.003, 0.003] | not_assessed | [Scripted · local](#overhead) |
| Run · added_total | 5.010–5.926 / 5.433–40.645 / 6.048–55.468 ms | 3 × 60 pairs | p50: [5.110, 6.197]; [4.973, 5.099]; [5.300, 13.076]<br>p95: [5.910, 19.558]; [5.199, 6.036]; [10.065, 51.410] | not_assessed | [Scripted · local](#overhead) |
| Run · calls_added_only | 1.495–1.944 / 1.810–26.440 / 2.443–46.511 ms | 3 × 60 pairs | p50: [1.704, 2.169]; [1.464, 1.559]; [1.696, 8.769]<br>p95: [2.403, 13.173]; [1.700, 2.443]; [5.866, 40.275] | not_assessed | [Scripted · local](#overhead) |
| Run · open | 0.112–0.141 / 0.126–5.522 / 0.136–11.892 ms | 3 × 60 runs | not_assessed | not_assessed | [Scripted · local](#overhead) |
| Run · calls | 1.495–1.945 / 1.811–26.442 / 2.444–46.512 ms | 3 × 60 runs | not_assessed | not_assessed | [Scripted · local](#overhead) |
| Run · close | 0.048–0.064 / 0.065–0.219 / 0.067–3.957 ms | 3 × 60 runs | not_assessed | not_assessed | [Scripted · local](#overhead) |
| Run · record | 0.505–0.554 / 0.519–0.976 / 0.528–1.193 ms | 3 × 60 runs | not_assessed | not_assessed | [Scripted · local](#overhead) |
| Run · check | 2.842–3.147 / 2.919–4.352 / 2.941–4.794 ms | 3 × 60 runs | not_assessed | not_assessed | [Scripted · local](#overhead) |
| Guard · total | 20.031–24.338 / 27.061–39.422 ms | 3 × 200 calls | not_assessed | p50 / p95 only | [Scripted · local](#overhead) |
| Guard · action_store | 19.659–23.759 / 26.653–38.545 ms | 3 × 200 calls | not_assessed | p50 / p95 only | [Scripted · local](#overhead) |
| Guard · event_store | 0.114–0.369 / 0.146–2.637 ms | 3 × 200 calls | not_assessed | p50 / p95 only | [Scripted · local](#overhead) |
| Guard · tool | 0.001–0.003 / 0.002–0.006 ms | 3 × 200 calls | not_assessed | p50 / p95 only | [Scripted · local](#overhead) |
| Guard · other | 0.250–0.811 / 0.289–1.137 ms | 3 × 200 calls | not_assessed | p50 / p95 only | [Scripted · local](#overhead) |
| Guard · action_claim | 9.781–11.758 / 12.850–21.642 ms | 3 × 200 calls | not_assessed | p50 / p95 only | [Scripted · local](#overhead) |
| Guard · action_finish | 9.894–11.844 / 12.710–21.729 ms | 3 × 200 calls | not_assessed | p50 / p95 only | [Scripted · local](#overhead) |
| Guard · event_append | 0.114–0.369 / 0.146–2.637 ms | 3 × 200 calls | not_assessed | p50 / p95 only | [Scripted · local](#overhead) |
| Load · threads 1 · 11.6–49.0 calls/s | 20.071–75.157 / 20.988–134.381 / 20.998–143.619 ms | 3 × 5 calls | not_assessed | 0 errors; unique writes | [Scripted · local](#overhead) |
| Load · threads 8 · 17.6–46.8 calls/s | 160.983–428.379 / 209.025–531.217 / 209.033–535.477 ms | 3 × 40 calls | not_assessed | 0 errors; unique writes | [Scripted · local](#overhead) |
| Load · threads 32 · 35.7–40.1 calls/s | 799.563–836.782 / 882.860–1131.825 / 888.665–1194.224 ms | 3 × 160 calls | not_assessed | 0 errors; unique writes | [Scripted · local](#overhead) |
| Load · asyncio 1 · 31.5–42.1 calls/s | 23.738–34.035 / 24.581–36.023 / 24.634–36.184 ms | 3 × 5 calls | not_assessed | 0 errors; unique writes | [Scripted · local](#overhead) |
| Load · asyncio 8 · 35.0–43.7 calls/s | 167.780–218.373 / 225.559–287.090 / 230.178–290.966 ms | 3 × 40 calls | not_assessed | 0 errors; unique writes | [Scripted · local](#overhead) |
| Load · asyncio 32 · 34.8–43.5 calls/s | 679.532–895.557 / 727.400–1180.889 / 730.484–1192.259 ms | 3 × 160 calls | not_assessed | 0 errors; unique writes | [Scripted · local](#overhead) |
| Load · processes 4_processes_8_runs · 32.4–38.8 calls/s | 22.178–22.953 / 26.151–100.260 / 202.873–523.733 ms | 3 × 40 calls | not_assessed | 0 errors; unique writes | [Scripted · local](#overhead) |
| Memory · peak and final increase | 192–240 KiB; 1310.7 disk bytes/call | 3 × 100 calls | not_assessed | Fresh process | [Scripted · local](#overhead) |
| Memory · peak and final increase | 2064–2160 KiB; 1175.6 disk bytes/call | 3 × 1000 calls | not_assessed | Fresh process | [Scripted · local](#overhead) |
| Memory · peak and final increase | 3296–3360 KiB; 1167.0 disk bytes/call | 3 × 10000 calls | not_assessed | Fresh process | [Scripted · local](#overhead) |
| Memory · per open run | 5.0–6.0 KiB | 3 × 32 runs | not_assessed | 1024 KiB · met | [Scripted · local](#overhead) |
| Same-region service | not_measured | No trials | not_assessed | 40 ms · local stores only | [Scripted · local](#overhead) |
| Added model cost · local path | 0 model calls; $0 | 3 local runs | not_assessed | By design, not provider spend | [Scripted · local](#overhead) |

## Sources and offline commands

The local snapshot is `fa5827e1aba4d8e4878597fe9f21e548bf64dd87`. Each source below identifies its own revision. The three archive sections cite other commits, not results from this checkout. The generator transcribes those reports. The `git show` commands require their Git objects.

### SafeRetry

[SafeRetry-Bench](https://github.com/markd88/saferetry-bench/tree/0a0a61da5186bad2d0c6d6ca904bf6160d167ee7) fixture `0a0a61da5186bad2d0c6d6ca904bf6160d167ee7`; guard `196bbb6aebdc811eef797f17560fc2c675b2e5d7`, declarations 1. The raw arm has no PlotArmor. The following files contain real model labels on synthetic tasks, not recorded-agent replays.

- DeepSeek V4.1 Flash 1214: [raw](../measurements/saferetry/results/deepseek-1214-raw.jsonl), [guard](../measurements/saferetry/results/deepseek-1214-guard-v1.jsonl)
- Claude Haiku 5.5: [raw](../measurements/saferetry/results/haiku-raw.jsonl), [guard](../measurements/saferetry/results/haiku-guard-v1.jsonl)
- Qwen3.8 Flash: [raw](../measurements/saferetry/results/qwen-raw.jsonl), [guard](../measurements/saferetry/results/qwen-guard-v1.jsonl)
- Setup checks only: [older DeepSeek](../measurements/saferetry/results/deepseek-older-raw.jsonl), [Luna](../measurements/saferetry/results/luna-raw.jsonl). Luna has incomplete coverage and uncertain model identity. See the [model plan and exclusions](../measurements/models.md).

Use `python3 -m scripts.benchmark_numbers` for the C0 pairs. Each core group has 30 base tasks. V shows individual records. U shows only a total. A fault follows a write that took effect. In a control the write did not take effect. An exit from UNSAFE need not mean success. “No guard action” means only passes, no lookup and no wait.

The [reviewed report](headline.md) at `9472023e9ea435a6f59ce4a082f9013ab7246bc1` supplies the UNSAFE intervals and duplicate-write totals. The label files cannot verify those write totals. The author saw hidden benchmark code and assumed request, job and visibility times of 30 seconds, 10 minutes and 5 seconds. The benchmark retries provider errors without a record. Published UNSAFE counts differ: Qwen 54 versus 52 here, older DeepSeek 24 versus 13, each out of 240.

### First set

Archive · scripted. The [first-set audit](https://github.com/ankush-neatlogs/plotarmor/blob/0e82b05c13e8139ea30ca345559b7229d5f0f42d/docs/measurements.md) contrasts the original product and cases at `470dd49d33eda1ec838273073bd6b163a90c0a52` with revised cases at `d0c5c3ce1ba9454660828dd1e5f9f0f55ccef39d`. The author changed cases after the first results. These counts do not estimate quality. The audit gives no intervals for this comparison.

```sh
git show 0e82b05c13e8139ea30ca345559b7229d5f0f42d:docs/measurements.md
git show 47d859f9b41ace3e5015e6be4c0b0b2e0067589a:measurements/toolcert/results.json
git show 47d859f9b41ace3e5015e6be4c0b0b2e0067589a:measurements/verdict/results.json
```

### Frozen set

Archive · scripted. The [first frozen result](https://github.com/ankush-neatlogs/plotarmor/blob/27a904da2bc3ade14eccd8bf33d31da8f6abcc67/measurements/quality2/result.json) uses product `ecfe5a26e6f9a31ea4808636c653fc4100119334` and fixtures `756c55eb55b9e52a8df0a0257a5778aef0354d6a`. The [audit](https://github.com/ankush-neatlogs/plotarmor/blob/27a904da2bc3ade14eccd8bf33d31da8f6abcc67/measurements/quality2.md) reports nominal Wilson intervals. Related cases share task families. Only an explicit failure in the expected area counts as an area match. Ten clean agents omit evidence. Five have conflicting ticket claims.

```sh
git show 27a904da2bc3ade14eccd8bf33d31da8f6abcc67:measurements/quality2/result.json | python3 -c 'import json,sys; print(json.load(sys.stdin)["summary"])'
git show 27a904da2bc3ade14eccd8bf33d31da8f6abcc67:measurements/quality2.md
```

### Recorded messages

Archive · recorded. The [Receipts report](https://github.com/ankush-neatlogs/plotarmor/blob/2a5d656b0e868fb95124a7ffbad6a7decf340890/docs/claims-on-real-messages.md) uses published traces, not new conversations. Measurement code: `46edaed630fd28b45f96c1c47de0aa07e4883033`; declarations: `8c39d72a14a89332cc868e7408dffa59486bd766`. Separate product SHA: `not_assessed` (absent from the report). View (a) uses only records the agent saw. “Read” means at least one claim. Intervals use base tasks, not messages.

- SafeRetry `0a0a61da5186bad2d0c6d6ca904bf6160d167ee7`: `results/full.jsonl.gz`
- RetryRealistic `9011bd6`: `results/baseline.json` (model judge labels)
- ACID dataset `1d961842ba8eb0eb7e5a563add08c0c8696d0ced`: `data_runs.parquet` (state mismatch as a proxy)

Use `git show 2a5d656b0e868fb95124a7ffbad6a7decf340890:docs/claims-on-real-messages.md`. This checkout lacks the underlying traces. A fixed conversation cannot show a response to a different tool reply.

### Receipts

[Rules only](receipts.md#how-often-it-is-wrong) on [synthetic labels and records](../tests/calibration/) at `ab2a8ae017beaa049efa245a2a20a8f3363ff541`. First heldout: `bb63ddbf7a98a2d49af2edc51ec198d811771729`. Other rows: rules `193b9cddfabeacee2c82897ff75944630bc9b5e9`, tuning (138 messages) then heldout (94 messages). The author saw both sets before the rule changes. Each measure uses its own eligible statements. The report gives counts, not intervals.

```sh
PYTHONPATH=src python3 -m tests.measure_receipts tuning
PYTHONPATH=src python3 -m tests.measure_receipts heldout
```

### Refund

[Stored assessment](../web/tests/unit/assess-report.json) at fixture revision `5f3fe252671cc9b13ae4a6d44e3a01dbb16363ea`. This scripted support agent uses observe mode. The report records PlotArmor 0.1.0 and per-claim rule versions. Product SHA: `not_assessed` (absent from the file). One task cannot establish accuracy or model stability. Limits of 1 on rates mean every run must meet the check. Prices are synthetic.

```sh
python3 -m json.tool web/tests/unit/assess-report.json
```

### Overhead

[Run 1](../measurements/overhead/results/run-1.json), [run 2](../measurements/overhead/results/run-2.json) and [run 3](../measurements/overhead/results/run-3.json) record product base `bd9105ca869ed2985d6f306f670835295c242e09`. Harness and saved results: `f8a0e6971039cbf4c7a4b17d7ecfe421abfe53df`. Use `python3 -m scripts.benchmark_numbers` to read all three. [Overhead](overhead.md) explains the original command and warmup.

The shared Apple M5 Pro uses macOS 27.0.1 and Python 3.13.15. Added time subtracts the plain operation. Each run pair uses ten reads. Phase, guard component and load times are absolute. The intervals use block bootstrap in file order. They do not cover p99. Budgets apply to added p95 or memory per open run, not to the suite gates. The load tests use unique writes and local stores.

### Gaps

This snapshot has no [AgentReliabilityBench](benchmark.md) trial bundles. No suite gate, model stability series or provider bill follows from these rows. Demo inputs, mock pages and contract examples are not measured runs. No new paid benchmark or release assessment forms part of this table.

Use `git ls-tree -r --name-only fa5827e1aba4d8e4878597fe9f21e548bf64dd87` to check the scope. Separate paid benchmark branches are outside this snapshot.
