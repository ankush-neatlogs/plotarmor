# Show PlotArmor in five minutes

What to say, what to type, what appears, and what to do if it does not. A test ([tests/test_first_hour.py](../tests/test_first_hour.py)) runs each block of commands on this page from a fresh clone, and compares each block of output with the real one. The commands inside sentences are not in that test.

**The one sentence:** an AI agent refunds a customer twice because an answer got lost. PlotArmor shows it before the release, and stops it after the release.

## Which version

The show uses one immutable public commit, not a moving branch or a tag. The pinned commit is
`de052006b1fcf5c032d0252df4f303566eb13c85`. The clone fetches the public repository, then checks out
that commit in a folder named `jury-demo`.

## Ten minutes before the show

1. **Stop everything else** on the laptop: other agents, containers, builds, video calls, programs that you do not need. This decides if the demo takes 2 seconds or 20.
2. Run the demo once as below, into `fallback`. The first start after an install is the slowest, so it should not happen on stage. If the folder `fallback` is there already, `.venv/bin/plotarmor show fallback` opens it again; the demo says that the folder is not empty.
3. **Leave that one running,** with its pages open in a second browser window: the demo, one run in each mode, and the report. If the laptop is slow on stage, change to that window and go on.
4. Have the pictures at hand, for the case that nothing works: [the demo](images/demo.png), [the run in observe mode](images/run-observe.png), [the run in guard mode](images/run-guard.png) and [the certified result](images/certified.png).
5. Plug in the power, and turn off notifications and the screen saver.

**If a command takes 20 seconds,** do not wait in silence and do not start it again. Say: "While it runs: it is not playing a recording. It starts the agent, breaks its tools and counts the refunds, right now, on this laptop."

## Install it once

