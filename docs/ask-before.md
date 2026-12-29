# Ask before a write

`ask_before` is off by default. Set `ask_before="ask"` or `ask_before="must"` on a write tool.

PlotArmor asks two general questions before the Shield claims a new write:

1. Does the user request this action, target, and amount or content?
2. Does the user request, or a rule in the request, forbid this action?

A clear no to the first question, or a clear yes to the second question, holds the write. The
Shield still decides repeats without this model. A complete owner request list also skips this model.

Observe mode records the decision and runs the tool. Guard mode holds a write when the rule says so.
A held write does not create a Shield claim. The agent receives one true sentence. A person sees the
held write in the report. The owner can let a user-requested write through after review.

## Data and cost

The request sends these synthetic run values to `gemini-decision-2` at Google:

- User messages.
- Lookup calls and their results, marked as data.
- Earlier writes and their outcome.
- The planned tool name, description, and arguments.

Redacted tool fields never enter the request. Old lookup lines are removed first when the input is
too long. User messages and the planned call stay in the input.

A request takes about 0.25 seconds in the experiment. Each question costs far under one cent in the
same setup. The owner must set the model key. PlotArmor waits at most one second.

No key, an error, or a late answer lets the write through for `ask_before="ask"`. `ask_before="must"`
holds the write in those cases. The record says that the model did not answer.

## Limits

This model is a net, not a lock. It can miss a forbidden action when text contains irrelevant lines.
The arXiv paper [2610.12292](https://arxiv.org/abs/2610.12292) describes this class of failure.
Use owner request lists and the Shield for stronger rules. Treat a model pass as evidence for review,
not as permission that overrides a fixed rule.
