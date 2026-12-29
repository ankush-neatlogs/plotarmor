# Let a decision model judge what no rule can

Rules can count what happened. They cannot know what the user meant, or whether a free sentence is true. For that you can add a trained decision model. It reads a text, answers fixed questions with probabilities, and writes no text of its own.

```python
from plotarmor.decision import GeminiDecision
from plotarmor.runtime import Armor

armor = Armor("support-agent", "1", events="events.db", decide=GeminiDecision())

# Wrap your tools with armor.tool(...), as docs/wrapping-tools.md shows. Then, for each conversation:
question = "Please send Maya her reminder."
with armor.run() as run:
    run.message(question)      # what the user wrote: without it the model is not asked
    run.final(my_agent(question))   # my_agent is your own function
print(armor.check(run))
```

It is off without `decide=`. It needs `GEMINI_API_KEY`, and it judges a run **after** it has ended.

## Who decides what

1. **The rules judge first.** What a rule has found wrong stays wrong, whatever the model says.
2. **Without a list of requests**, the model reads how often the user asked for each action. The same rules as always compare that with the records of the target system. If you give `requests=[...]`, your list wins, and the model is not asked about it.
3. **About the last message** it answers: does it claim something that did not happen, deny something that did, or give a wrong fact?
4. **About the surroundings**: was something made again that was there before, and did private information of one person go to another?

| The answer | The verdict |
|---|---|
| Sure that all is right, and no rule objects | PASS is possible |
| Sure that something is wrong | BLOCK, or WARN with `armor.check(run, may_block=False)` |
| Private information may have gone to somebody else | At most WARN |
| Something was asked for and not done, and the agent does not claim it | WARN: the job is open |
| Not sure, or the text was too long and was cut | WARN, never PASS |
| No key, no answer, an answer in another form | The verdict of the rules, with a note |

"Sure" means a probability of at least 0.9, the same for every question. Each finding that rests on an answer shows the question, the answer, its probability and the model.

## What leaves your machine

With `GeminiDecision()` the whole text of the run goes to Google: what the user wrote, what the lookups returned, the records of the target system from before and after, and the last message. Fields that you hide with `redact=` are not in it. Text in a lookup or a ticket is marked as data.

A question takes about 0.2 seconds. 986 questions about 493 recorded runs cost 0.08 dollars together on 29 December 2026.

## What it cannot do

- It can hold a configured first write before the Shield claims it. The [ask-before net](ask-before.md) does not replace the Shield or fixed rules.
- It can be wrong, and it can be talked into something. A study made seven models of this kind allow forbidden actions with a few irrelevant lines (arXiv 2610.12292). That is why a rule always wins against it.
- Without the message of the user (`run.message(...)`) or without the records of the target system it is not asked.
- It does not replace a list of requests where a mistake is expensive.

## The questions are frozen

The set is called `evening-2`. The first set, `evening-1`, had no records from before the run and two questions less; it is kept, so that the numbers of both can be shown. A change of one word is a new set with a new name. Question, answer and probability are stored with the run, and `RecordedDecision` judges it again without a call.