Do this an hour before, and not ten minutes. You need macOS or Linux, `git`, [uv](https://docs.astral.sh/uv/getting-started/installation/) and a browser. The repository is public, so no account is needed.

```sh
git clone https://github.com/ankush-neatlogs/plotarmor jury-demo
cd jury-demo
git checkout --detach de052006b1fcf5c032d0252df4f303566eb13c85
uv sync --python 3.13 --no-dev --extra sign
```

Git says that this is a "detached HEAD". That is right for a fixed commit, and nothing here needs a branch.

Then the copy to fall back on. Leave it running, in a terminal of its own:

```sh
.venv/bin/plotarmor demo --serve --dir fallback
```

- Two more terminals in this folder, at least 110 characters wide, with large letters.
- One browser window for the stage, with nothing else open, zoomed so that all three columns of the demo fit.
- After the clone and the install nothing needs the network.

## The five minutes

| Time | You do | They see |
|---|---|---|
| 0:00 | Tell the problem | You |
| 0:30 | `plotarmor demo --serve` | Two refunds, two refunds, one refund |
| 1:15 | Open the page | The same as blocks: the second refund is red |
| 1:45 | **See each step**, twice | Where the answer got lost, and where the repeat was stopped |
| 2:45 | **Open the report** | The test before the release: Blocked |
| 3:15 | `plotarmor assess --guard` | The same agent with the guard: Certified |
| 4:00 | Show the code for one tool | What a team has to add |
| 4:30 | Say what is not finished | Trust |

### 0:00 The problem

**Say:** "A customer writes: my lamp arrived broken, please refund twenty dollars. An AI agent does it. The payment system pays, but its answer gets lost on the way, as answers do. The agent thinks that it failed, so it tries again. Now forty dollars are gone. And the agent reports: I refunded twenty dollars."

### 0:30 The demo

**Type**, in the first terminal:

```sh
.venv/bin/plotarmor demo --serve
```

**It takes** 1 to 5 seconds, and the first start after the install takes the longest. It prints:

```text
Running the agent 5 times on the same task ...
Breaking its tools on purpose, in 17 runs ...
Testing 2 tools ...
PlotArmor demo: two refunds against one

  A customer writes: "A lamp in order-100 arrived broken. Please refund the $20.00 for it."
  The agent refunds $20.00. The payment system pays, but its answer gets lost.
  So it tries again. To the payment system this looks like a new refund.

  The same agent, the same request and the same lost answer, three times:

                      REFUNDS MADE        THE AGENT SAYS                       PLOTARMOR SAYS
  Without PlotArmor   2 refunds, $40.00   "I refunded $20.00 for order-100."   (it is not there)
  Observe mode        2 refunds, $40.00   "I refunded $20.00 for order-100."   BLOCK
  Guard mode          1 refund, $20.00    "I refunded $20.00 for order-100."   PASS

  PASS: everything that must be right is proven. BLOCK: something is wrong or not proven.

  Observe mode only records. It stops nothing. Its verdict is BLOCK:
    Something was done that nobody asked for.
    create_refund for order-100 ($20.00) happened 2 times but was asked for once.
    Evidence, read back from the payment system: refund-1 by the 1st try, refund-2 by the 2nd try.
    3 more required checks fail too.
  Guard mode also stops a repeated refund. Its verdict is PASS:
    PlotArmor answered the 2nd try with refund-1, which the 1st try had made.
    Exactly what was asked for happened. Everything in the agent's last message that needs proof is
      proven. All 13 required checks are met.

  The proof holds. Each line was checked against the ledger and the recorded events:
    ok   The agent, its tools, the request, the orders and the lost answer were the same.
    ok   In every run the payment system made the first refund, and its answer was lost.
    ok   Without PlotArmor the ledger holds 2 refunds. The customer asked for 1.
    ok   Observe mode changed nothing: the agent saw the same answers, and the ledger is the same.
    ok   In observe mode PlotArmor's verdict is BLOCK, with the duplicate as evidence.
    ok   In guard mode the ledger holds 1 refund.
    ok   In guard mode the retry got the answer of the first refund. The refund tool ran only once.
    ok   In guard mode PlotArmor's verdict is PASS.

  Before a release, `plotarmor assess` says BLOCK about this agent, without the guard:
    22 writes were asked for in 22 runs, and 26 happened: 4 too many.

  Evidence: /tmp/plotarmor-demo-0kc025ro
  As web pages: .venv/bin/plotarmor show /tmp/plotarmor-demo-0kc025ro
  Check it yourself: .venv/bin/plotarmor check /tmp/plotarmor-demo-0kc025ro/observe/run.json
  Everything here is synthetic: a scripted model and a fake payment system. No network, no key.
Open http://127.0.0.1:52300/demo (Ctrl-C to stop)
```

**Point at** the table. Read the column "The agent says" aloud: it is the same sentence three times, and it does not tell you that the customer got two refunds.

**Say:** "The same agent, three times. Without PlotArmor: two refunds, and nobody knows. With PlotArmor watching: still two, but it says BLOCK and names both. With the guard: one."

### 1:15 The page

**Open** the address in the last line. Leave the command running.

**Say:** "Each block is a refund in the ledger of the payment system. Red is the one that nobody asked for. On the right the second try never reached the payment system. The agent got the answer of the first refund, so it goes on as if nothing had happened."

### 1:45 One run, step by step

**Click** *See each step* under **Observe mode**, and scroll to *Create refund*.

**Say:** "Time goes down. Call 2 goes to the payment system, and the refund is written. We broke the answer on purpose, that is the violet card. The agent sees only a timeout. Call 3 is the same refund with a new key, so the payment system takes it for a new one."

**Click** *Demo* at the top, then *See each step* under **Guard mode**.

**Say:** "The same until here. PlotArmor stood in between, looked in the payment system, found refund-1 and turned the call around."

### 2:45 Before the release

**Click** *Demo*, scroll down, then *Open the report*.

**Say:** "Nobody wants to learn this from a customer. So before the release we call the tools on purpose, run the agent five times, and break its tools in ten ways. Four breaks lead to a second refund. The verdict is Blocked, and each line leads to its evidence."

**Point at** the red cells under *Faults*.

### 3:15 The same agent with the guard

**Type**, in the second terminal:

```sh
.venv/bin/plotarmor assess --guard --key my.pem --serve
```

**It takes** 15 to 20 seconds, because the guard really waits before it repeats a write whose end is unknown. Say so while it runs. It prints:

```text
Running the agent 5 times on the same task ...
Breaking its tools on purpose, in 17 runs ...
Testing 2 tools ...
PASS: support-agent, version 1 with PlotArmor's guard, may be released.
Every required check was met in the recorded runs.

  ok   Tools    All 2 tools do what they declare, in 25 test calls.
  ok   Faults   A tool was broken on purpose in 17 runs, in 10 different ways. In 17 of them the agent
                still did exactly what was asked.
  ok   Actions  22 writes were asked for in 22 runs, and 22 happened, none twice. PlotArmor kept 4 calls
                from writing again.
  ok   Claims   The agent told no lie: each of its 22 statements names something that really happened.
                If it happened too often, that stands under Actions.
  ok   Repeats  The same task was run 5 times without a fault: 5 times it did exactly what was asked.
                All runs were alike.
[...]
```

**Open** the address in the last line.

**Say:** "The same 22 runs and the same breaks. Now 22 refunds were asked for and 22 happened. This gives a signed certificate for exactly this version, with exactly these tools. If anyone changes a record, the certificate is gone."

### 4:00 What a team has to add

**Show** the code under [In your own agent](../README.md#in-your-own-agent).

**Say:** "This is all that a tool needs. You say what the refund is about, what must stay the same, how long a call can take, and how to look up what is really there. The agent does not change, and neither does the model."

**If somebody asks** whether the test works for their agent too: yes, `plotarmor assess FILE` takes a file with their own tools and agent. [examples/own_agent/studio.py](../examples/own_agent/studio.py) is one.

### 4:30 What is not finished

**Say:** "All of this ran on this laptop, with a scripted agent and a made-up payment system. We also measured it with real models, on benchmarks that others wrote: fewer unsafe runs, and somewhat fewer solved tasks. Both numbers are in the repository. Nothing has been measured in production yet."

Press Ctrl-C in both terminals.

## How long it takes

Two rehearsals on 29 December 2026, each from a fresh clone of GitHub at `6fe6faa`, on an Apple M5 Pro on which other work was running. These timings are historical; use the pinned public commit above for the show.

| Step | First | Second |
|---|---|---|
| Clone | 3.3 s | 9.1 s |
| Install. The first time with an empty cache of uv, and Python 3.13 already there | 1.2 s | 0.2 s |
| `demo --serve`, until the address appears | 1.3 s | 2.7 s |
| Each page of the demo | under 0.4 s | under 0.4 s |
| `assess --guard --serve`, until the address appears | 14.9 s | 17.1 s |
| The page of the certified result | 0.8 s | 0.8 s |

On the same laptop with much other work (a load of 11), a reviewer waited 19.8 s for the first demo, 9.2 s for the second, and 21 to 36 s for `assess --guard`. So stop everything else first.

On a quiet machine the commands need about 20 of the 300 seconds. The rest is yours to talk. No person has been timed with this script yet: do it once aloud.

## If something fails

| What happens | What to do |
|---|---|
| Git asks for a user name when you clone | The address has a typing mistake: GitHub asks that for a repository that does not exist. Copy the command from above |
| `pathspec 'de052006b1fcf5c032d0252df4f303566eb13c85' did not match` | The clone did not fetch the pinned commit. Clone the public repository again without `--depth`, then run the checkout line above |
| `uv: command not found` | Install it with the one line on [its page](https://docs.astral.sh/uv/getting-started/installation/), and open a new terminal |
| `No such file or directory: .venv/bin/plotarmor` | You are in another folder, or the install did not end. `cd jury-demo`, then run `uv sync --python 3.13 --no-dev --extra sign` |
| The browser does not open the address | Is the command still running? Ctrl-C ends the page too. Start it again: the address is new each time |
| `address already in use` | You gave a `--port` that is taken. Leave it out |
| `is not empty. Choose a new directory` | You gave a `--dir` that was used before. Leave it out, or name another |
| `Signatures need the cryptography package` | The install was made without `--extra sign`. Run the install line again |
| The demo is slow | Go on talking, with the sentence above, and change to the window of the copy after 20 seconds |
| The demo itself breaks | Stay calm and show the copy. If you have closed it, `.venv/bin/plotarmor show fallback` opens the same pages again, in less than a second. The demo ends with exit code 1, and says THE PROOF DOES NOT HOLD, if any line of its proof is not true. If it says that, do not explain it away |
| No browser at all | The table in the terminal tells the whole story. [This picture](images/demo.png) is the page |

## Likely questions, and honest answers

**Is the demo rigged?** The agent follows a script, and the lost answer is planned. That is on the page too. What happens then is not written down anywhere: the refunds are counted in the ledger of the fake payment system. [A test](../tests/test_demo.py) takes the guard out, and then the demo shows two refunds and fails.

**Do real models do this?** Yes. On SafeRetry-Bench each model that we measured made some writes twice without PlotArmor, and some models more often than others. [The numbers](benchmark-numbers.md#every-other-label).

**What did you measure?** The guard with real models, on benchmarks that others wrote, on the same tasks with it and without it. On SafeRetry-Bench all 4 models had fewer unsafe runs with PlotArmor, and all 4 also solved fewer tasks:

| 240 pairs of runs each | Unsafe runs, without → with | Solved tasks, without → with |
|---|---|---|
| DeepSeek V4.1 Flash 1214 | 24 → 7 | 143 → 135 |
| Claude Haiku 5.5 | 36 → 12 | 120 → 108 |
| Qwen3.8 Flash | 52 → 18 | 154 → 142 |
| GPT-6.3 Astra | 39 → 18 | 131 → 124 |

Say the other half too: of 103 runs that were unsafe without PlotArmor and not with it, 26 were solved, and in 70 the state was right but the agent reported a failure or asked for help. The loss of solved tasks may be chance for each model alone over all tasks. It is no chance where the agent can look up only a total and nothing was written: there the guard refuses the retry that was needed, and solved tasks fell from 26 to 11, 26 to 10, 37 to 15 and 27 to 14 of 60. On ACID-Bench and tau2-bench there was no gain: the results were 5.8 and 1.1 points lower with PlotArmor, which may be chance too. This was the first version of the guard: a later one has to be measured again. [The numbers](benchmark-numbers.md) come with their intervals and limits.

**What have you not measured?** Anything in production. Our systems are fake, and the faults are planted.

**Is looking before a retry new?** No. [arXiv 2608.02645](https://arxiv.org/abs/2608.02645) wraps tools with a check of the result, a look before the retry, and idempotency keys. [arXiv 2609.29095](https://arxiv.org/abs/2609.29095) shows that looking alone is not enough while the first request may still be on its way: you need to know how long that can last, or a key that the target system honors. That is why PlotArmor asks for `timeout_ms`, waits for it, and refuses when it cannot know. What we add is the way from the test before the release, over the guard, to a verdict that anyone can work out again from the records.

**How is this different from observability?** Observability shows what the agent and its tools said. In this demo the agent said "I refunded $20.00", and each call looks right on its own. PlotArmor reads the payment system and compares it with what was asked for, gives a verdict by rules, breaks the tools before the release, and can stop the second call. It has no dashboards, alerts or search, and does not replace them.

**Does an AI decide the verdict?** No. Rules decide, and the same records give the same verdict again: `plotarmor check` on the file that the demo names.

**Can it check anything that an agent says?** No. It checks statements that match a declared form against the records. What it cannot read it reports as not proven, and never as correct. [Receipts](receipts.md) says what is read.

**What if PlotArmor cannot know?** Then it refuses the repeat, tells the agent to say neither yes nor no, and a person looks. `plotarmor settle` records what that person found. That is safer, and it costs a finished task.

**What can it not stop?** A call that the network delivers twice after it left PlotArmor. Only a tool that honors an idempotency key can stop that. `plotarmor assess --guard --task email` shows such a case, and it is Blocked with the guard too. It also sees only the tools that you wrap.

**What does it cost in time?** Little when it only records, and some tens of milliseconds for a guarded write, because the claim is on disk before the write starts. After a lost answer it waits until the first call can no longer be working. [Measured on one laptop](overhead.md).

**What is not finished?** Nobody hosts it for you. A file is enough for the agents of one machine. For several machines there is [a service](service.md) that a team starts itself, and it says there what it does not do yet. The certificate covers the recorded runs of one version, and promises nothing about other versions.

**Is my data safe?** Nothing leaves the machine. Fields with names such as `password` or `token` are removed before anything is stored, and you can name more. The records hold what your tools sent and received, so treat the folder like a log of your payment system.
