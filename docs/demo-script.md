# Show PlotArmor in five minutes

This script shows three synthetic failures. Each story comes from a local run, not a recording.

The three stories are:

1. **It did it twice.** A lost answer makes one refund happen twice.
2. **It says done, and it is not.** A rate-limit error leaves nothing, but the agent says done.
3. **A small change made it worse.** A retry creates double refunds until the guard stops it.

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
| 0:30 | “A lost answer makes a harmless retry unsafe.” | Nothing | Story 1: two refunds, then one with the guard |
| 1:40 | “The tool failed before the write, but the agent still said done.” | Nothing | Story 2: an empty dotted ledger and `BLOCK` |
| 2:35 | “Five changed lines turn one lost answer into a double refund.” | Nothing | Story 3: `0 of 10`, `10 of 10`, `0 of 10` |
| 3:35 | “The proof comes from the stored records.” | Nothing | The proof list and the report link |
| 4:10 | “The same command gives JSON for a machine.” | See the command below | A short terminal table for each story |
| 4:40 | “This demo uses synthetic systems. It does not claim production results.” | Ctrl-C | The page stays available until the process stops |

## 0:30 — It did it twice

Say: “The payment system made the first refund. Its answer got lost. The agent tried again with a new key.”

Point to the three columns:

- **Before PlotArmor:** Two refunds exist.
- **Observe mode:** Two refunds exist, and PlotArmor says `BLOCK`.
- **Guard mode:** One refund exists, and PlotArmor returns the first answer.

Click **See each step** under Observe mode. Show the lost answer and the second refund.

Click **Demo**. Click **See each step** under Guard mode. Show the stopped repeat.

## 1:40 — It says done, and it is not

Say: “The tool returned too many requests. Nothing changed. The scripted agent still told the customer that it was done.”

Point to the empty dotted block. Point to the sentence and the record that contradicts it.

Say: “PlotArmor returns `BLOCK`. The target system has no refund record.”

## 2:35 — A small change made it worse

Point to the five changed lines above the columns.

Say: “Before the retry, no run made two refunds. After the retry, every run did. With the guard, no run did.”

The counts come from `plotarmor.cli.compare.run_agent_file`. The command runs the two agent files and the guard file on this laptop.

## 3:35 — The proof

Point to **The proof holds**. Say: “Rules recompute this result from the records. No model decides the verdict.”

Click **Open the report** to show the built-in agent before release. It is `BLOCK` because four writes are too many.

## Terminal evidence

Run this in a second terminal with a new directory:

```sh
.venv/bin/plotarmor demo --dir evidence
```

It prints one small table for each story. The command exits `0` only when the proof holds.

```text
PlotArmor demo: three stories
[...]
  The proof holds. It recomputes all three stories from the stored records.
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

**What did you measure?** Do real models do this? Yes. On SafeRetry-Bench each model that we measured made some writes twice without PlotArmor, and some models more often than others. [The numbers](benchmark-numbers.md#every-other-label) give the intervals and limits.

| 240 pairs of runs each | Unsafe runs, without → with | Solved tasks, without → with |
|---|---|---|
| DeepSeek V4.1 Flash 1214 | 24 → 7 | 143 → 135 |
| Claude Haiku 5.5 | 36 → 12 | 120 → 108 |
| Qwen3.8 Flash | 52 → 18 | 154 → 142 |
| GPT-6.3 Astra | 39 → 18 | 131 → 124 |

all 4 models had fewer unsafe runs with PlotArmor, and all 4 also solved fewer tasks.

Say the other half too: of 103 runs that were unsafe without PlotArmor and not with it, 26 were solved, and in 70 the state was right but the agent reported a failure or asked for help. The loss of solved tasks may be chance for each model alone over all tasks. It is no chance where the agent can look up only a total and nothing was written: there the guard refuses the retry that was needed, and solved tasks fell from 26 to 11, 26 to 10, 37 to 15 and 27 to 14 of 60. On ACID-Bench and tau2-bench there was no gain: the results were 5.8 and 1.1 points lower with PlotArmor, which may be chance too. This was the first version of the guard: a later one has to be measured again. [The numbers](benchmark-numbers.md) come with their intervals and limits.

## What have you not measured?

**What have you not measured?** Anything in production. Our systems are fake, and the faults are planted.
