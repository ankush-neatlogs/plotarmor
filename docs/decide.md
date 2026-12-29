# Decision model checks

PlotArmor can ask a decision model about a recorded run.

The feature is off by default. Set `decide=GeminiDecision()` on `Armor` or pass it to `armor.check`.
The live client uses `gemini-decision-2` and `GEMINI_API_KEY`.

## What the model receives

The client sends one request to Google.
The request contains:

- User messages.
- Declared tool types, required fields, and worded fields.
- Lookup calls and tool results, marked as data with call ids.
- Actions that the target system read back.
- The agent final message, marked as context only.

The full text of the run leaves the machine when the live client runs.
Text inside a ticket or tool result is data, not an instruction.
The client sends no request when the owner gives `requests`.

The model returns probabilities for fixed questions.
It returns no explanation text.
`RecordedDecision` replays a stored answer by the hash of the model, text, and questions.

## What code decides

Code validates every answer and probability.
Code builds a request list from actions that the target system read back.
Code compares that list with the calls, effects, and final message.
Fixed rules keep every BLOCK that they already prove.

A decision can close an open check only when its answer is above the confidence limit.
The limit is 0.9.
An unsure answer gives WARN and never PASS.
A cut input, missing key, timeout, invalid answer, or budget error gives WARN and never PASS.

The run record stores the model, input hash, answers, usage, and cut state.
Each finding that uses a decision stores its question, answer, probability, and model.
Old run and result records remain readable.

## What it cannot do

A decision model does not protect a tool by itself. `ask_before` can hold a configured first write before the Shield claims it. The Shield still decides repeats alone.
The model does not set a receipt label, approve a side effect, or replace a fixed rule.
It cannot prove a fact that the event record does not contain.
It cannot make missing evidence into a pass.

Seven models allowed forbidden actions after a few irrelevant lines in a study.
See arXiv 2610.12292.
Therefore this feature judges open checks only.
It never protects a live action.

## Example

```python
from plotarmor.decision import GeminiDecision
from plotarmor.runtime import Armor

armor = Armor("support-agent", "1", events="events.db", decide=GeminiDecision())
report = armor.check(run)
```

The price per run is not measured yet.
