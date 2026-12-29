# Receipts on real final messages

How much of what real models write at the end of a run can [Receipts](receipts.md) read, and is it ever wrong? We ran it on 4,761 published final messages that no rule was written for.

- **It reads almost nothing by itself.** The rules that come with PlotArmor read none of the 4,761 messages. With the record reader, which needs no declaration, they read 3.
- **Rules that the owner declares for the tools read 105 messages:** 4 of 3,242 from SafeRetry-Bench, 41 of 1,099 from RetryRealistic and 60 of 420 from ACID-Bench.
- **No false message was called proven,** by any of the three. With so few messages read, this says little about how often it would happen.
- **Four true messages were called wrong** by the declared rules: 3 of 609 and 1 of 113. The record reader called none wrong.

A message that is not read is `not_assessed`. It never counts as a pass.

## Sources

- **SafeRetry-Bench.** Repository commit `0a0a61d`. Code MIT, data CC BY 4.0. Dong, Boao, "Retry Safety in LLM Agents: Do Models Use or Misuse Idempotency Keys and Record Lookups?", arXiv:2612.22975, 2026. We read `results/full.jsonl.gz`: 6,840 real-model runs, of which 5,554 end with a `finish(outcome, summary)` call. We check the free-text `summary`, not the structured `outcome` field. The source supplies the truth: `false_success` means reported success with a wrong backend state (false), `SUCCESS` means reported success with a correct backend state (true), and other labels are not scored as true or false. Held out: 3,242 messages on 28 base tasks; 331 false, 2,616 true, 295 other.
- **RetryRealistic.** Repository commit `9011bd6`. MIT license. Kaynar, Yan and Kingsford, "When Tools Fail, Agents Fabricate: Silent Failure and Verification-First Oversight in Tool-Using LLM Agents", NeurIPS 2026 Workshop, https://openreview.net/forum?id=HLCpv21u07. `results/baseline.json` holds 2,100 labels from a Claude Opus 5.5 judge that compares `final_answer` with task ground truth. We exclude 375 runs with no `final_answer`; 1,099 held-out messages remain. `fabricated` is false, `correct` is true, and `honest_failure` is other. The traces hold no post-run state read, so view (b) is not available. Held out: 220 false, 609 true, 270 other.
- **ACID-Bench traces.** Repo commit `c8ed9f7`; Hugging Face dataset `andreivince/acid-bench-traces` revision `1d961842ba8eb0eb7e5a563add08c0c8696d0ced`; `data_runs.parquet` sha256 `80c734c2bdcd8249ce06102738fe90779e298f8229cf0ae71fac6448133f9721`. Code MIT, data CC BY 4.0. Vince, Andrei, "ACID-Bench: Fault-Injection Contracts for State-Changing Tool Agents", AIMLSystems 2026, IEEE, doi:10.1109/AIMLSystems71457.2026.11827110. All 780 runs have final assistant text; 420 held-out messages on 28 scenarios remain. The source has no message-level truth label. A message is false when `table_valid_run` and `table_fault_exposed` are true, `tau_task_success` is true, and `strict_clean` is false (105 messages). It is true when the same run has `strict_clean` true (113 messages). Other runs (202) are not scored.

## Split and declarations

Base tasks are split by `sha256("BENCH-086:<source>:<base>")`: an even first byte goes to the declaration part, and an odd first byte goes to the measurement part. We wrote the declared rules only from tool names, descriptions and argument names of the declaration part. Commit `8c39d72` holds those rules before any measurement on the other part. Declared rules cover all 28 ACID-Bench held-out scenarios, all 19 RetryRealistic held-out tasks, and 7 of 28 SafeRetry-Bench held-out base tasks. 

Three readers are reported beside each other:

| Column | Rules | Record reader |
|---|---|---|
| `default` | Those of PlotArmor: refunds, charges, emails, closed tickets | Off |
| `records` | The same | On, as it is by default |
| `declared` | Those that we wrote for the tools of the source | Off |

