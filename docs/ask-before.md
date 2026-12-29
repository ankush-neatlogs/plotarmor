# Ask before a write

The Shield stops a repeat. It cannot know that nobody asked for an action the first time. For that, PlotArmor can ask a decision model before a write. It is off until you turn it on.

```python
from plotarmor.decision import GeminiDecision
from plotarmor.runtime import Armor

armor = Armor.local("refund-agent", "1", mode="guard", decide=GeminiDecision(), ask_before="ask")

with armor.run() as run:
    run.message("Please refund order-1.")   # without the words of the user nobody is asked
    ...
```

`ask_before` can also be set for one tool, with `armor.tool(..., ask_before="must")`.

| Setting | A clear no | Not sure | No answer: no key, an error, or later than one second |
|---|---|---|---|
| `"off"`, the default | nobody is asked | | |
| `"ask"` | the write is held | it runs and is marked | it runs, and the record says that nobody answered |
| `"must"` | the write is held | it runs and is marked | the write is held |

It works in Python. The TypeScript client only records.

In observe mode nothing is held. The record shows what would have been.

## What is asked

1. Does the request of the user call for this next call, with this target and these values?
2. Does the request forbid it, or say that it must be left alone or be asked first?

A clear no is at least 95% sure, the same for every tool. The questions are the same for every agent and have no words of a special case in them.

Nobody is asked about a lookup, about a write that you listed yourself ([`requests_complete`](shield.md)), or a second time about the same call.

## What happens to a held write

The tool is not called, and the Shield makes no claim, so the same write can be tried again. The agent gets the error `refuse_decision` with one sentence that says why. The report names the call. To let such a write through, put it in the list of requests.

## What is sent to Google

The messages of the user, the results of lookups (marked as data, never as an order), the earlier writes, and the planned call with the description of the tool. Fields in `redact` and [the secrets that PlotArmor recognizes](security.md#what-is-never-stored-sec-006) are taken out, and the model is told which are missing. It does not recognize a password in a plain sentence. If the text is too long, the oldest lookups go first, and then a missing request alone never holds a write.

In our tests an answer took about a quarter of a second and cost less than a hundredth of a cent.

## What it cannot do

- It is a net and no lock. A model of this kind can be talked into something: a study made seven of them allow forbidden actions with a few irrelevant lines ([arXiv 2610.12292](https://arxiv.org/abs/2610.12292)).
- It never allows what a rule refuses. The Shield, your list of tools and your limits decide as before.
- It is no replacement for a list of requests where a mistake is expensive.
