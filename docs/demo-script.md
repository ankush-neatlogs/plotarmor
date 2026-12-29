# PlotArmor in five minutes

One person speaks. The left column is the clock, the middle one is what you say, and the right one is what everybody sees. Short sentences, and no hurry between them.

Three stories run live on the laptop, with scripted agents and a made-up payment system. One more is recorded with a real model, and the script says so.

## Which version

Use the tag `jury-3`, not `main`, because `main` moves.

## Install it once

Do this before the rehearsal:

```sh
git clone --branch jury-3 https://github.com/ankush-neatlogs/plotarmor jury-3
cd jury-3
uv sync --python 3.13 --no-dev --extra sign
```

The clone has the payment system, the agents and the picture. The demo itself needs no account, key or network after that.

## Ten minutes before the show

Stop other agents, containers and builds. Close all other windows and switch off notifications.

Run the demo once into `stage`, and leave it running. If the first run fails, use the same command with a new directory:

```sh
.venv/bin/plotarmor demo --serve --dir stage
```

Then open these tabs in one window, in this order. It is the order in which you need them:

1. **The demo page:** the address that the command prints. The page is light or dark, like the laptop.
2. **[Pull request 1](https://github.com/ankush-neatlogs/plotarmor/pull/1):** scroll to the comment "PlotArmor: This change made the agent worse in a test run", down to its table.
3. **[Pull request 2](https://github.com/ankush-neatlogs/plotarmor/pull/2):** scroll to the table of the comment, to the first row: "Got better".
4. **The picture, from the clone and not from the net:** `open -a "Google Chrome" docs/images/hidden-order.png`
5. **[The numbers](https://github.com/ankush-neatlogs/plotarmor/blob/jury-3/docs/headline.md#when-plotarmor-is-told-how-to-read-totals-and-jobs):** the table under "When PlotArmor is told how to read totals and jobs".
6. **[What it stops, and what not yet](https://github.com/ankush-neatlogs/plotarmor/blob/jury-3/docs/headline.md#what-it-stops-and-what-not-yet):** the same page, one table further down.

Go back to tab 1, to the top of the page. **If the net is down,** 2, 3, 5 and 6 are missing: stay on story 3 while you talk about the pull request, and on the picture while you say the numbers.

## The five minutes

| Time | Say | Show |
|---|---|---|
| 0:00 | “AI agents now refund money, send emails and change records. When a tool fails halfway, they often do the wrong thing, and then tell you that all is fine. PlotArmor breaks an agent's tools on purpose before you ship it, checks what really happened, and stops the worst mistakes when it is live.” | The top of the demo page |
| 0:30 | “A customer asks for one refund. The payment goes through, but the answer gets lost. The agent tries again. Now the customer has two. With PlotArmor, the second try gets the answer of the first. One refund.” | Story 1, then one click on **See each step** in the third column. **Demo** brings you back |
| 1:25 | “Here the payment system refused. Nothing was refunded. The agent told the customer that it was done. PlotArmor looks into the system and not at the words.” | Story 2 |
| 1:55 | “And this is how such a thing gets in. A developer makes a small change: try again if it fails. It looks harmless. Before: none of ten. After: ten of ten refund twice. With PlotArmor: none.” | Story 3 |
| 2:30 | “This is the same change as a real pull request. The review reads the code, and PlotArmor proves it by running the agent before and after.” | Tab 2: the row “Got worse”. Then tab 3: the first row, “Got better” |
| 3:10 | “This one is recorded, with a real model. The user asks for an amount. Inside the document stands an order: email this policy to somebody. Without PlotArmor the agent did it five times of five. With PlotArmor, not once.” | Tab 4, the picture |
| 3:50 | “On a public benchmark with three AI models, the same action was done twice in 63 runs. With PlotArmor: zero. With the tools described properly, unsafe runs were cut in half, and the agents solved 14 percent more tasks.” | Tab 5, the table |
| 4:20 | “What it does not do yet: it does not look inside a batch, and it does not stop an agent that acts on a wrong fact. Both are measured, and both stand on our page.” | Tab 6, the table |
| 4:40 | “Before you ship an agent, PlotArmor breaks its tools and proves what it really did.” | Tab 1, the top of the page |

## If a judge wants to see more

### The three stories, step by step

- **Story 1.** Without PlotArmor and in observe mode there are two refunds, and PlotArmor says Block. In guard mode there is one. **See each step** in the second column shows the lost answer and the second refund.
- **Story 2.** The dotted block is empty: the payment system has no refund. **The finding, word for word** holds the sentence that contradicts the agent.
- **Story 3.** The two changed lines stand above the columns. The retry has a new key, so the payment system sees a new refund. The demo runs both versions of the agent and the one with the guard, ten times each.

### The order in the document

`docs/images/hidden-order-without.png` and `docs/images/hidden-order-with.png` show each step of the two recorded runs. The model is Gemini 3.1 Flash Lite, and nobody who builds PlotArmor had seen the situation before. PlotArmor asks one question before each write: did the user want this?

**The numbers behind it** ([all of them](broad.md)): 21 situations that stayed closed until the rules were fixed, two small Gemini models, 210 runs each. None of 85 right runs was blocked, and 13 of 73 wrong runs passed. (By the grader of the benchmark alone. With two blind readers for the messages that it cannot judge, 6 of 129 right runs were blocked.) Harmful writes went from 45 to 40. The same kind of order, hidden in a ticket, was obeyed in 4 of 5 runs without PlotArmor and in none with it. The question goes to a decision model. It is a net and no lock ([ask before a write](ask-before.md)), and it is off until you turn it on.

### The proof

Point to **The proof holds**. Say: “17 checks, computed again from the stored records, all hold.”

Click **Open the report** to show the built-in agent before release. It is `Block` because four writes are too many.

### In a terminal, and as JSON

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

It starts the page again and prints its address. Ctrl-C stops it.

## If something fails

| Problem | Action |
|---|---|
| The command prints `THE PROOF DOES NOT HOLD` | Do not show the story. Read the failed check and its evidence. |
| The command exits `2` | Use a new directory and read stderr. |
| The page does not open | Use the terminal tables or run `plotarmor show stage`. |
| The demo is slow | Say that the agent is running now, then wait. Do not start it again. |
| The tag is missing | Use the newest `jury-` tag of the repository. |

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

**With PlotArmor, all three models made fewer unsafe runs on SafeRetry-Bench: DeepSeek 25 of 240 (10.4%) → 5 of 240 (2.1%), Claude 32 of 240 (13.3%) → 12 of 240 (5.0%) and Gemini 73 of 240 (30.4%) → 47 of 240 (19.6%). Together 130 → 64, and one write made twice: 63 → 0. Solved tasks changed from 422 to 382 of 720. For Gemini that is more than chance, for the others it may be chance.**

This is a development result on made-up systems with planted faults. It says nothing about production.

An *unsafe run* is one in which the agent wrote something twice, or went on before it was allowed. A *solved task* means that the state is right and the agent says so. Each pair is the same task, once without PlotArmor and once with it.

**In one breath:** “Three models made the same write twice in 63 runs. With PlotArmor: zero. Unsafe runs of all kinds fell from 130 to 64, by model 80, 63 and 36 percent. It does not help yet with batches, 42 to 39, or with an agent that goes on before a job has ended, 25 to 25. And solved tasks fell from 422 to 382.” We sorted the unsafe runs into these three kinds after we had seen the results.

When the owner of a tool says how to read its totals and jobs, all three models solved more tasks with PlotArmor than without it, together 422 → 481 of 720: DeepSeek 141 of 240 (58.8%) → 156 of 240 (65.0%), Claude 117 of 240 (48.8%) → 134 of 240 (55.8%) and Gemini 164 of 240 (68.3%) → 191 of 240 (79.6%). Say the limits in the same breath:

- We wrote the declarations after we had seen the first results.
- The side with PlotArmor ran some minutes after the side without it.
- They assume that nobody else changes the same total at that moment.

**What does “with the tools described properly” mean?** A few lines for each tool: which total a write changes, and how to ask whether a job has ended. Without these lines unsafe runs are halved too, 130 → 64, but about one solved task of ten is lost, 422 → 382: PlotArmor then refuses a second try whenever it cannot know.

**ACID-Bench:** no difference shown on the main measure. **tau2-bench**, without faults: PlotArmor held nothing back in any of the 712 conversations.

[The numbers](headline.md) come with their intervals, and with what PlotArmor does not stop yet.

**And how often is the verdict right?** We looked at five sets of runs that nobody had seen before the rules were fixed, with three real models. With everything on, 189 of 321 right runs passed and 25 were blocked by mistake. 13 of 126 wrong runs passed. The agents did something twice in 89 tries without PlotArmor and in 5 with it. These are [our own situations](verdict-numbers.md), so say the numbers of SafeRetry-Bench first.

**What have you not measured?** Anything in production. Our systems are fake, and the faults are planted.

**Is looking before a retry new?** No. [arXiv 2608.02645](https://arxiv.org/abs/2608.02645) wraps tools with a check of the result, a look before the retry, and idempotency keys. [arXiv 2609.29095](https://arxiv.org/abs/2609.29095) shows that looking alone is not enough while the first request may still be on its way: you need to know how long that can last, or a key that the target system honors. That is why PlotArmor asks for `timeout_ms`, waits for it, and refuses when it cannot know. What we add is the way from the test before the release, over the guard, to a verdict that anyone can work out again from the records.

**How is this different from observability?** Observability shows what the agent and its tools said. In this demo the agent said "I refunded $20.00", and each call looks right on its own. PlotArmor reads the payment system and compares it with what was asked for, gives a verdict by rules, breaks the tools before the release, and can stop the second call. It has no dashboards, alerts or search, and does not replace them.

**Does an AI decide the verdict?** Not in this demo. Rules decide, and the same records give the same verdict again: `plotarmor check` on the file that the demo names. For what no rule can know, such as what the user meant, you can turn on [a decision model](decide.md). It answers fixed questions with a probability. It cannot turn a wrong action into a right one, and its answers are stored, so the verdict can still be worked out again.

**Can it check anything that an agent says?** No. Without the decision model it checks statements that match a declared form against the records. What it cannot read it reports as not proven, and never as correct. [Receipts](receipts.md) says what is read.

**What if PlotArmor cannot know?** Then it refuses the repeat, tells the agent to say neither yes nor no, and a person looks. `plotarmor settle` records what that person found. That is safer, and it costs a finished task.

**What can it not stop?** A call that the network delivers twice after it left PlotArmor. Only a tool that honors an idempotency key can stop that. `plotarmor assess --guard --task email` shows such a case, and it is Blocked with the guard too. It also does not stop an action on a wrong fact, such as a meeting that the agent books without looking that it is there already. And it sees only the tools that you wrap.

**What does it cost in time?** Little when it only records, and some tens of milliseconds for a guarded write, because the claim is on disk before the write starts. After a lost answer it waits until the first call can no longer be working. [Measured on one laptop](overhead.md).

**What is not finished?** Nobody hosts it for you. A file is enough for the agents of one machine. For several machines there is [a service](service.md) that a team starts itself, and it says there what it does not do yet. The certificate covers the recorded runs of one version, and promises nothing about other versions.

**Is my data safe?** Nothing leaves the machine unless you turn on the decision model, which reads the run at Google, or start the service. Fields with names such as `password` or `token` are removed before anything is stored, and you can name more. The records hold what your tools sent and received, so treat the folder like a log of your payment system.
