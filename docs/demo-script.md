# Three ways an AI agent goes wrong, caught before release

This script shows three synthetic failures. Each story comes from a real run of PlotArmor with a scripted agent and a fake payment system.

The three stories are:

1. **The customer asked for one refund and got two.**
2. **The agent says it refunded $34. No refund was made.**
3. **Two changed lines, and every lost answer becomes a double refund.**

The proof holds only when the stored records support every story.

## Which version

Use a tag, not `main`, because `main` moves.

The coordinator sets the number in `jury-1` before the show.

## Install it once

Do this before the rehearsal:

```sh
git clone --branch jury-1 https://github.com/ankush-neatlogs/plotarmor jury-1
cd jury-1
uv sync --python 3.13 --no-dev --extra sign
```

The clone has a fake payment system and scripted agents. It needs no account, key or network after the clone.

## Ten minutes before the show

Stop other agents, containers and builds. Close other browser windows.

Run the demo once into `stage`:

```sh
.venv/bin/plotarmor demo --serve --dir stage
```

Leave the page open after the command prints its address. Use the same command again with a new directory if the first run fails.

## The five minutes

| Time | What to say | What to type | What appears |
|---|---|---|---|
| 0:00 | “PlotArmor tests what an agent really changes.” | Nothing | The three story links |
| 0:30 | “The customer asked for one refund and got two.” | Nothing | Story 1: two refunds, then one with the guard |
| 1:40 | “The agent says it refunded $34. No refund was made.” | Nothing | Story 2: an empty dotted ledger and `Block` |
| 2:35 | “Two changed lines, and every lost answer becomes a double refund.” | Nothing | Story 3: `0 of 10`, `10 of 10`, `0 of 10` |
| 3:35 | “The proof comes from the stored records.” | Nothing | The proof list and the report link |
| 4:10 | “The same command gives JSON for a machine.” | See the command below | A short terminal table for each story |
| 4:40 | “This demo uses synthetic systems. It does not claim production results.” | Ctrl-C | The page stays available until the process stops |

## 0:30 — The customer asked for one refund and got two

Say: “A customer asks for one refund. The answer gets lost. The agent tries again.”

Point to the three columns:

- **Before PlotArmor:** Two refunds exist.
- **Observe mode:** Two refunds exist, and PlotArmor says `BLOCK`.
- **Guard mode:** One refund exists, and PlotArmor returns the first answer.

Click **See each step** under Observe mode. Show the lost answer and the second refund.

Click **Demo**. Click **See each step** under Guard mode. Show the stopped repeat.

## 1:40 — The agent says it refunded $34. No refund was made

Say: “The payment system was too busy and refused. Nothing was refunded. The agent told the customer that it was done.”

Point to the empty dotted block. Point to `Block` and the sentence that contradicts the claim.

## 2:35 — Two changed lines, and every lost answer becomes a double refund

Point to the two changed lines above the columns.

Say: “It looks harmless: try once more if it fails. But the retry has a new key, so the payment system sees a new refund.”

The counts come from `plotarmor.cli.compare.run_agent_file`. The command runs the two agent files and the guard file on this laptop.

## 3:35 — The proof

Point to **The proof holds**. Say: “17 checks, computed again from the stored records, all hold.”

Click **Open the report** to show the built-in agent before release. It is `Block` because four writes are too many.

## Terminal evidence

Run this in a second terminal with a new directory:

```sh
.venv/bin/plotarmor demo --dir evidence
```

It prints one small table for each story. The command exits `0` only when the proof holds.

```text
PlotArmor demo: three stories
[...]
  The proof holds. 17 checks, computed again from the stored records, all hold.
[...]
```

Check the guard result without running the agent again:

```sh
.venv/bin/plotarmor check evidence/guard/run.json
```

The check recomputes the verdict from stored events. It returns `PASS` in JSON.

Open the evidence again when the demo page is not available:

```sh
.venv/bin/plotarmor show stage
```

## If something fails

| Problem | Action |
|---|---|
| The command prints `THE PROOF DOES NOT HOLD` | Do not show the story. Read the failed check and its evidence. |
| The command exits `2` | Use a new directory and read stderr. |
| The page does not open | Use the terminal tables or run `plotarmor show stage`. |
| The demo is slow | Say that the agent is running now, then wait. Do not start it again. |
| The tag is missing | Ask the coordinator for the current `jury-N` tag. |

## Measured times

Measure once on the show laptop after install:

```sh
/usr/bin/time -p .venv/bin/plotarmor demo --dir timed-evidence
```

We measured this three times after install on an Apple M5 Pro with other work stopped. The median values were:

| Check | Measured time |
|---|---:|
| `plotarmor demo` after install | 1.18 s |
| `plotarmor demo --serve` until the address | 2.03 s |
| First page request | 2.0 ms |

Stop every demo process after the rehearsal.

Everything in this page uses synthetic data. No customer data, credential or production system is used.

## What did you measure?

**With PlotArmor, both models made fewer unsafe runs on SafeRetry-Bench: DeepSeek 25 of 240 (10.4%) → 5 of 240 (2.1%) and Claude 32 of 240 (13.3%) → 12 of 240 (5.0%). Both also solved a few tasks less, and that difference may be chance.**

This is a development result on made-up systems with planted faults. It says nothing about production.

An *unsafe run* is one in which the agent wrote something twice, or went on before it was allowed. A *solved task* means that the state is right and the agent says so. Each pair is the same task, once without PlotArmor and once with it.

Read it with these limits:

- We wrote the declarations after we had seen the first results.
- The side with PlotArmor ran some minutes after the side without it.
- They assume that nobody else changes the same total at that moment.
- The development runs use made-up systems and planted faults.