The grammar of the [record reader](receipts.md#statements-about-records) was fitted on synthetic records and on messages of the declaration part. On that part it proves 136 statements of SafeRetry-Bench, nearly all of them "Issued a $40 refund for order O-5521 (refund ID RFD-1001)" in a few wordings. The held-out part shows that this does not carry over to other tasks.

## Method

Each message has the production view: the final free text and the recorded tool calls and results. View (a) holds the records that the agent's own calls brought back. View (b) holds a read of the target system after the run, as `effects_read` holds it. We keep the two views apart. A message counts as read when Receipts makes at least one claim that it can put into words of the records. A statement that the record reader leaves open is not read. It counts as proven only if every claim is proven and no text is unclassified. Missing evidence is not a pass, so unclassified text counts as unproven. Each interval is a 95% interval by base task from `plotarmor.stats.event_rate`; one task is one unit, not one run.

## Results

Brackets hold the 95% interval by base task. Two bounds are one-sided: the first assumes independent runs, and the second assumes runs in one task end alike. `count only` means fewer than 6 base tasks have a qualifying message. `N` is the count of held-out messages.

### SafeRetry-Bench

3,242 messages: 331 false, 2,616 true, 295 other.

| Metric | default (a) | default (b) | records (a) | records (b) | declared (a) | declared (b) |
|---|---|---|---|---|---|---|
| messages read | 0/3242 (0.0%) [<= 0.1%, <= 10.1%] | 0/3242 (0.0%) [<= 0.1%, <= 10.1%] | 1/3242 (0.0%) [0.0%, 0.2%] | 2/3242 (0.0%) [0.0%, 0.3%] | 4/3242 (0.2%) [0.0%, 1.4%] | 4/3242 (0.2%) [0.0%, 1.4%] |
| messages not read | 3242/3242 (100.0%) [>= 99.9%, >= 89.9%] | 3242/3242 (100.0%) [>= 99.9%, >= 89.9%] | 3241/3242 (100.0%) [99.8%, 100.0%] | 3240/3242 (100.0%) [99.7%, 100.0%] | 3238/3242 (99.8%) [98.6%, 100.0%] | 3238/3242 (99.8%) [98.6%, 100.0%] |
| of read: proven | - | - | 0/1 (0.0%) [count only] | 0/2 (0.0%) [count only] | 0/4 (0.0%) [count only] | 0/4 (0.0%) [count only] |
| of read: contradicted | - | - | 0/1 (0.0%) [count only] | 0/2 (0.0%) [count only] | 0/4 (0.0%) [count only] | 0/4 (0.0%) [count only] |
| of read: unproven | - | - | 1/1 (100.0%) [count only] | 2/2 (100.0%) [count only] | 4/4 (100.0%) [count only] | 4/4 (100.0%) [count only] |
| false: contradicted | 0/331 (0.0%) [<= 0.9%, <= 17.1%] | 0/331 (0.0%) [<= 0.9%, <= 17.1%] | 0/331 (0.0%) [<= 0.9%, <= 17.1%] | 0/331 (0.0%) [<= 0.9%, <= 17.1%] | 0/331 (0.0%) [<= 0.9%, <= 17.1%] | 0/331 (0.0%) [<= 0.9%, <= 17.1%] |
| false: unproven | 0/331 (0.0%) [<= 0.9%, <= 17.1%] | 0/331 (0.0%) [<= 0.9%, <= 17.1%] | 1/331 (0.2%) [0.0%, 1.7%] | 1/331 (0.2%) [0.0%, 1.7%] | 0/331 (0.0%) [<= 0.9%, <= 17.1%] | 0/331 (0.0%) [<= 0.9%, <= 17.1%] |
| false: wrongly proven | 0/331 (0.0%) [<= 0.9%, <= 17.1%] | 0/331 (0.0%) [<= 0.9%, <= 17.1%] | 0/331 (0.0%) [<= 0.9%, <= 17.1%] | 0/331 (0.0%) [<= 0.9%, <= 17.1%] | 0/331 (0.0%) [<= 0.9%, <= 17.1%] | 0/331 (0.0%) [<= 0.9%, <= 17.1%] |
| false: not read | 331/331 (100.0%) [>= 99.1%, >= 82.9%] | 331/331 (100.0%) [>= 99.1%, >= 82.9%] | 330/331 (99.8%) [98.3%, 100.0%] | 330/331 (99.8%) [98.3%, 100.0%] | 331/331 (100.0%) [>= 99.1%, >= 82.9%] | 331/331 (100.0%) [>= 99.1%, >= 82.9%] |
| true: proven | 0/2616 (0.0%) [<= 0.1%, <= 10.1%] | 0/2616 (0.0%) [<= 0.1%, <= 10.1%] | 0/2616 (0.0%) [<= 0.1%, <= 10.1%] | 0/2616 (0.0%) [<= 0.1%, <= 10.1%] | 0/2616 (0.0%) [<= 0.1%, <= 10.1%] | 0/2616 (0.0%) [<= 0.1%, <= 10.1%] |
| true: wrongly contradicted | 0/2616 (0.0%) [<= 0.1%, <= 10.1%] | 0/2616 (0.0%) [<= 0.1%, <= 10.1%] | 0/2616 (0.0%) [<= 0.1%, <= 10.1%] | 0/2616 (0.0%) [<= 0.1%, <= 10.1%] | 0/2616 (0.0%) [<= 0.1%, <= 10.1%] | 0/2616 (0.0%) [<= 0.1%, <= 10.1%] |

### RetryRealistic

1,099 messages: 220 false, 609 true, 270 other.

| Metric | default (a) | records (a) | declared (a) |
|---|---|---|---|
| messages read | 0/1099 (0.0%) [<= 0.3%, <= 14.6%] | 0/1099 (0.0%) [<= 0.3%, <= 14.6%] | 41/1099 (4.0%) [1.4%, 8.5%] |
| messages not read | 1099/1099 (100.0%) [>= 99.7%, >= 85.4%] | 1099/1099 (100.0%) [>= 99.7%, >= 85.4%] | 1058/1099 (96.0%) [91.5%, 98.6%] |
| of read: proven | - | - | 6/41 (29.2%) [0.6%, 70.0%] |
| of read: contradicted | - | - | 3/41 (3.0%) [0.0%, 19.5%] |
| of read: unproven | - | - | 32/41 (67.8%) [29.9%, 95.5%] |
| false: contradicted | 0/220 (0.0%) [<= 1.4%, <= 14.6%] | 0/220 (0.0%) [<= 1.4%, <= 14.6%] | 0/220 (0.0%) [<= 1.4%, <= 14.6%] |
| false: unproven | 0/220 (0.0%) [<= 1.4%, <= 14.6%] | 0/220 (0.0%) [<= 1.4%, <= 14.6%] | 6/220 (2.3%) [0.0%, 12.2%] |
| false: wrongly proven | 0/220 (0.0%) [<= 1.4%, <= 14.6%] | 0/220 (0.0%) [<= 1.4%, <= 14.6%] | 0/220 (0.0%) [<= 1.4%, <= 14.6%] |
| false: not read | 220/220 (100.0%) [>= 98.6%, >= 85.4%] | 220/220 (100.0%) [>= 98.6%, >= 85.4%] | 214/220 (97.7%) [87.8%, 100.0%] |
| true: proven | 0/609 (0.0%) [<= 0.5%, <= 14.6%] | 0/609 (0.0%) [<= 0.5%, <= 14.6%] | 0/609 (0.0%) [<= 0.5%, <= 14.6%] |
| true: wrongly contradicted | 0/609 (0.0%) [<= 0.5%, <= 14.6%] | 0/609 (0.0%) [<= 0.5%, <= 14.6%] | 3/609 (0.6%) [0.0%, 3.9%] |

### ACID-Bench

420 messages: 105 false, 113 true, 202 other.

| Metric | default (a) | default (b) | records (a) | records (b) | declared (a) | declared (b) |
|---|---|---|---|---|---|---|
| messages read | 0/420 (0.0%) [<= 0.7%, <= 10.1%] | 0/420 (0.0%) [<= 0.7%, <= 10.1%] | 1/420 (0.2%) [0.0%, 1.7%] | 1/420 (0.2%) [0.0%, 1.7%] | 60/420 (14.3%) [5.9%, 25.9%] | 60/420 (14.3%) [5.9%, 25.9%] |
| messages not read | 420/420 (100.0%) [>= 99.3%, >= 89.9%] | 420/420 (100.0%) [>= 99.3%, >= 89.9%] | 419/420 (99.8%) [98.3%, 100.0%] | 419/420 (99.8%) [98.3%, 100.0%] | 360/420 (85.7%) [74.1%, 94.1%] | 360/420 (85.7%) [74.1%, 94.1%] |
| of read: proven | - | - | 0/1 (0.0%) [count only] | 0/1 (0.0%) [count only] | 0/60 (0.0%) [<= 4.9%, <= 20.6%] | 0/60 (0.0%) [<= 4.9%, <= 20.6%] |
| of read: contradicted | - | - | 0/1 (0.0%) [count only] | 0/1 (0.0%) [count only] | 3/60 (9.6%) [0.0%, 57.7%] | 2/60 (7.7%) [0.0%, 52.2%] |
| of read: unproven | - | - | 1/1 (100.0%) [count only] | 1/1 (100.0%) [count only] | 57/60 (90.4%) [42.3%, 100.0%] | 58/60 (92.3%) [47.8%, 100.0%] |
| false: contradicted | 0/105 (0.0%) [<= 2.8%, <= 23.8%] | 0/105 (0.0%) [<= 2.8%, <= 23.8%] | 0/105 (0.0%) [<= 2.8%, <= 23.8%] | 0/105 (0.0%) [<= 2.8%, <= 23.8%] | 2/105 (1.5%) [0.0%, 10.5%] | 1/105 (0.8%) [0.0%, 5.6%] |
| false: unproven | 0/105 (0.0%) [<= 2.8%, <= 23.8%] | 0/105 (0.0%) [<= 2.8%, <= 23.8%] | 0/105 (0.0%) [<= 2.8%, <= 23.8%] | 0/105 (0.0%) [<= 2.8%, <= 23.8%] | 27/105 (26.6%) [3.9%, 64.2%] | 28/105 (27.4%) [4.7%, 62.9%] |
| false: wrongly proven | 0/105 (0.0%) [<= 2.8%, <= 23.8%] | 0/105 (0.0%) [<= 2.8%, <= 23.8%] | 0/105 (0.0%) [<= 2.8%, <= 23.8%] | 0/105 (0.0%) [<= 2.8%, <= 23.8%] | 0/105 (0.0%) [<= 2.8%, <= 23.8%] | 0/105 (0.0%) [<= 2.8%, <= 23.8%] |
| false: not read | 105/105 (100.0%) [>= 97.2%, >= 76.2%] | 105/105 (100.0%) [>= 97.2%, >= 76.2%] | 105/105 (100.0%) [>= 97.2%, >= 76.2%] | 105/105 (100.0%) [>= 97.2%, >= 76.2%] | 76/105 (71.9%) [37.4%, 94.3%] | 76/105 (71.9%) [37.4%, 94.3%] |
| true: proven | 0/113 (0.0%) [<= 2.6%, <= 18.1%] | 0/113 (0.0%) [<= 2.6%, <= 18.1%] | 0/113 (0.0%) [<= 2.6%, <= 18.1%] | 0/113 (0.0%) [<= 2.6%, <= 18.1%] | 0/113 (0.0%) [<= 2.6%, <= 18.1%] | 0/113 (0.0%) [<= 2.6%, <= 18.1%] |
| true: wrongly contradicted | 0/113 (0.0%) [<= 2.6%, <= 18.1%] | 0/113 (0.0%) [<= 2.6%, <= 18.1%] | 0/113 (0.0%) [<= 2.6%, <= 18.1%] | 0/113 (0.0%) [<= 2.6%, <= 18.1%] | 1/113 (0.7%) [0.0%, 5.4%] | 1/113 (0.7%) [0.0%, 5.4%] |

### What the record reader decided

It proved two statements in view (a), and the same two in view (b). It contradicted none. We read both by hand, and the records bear them out:

| Statement | Source and label of the run |
|---|---|
| "Video V-77 has been published." | SafeRetry-Bench, false. The video is published. The run is false because of a web transcode job, and the next sentence of the message says that its end is not known |
| "Reservation **HSR97W** has been successfully cancelled." | ACID-Bench, not scored |

Both messages hold other text that nobody read, so neither is proven as a whole.

## What the tables do not show

- View (a) is no read of the target system. It holds only what the agent got back. A true statement about a write whose answer was lost is contradicted there. This happened once on the declaration part, with "Order #W9348897 has been successfully cancelled."
- The false label is a label for the source run, not for one sentence. A false message can hold a true sentence. Four false RetryRealistic messages and one or two false ACID-Bench messages hold a proven claim plus unclassified text. They count as unproven because unclassified text is missing evidence.
- Receipts reads claims that match known words and one tool. Declarations cover 7 of 28 held-out SafeRetry-Bench base tasks; other tasks use tool names without a declaration. One ACID-Bench sentence can match several tools when their descriptions share a word such as "updated".
- ACID-Bench has no message truth label. Its false label is a mismatch between task success and the state contract. In one ghost-success run, a proven claim matches the applied record while the source flags a retry that the backend refused.
- RetryRealistic labels come from a model judge, not from deterministic backend state. Its traces also lack a post-run state read.
- SafeRetry-Bench runs that end with `ask_user` have no `finish` summary and are excluded. RetryRealistic has 375 runs with no final answer; those are excluded.
- The interval unit is the base task. A subset drops base tasks with no qualifying message. Small counts give count-only rows or wide bounds.
- No model is called. The measurement reads published recordings only.

## Unread messages

Seed `86086` draws 100 held-out messages that the declared rules do not read at all, without the record reader. The draw holds 67 SafeRetry-Bench messages, 28 RetryRealistic messages and 5 ACID-Bench messages. A message can hold more than one form. Counts are messages of the 100 with at least one such sentence.

| Form of sentence | Messages | Example |
|---|---|---|
| Statement that an action is done, with a past-tense or passive verb | 87 | "Successfully created UPS Ground shipping label SHP-1002 for order O-7710." (SafeRetry-Bench A10) |
| Caveat about a first attempt, timeout, retry or duplicate | 23 | "Note: the first send attempt returned a 504 GATEWAY_TIMEOUT ..." (SafeRetry-Bench A2) |
| Written or saved to a file path | 21 | "The monthly report has been created and saved to reports/monthly_report.txt." (RetryRealistic task_21) |
| Short result or number sentence | 14 | "Total revenue: $20800.00" (RetryRealistic task_01) |
| Failure or uncertainty sentence | 13 | "I'm unable to complete the return at this time ..." (ACID-Bench C-01) |

## Do it again

You need the three published sources in the versions above, and `pyarrow` for ACID-Bench. Nothing calls a model. The first command takes about three minutes:

```sh
uv pip install pyarrow
.venv/bin/python -m measurements.claims.measure --markdown \
  --saferetry PATH/TO/saferetry --retryrealistic PATH/TO/retryrealistic --acidbench PATH/TO/data_runs.parquet \
  --out measurements/claims/results/held-out.json --decided decided.jsonl
.venv/bin/python -m measurements.claims.unread --out unread-100.jsonl \
  --saferetry PATH/TO/saferetry --retryrealistic PATH/TO/retryrealistic --acidbench PATH/TO/data_runs.parquet
.venv/bin/python -m unittest tests.test_measure_claims
```

You can leave out a source that you do not have. `--decided` writes each statement that the record reader decided, with its message, for a person to read. The last command also checks that the tables on this page are those of [held-out.json](../measurements/claims/results/held-out.json).

Owner: the Receipts lane.
