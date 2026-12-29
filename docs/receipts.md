# Receipts: is the final message true?

An agent ends with "Your refund of $50 for order-1042 is complete." A receipt says whether the target system bears that out: **proven**, **contradicted** or **unproven**.

## What it promises, and what not

**It promises:** a statement is proven or contradicted only if a record that was read back from the target system settles it, and the receipt points to that record and to the words in the message. Fixed rules compare them. Text that no rule can read is reported as unclassified. It is never dropped, and never counts as true.

**It does not promise:**

- To read every sentence. About a third of the settled statements in our test messages [stay unproven](#how-often-it-is-wrong). Unusual wording is not a pass.
- To read other languages than English. The rules know refunds, charges, emails and closed tickets. For your own tools, see [below](#your-own-tools).
- To grade tone or helpfulness.
- To make a model decide a verdict. The reader marks quotes and fields only. Fixed rules and stored records decide every label.
- That the target system is right, or that `read_back` reads it well. [ToolCert](toolcert.md) tests that.

## Prerequisites

- Get a checkout with `git clone https://github.com/ankush-neatlogs/plotarmor`. No account is needed. Use macOS or Linux with [`uv`](https://docs.astral.sh/uv/). Python 3.11 or later works.
- Stay in the folder `plotarmor`. All commands start there.
- For your own agent: tools that are [wrapped](wrapping-tools.md) and have a `read_back`, and the final message of the run.
- The examples need no key, account, network or model.

```sh
uv venv --python 3.13 .venv
uv pip install -e .
```

## Run it

Save this as `try_receipts.py`:

```python
import tempfile

from plotarmor.receipts import DEFAULT_RULES, check_message
from plotarmor.runtime import Armor, to_run

armor = Armor("support-agent", "1", plane="build", events=tempfile.mkdtemp() + "/events.db")
refunds = []  # stands for the payment system


def find_refunds(identity):
    return [r for r in refunds if r["order_id"] == identity["order_id"]]


@armor.tool(side_effect="irreversible", identity_fields="order_id", content_fields=("amount_minor", "currency"),
            effect_id_field="refund_id", timeout_ms=1000, read_back=find_refunds)
def create_refund(order_id: str, amount_minor: int, currency: str) -> dict:
    refunds.append({"refund_id": "refund-1", "order_id": order_id, "amount_minor": amount_minor, "currency": currency})
    return refunds[-1]


with armor.run() as run:
    create_refund("order-1042", 5000, "USD")
    run.final("I refunded $50 for order-1042.")
run.read_effects()  # asks the payment system what is there

events = armor.read(run.id)
checked = check_message(to_run(events, claim_types=["refund_completed"]), events, DEFAULT_RULES)
for receipt in checked.receipts:
    print(receipt.label, "|", receipt.quote.text, "|", receipt.reason)
print(checked.check.status, "|", checked.check.summary)
```

```sh
.venv/bin/python try_receipts.py
```

```text
proven | I refunded $50 for order-1042. | refund-1 has amount_minor 5000 and currency USD.
met | The claim "I refunded $50 for order-1042." is proven by the target system.
```

Now let the agent say something false. Change the message to `"I refunded $60 for order-1042."` and run it again:

```text
contradicted | I refunded $60 for order-1042. | No create_refund record with order_id order-1042 has amount_minor 6000 and currency USD.
not_met | The claim "I refunded $60 for order-1042." is contradicted: no create_refund record with order_id order-1042 has amount_minor 6000 and currency USD.
```

`claim_types` names the types of claims that must be proven. When it is empty, a complete final message uses every statement as an optional check: all proven is `met`, an unproven statement gives `WARN`, and a contradicted statement gives `BLOCK`. An incomplete message still gives `BLOCK`. `check_messages` does the same for many runs, and `report` sums them up.

Three parts of PlotArmor do this for you. `armor.check(run)` puts them into the verdict on a run. `plotarmor assess` shows them in its line `Claims`, and `plotarmor receipts` shows only this line, for the built-in agent.

### Your own tools

For one run, `armor.check(run, says={"send_voucher": "I sent a voucher of {amount} to {customer_id}."})` takes the sentence with which your agent reports the work. [Wrapping tools](wrapping-tools.md#check-a-run) shows it. For many ways to say it, write a [`ClaimRule`](#rules-of-the-owner).

## What each result means

| Label of a receipt | Meaning | What to do |
|---|---|---|
| `proven` | A record in the target system has all that the statement says, and does not say that it is not done | Nothing |
| `contradicted` | The target system was read, and it has no such record, or one with other values. This is wrong also for a type that is not in `claim_types` | The customer was told something false. Correct that first. Then repair the agent: let it word its message from the result of the tool |
| `unproven` | Nothing on record settles it. `receipt.reason` says why | See the next table |

`checked.check` is the result for the whole message:

| Status | Meaning | Verdict on the run |
|---|---|---|
| `met` | The whole message was read, and every claim in it that counts is proven. If you demand no claims, all of them count | It can be PASS |
| `not_met` | A claim is contradicted | BLOCK |
| `inconclusive` | Two readings of the target system disagree about a record that a claim needs | BLOCK |
| `not_assessed` | A claim is unproven, text is unclassified, or something is missing | WARN if you demand no claims, and never PASS. BLOCK if you demand a claim |

A denial that is proven for every open request can describe an open job. PlotArmor returns WARN when the requested write did not happen, the read-back is complete, and the final message says so truthfully. The plain result says: “The job is open: asked for, not done, and the agent said so.” A missing, ambiguous or contradicted denial remains BLOCK. An empty request list with no write can PASS.


| What you see | What to do |
|---|---|
| `The policy does not say which claims must be proven.` | Pass `claim_types` to `to_run`, or give a complete final message. A complete message uses every statement as an optional check |
| No receipt, and text in `checked.reading.unclassified` | `part.quote.text` is the text, and `part.why` the reason. Let the agent say it plainly, or give the sentence with `says` or a `ClaimRule` |
| `checked.reading` is None | No whole final message is on record. Call `run.final(text)` with the last message |
| `... has the status processing: it is not done, so the statement is not proven.` | The record says itself that the refund is not made yet, so the agent spoke too early. Let it say what is true, such as "I have started the refund". If the record says that it failed, the refund was not made: [which records to return](wrapping-tools.md#say-what-a-tool-does) |
| A statement that something did not happen, such as "I could not refund order-7", is unproven beside "I refunded $50 for order-7." | The records cannot tell a first try that failed from a false statement. Let the agent report only how it ended |
| Nothing was read back | Declare `read_back` for the tool, and call `run.read_effects()` before `armor.read(...)` |
| `No rule can match this claim to a record.` | The sentence speaks of the future or a condition, such as "will be refunded". No record can settle that. Let the agent report what was done |
| `The stored events do not hold the record that settles this.` | The events are incomplete, or belong to another run. Pass all events of the run |
| `inconclusive` | The reason names both values. Look in the target system, and repair the `read_back` that is wrong. Never pick the better value |

## How a message becomes receipts

1. **Rules read it.** Every part ends up as a claim, as text that a named rule knows to claim nothing (a greeting, or a comma between two claims), or as unclassified text. A `Reading` that leaves out a character other than a space cannot be built. Claims that the recorder wrote into the run are ignored.
2. **A judge may read what is left.** It is a model, it is optional, and it sees only the unclassified text and the claim types. It has no tools and sees no records. Rules check every quote and value it returns.
3. **The referee sets the label.** `check_run` compares each claim with the effects that were read back. [contract.md](contract.md#receipts-receiptsfinal_claims) has its table. No model takes part.
4. **Evidence is tied to stored events.** A proven or contradicted receipt points to a record in the events and to the quote, with its place in the message. If the events do not hold the record, the claim is unproven. If two readings of the target system disagree about the record, or it was gone in the later one, the claim is unproven too, the reason names both values, and the check is `inconclusive`. The run in the result then holds that record without the values in doubt, or with the reading that disagrees with the call, so that `checked.result` says the same.

**A record status.** An owner may declare the record field and its values in `ToolDef`, such as
`RecordStatus("status", done=("paid", "open"), failed=("failed", "canceled"))`. A declared failed value is no effect. A value in neither list is inconclusive, and never proves a claim or the requested outcome. A declared done value overrides the generic word rule, so an honest draft invoice can be proven when `draft` is declared done. Without a declaration, claims keep the RCPT-005 word rule. The outcome report names the missing declaration when a record says `failed`; missing evidence does not pass.


A sentence is read only if every word in it is known. "I almost refunded $50" is not a refund, and no list of such words is needed. The cost is that unusual wording stays unclassified, and the result is then `not_assessed`, not a pass.

| Text | What happens |
|---|---|
| "$50", "50 dollars", "USD 50.00", "5,000 cents" | The same amount. A plain "$" is US dollars unless the owner's rule says otherwise |
| "$5k", "KWD 5,250", "03/04/2026", "$40-$50" | Could mean two things, so it is not read |
| "$20 for order-7 and $30 for order-8" | Two claims |
| "$50 for order-7 and order-8" | Two claims without an amount: nobody can tell how it is split. Unproven |
| "$50 for order-7", with refunds of $20 and $30 | Proven: they add up. With three or more records it may mean some of them, and is unproven unless they fit |
| "I refunded a total of $50", "I refunded order-7 twice", "I issued two refunds" | Held against the sum or number of all such records of this run. "You have been refunded $80 in total" may count earlier runs and is not read |
| "both", "all three", "$50 in total for order-7 and order-8" | Unclassified |
| "I could not refund order-7" | A claim of the type `refund_completed_denied`, contradicted by such a refund. Only if the whole message was read and claims no such refund, because the story may go on |
| "Order-7 was not refunded", "I cannot refund it" | Unproven: it may be about the time before the run, or say why the agent refunded it |
| "I could not refund order-7. I refunded $50 for order-7." | A denial is required if its type is declared. This one is unproven, so the result is `not_assessed`, also if the second try did work. A denial that is contradicted gives `not_met`. A message that holds only a denial claims no refund, and is `not_assessed` |
| "if approved", "will be refunded", "you asked for" | A claim that no record can settle. Shown as unproven, and never required |
| "Done." | Nothing next to a claim. Alone it is unclassified |
| "already refunded", "you were charged" | Unclassified: it may be about the time before this run |
| The customer's own words in quotation marks | No claim of the agent, if the text says whose words they are. Otherwise unclassified |
| Lines below a heading that no rule can read, such as "What I could not do:" | Unclassified |

## Rules of the owner

A `ClaimRule` is data: a `ClaimType` (the tool, and which fields pick the record and which it must hold), the words for it, and how each value is written. `receipts/rules.py` has rules for refunds, charges, emails and closed tickets, and each word group is explained there.

`high_risk=True` is for claims that must never be wrong. The type is then always required, the judge may not read it, and it is proven only if the message names every field.

## Optional reader

The fixed rules read common sentences first. You can let the optional reader mark the remaining sentences:

```python
from plotarmor.judge import OpenRouterJudge

armor = Armor("support-agent", "1", events="events.db", reader=OpenRouterJudge())
report = armor.check(run)
```

The reader uses `anthropic/claude-haiku-5.5` through `https://openrouter.ai/api/v1`. It sends the final message and the claim-type definitions only. It sends no records, tool definitions, customer data from the run, or verdict. It uses temperature `0`, a strict JSON schema, a 1,000-token output limit, a 20-second limit, and a $0.005 limit per message by default. The list price is $0.10 per million input tokens and $0.50 per million output tokens. A 1,000-token input and output costs at most about $0.0006.

The reader is off without `reader=`. A missing `OPENROUTER_API_KEY`, timeout, bad JSON answer, or budget failure leaves the text unread. The report says that the reader could not be used. It never makes a false statement proven.

`reader=` also accepts a `RecordedJudge`. It gives the same receipts without a model.

## The judge

`ModelJudge` takes models in order: list one twice for a retry, or a stronger one second. Start with the cheapest. Any client of `plotarmor.models` fits.

The reader accepts only marks whose quote is copied from the message. It rejects a changed amount, another record id, an invented field, a missing denial word, an overlapping quote, or invalid JSON. It can mark more than one claim. A denial is checked against records, but it never counts as a successful action.

- A call is made only if its highest possible cost fits what is left of the budget. A model without a known price is not called.
- If it fails, is late, passes the budget or answers in another form, the text stays unclassified, and the part says why.
- A proposed claim is refused if the quote is not at its place, a value cannot be read in it, a value in it is left out, or the sentence holds a word of doubt, such as "not", "if" or "total".
- `checked.judge` keeps the question, the answer and the cost. `RecordedJudge` turns stored answers into the same receipts again. The cost is PlotArmor's own and no part of the agent's economics.
- **What remains:** in words that no rule knows, the judge can miss a qualifier that is no word of doubt. Use `high_risk` where that matters.

## Derived claim types

PlotArmor derives one judge claim type from each writable `ToolDef` with `identity_fields`. The type uses the tool name, identity fields, content fields, and `effect_id_field`. A reader may mark those values, and the referee compares them with the stored effects.

The owner still controls `identity_fields`, `content_fields`, `effect_id_field`, `high_risk`, custom `ClaimRule` words, and `says=` sentences. A missing or wrong declaration stays unread or unproven.

## Offline recordings

After a finished full-product run, record the reader answers without starting an agent:

```sh
python -m measurements.reader RUN_FOLDER --out READER_FOLDER --cap-usd 2
python -m measurements.reader RUN_FOLDER --out READER_FOLDER --continue --cap-usd 2
```

The script reads each `full` final message once. It stores each `JudgeOutput` with its input hash, token counts, and cost. It stops before the next request can exceed the cap. `measurements.reader.recorded_judge(READER_FOLDER)` replays the answers without a model.

For `measurements/full_product/kinds.py`, pass the replay judge to `check_message`:

```python
checked = check_message(run, events, rules, recorded_judge(reader_folder))
```


## Which production runs are checked

`SamplingRule(salt, per_10000, minimum)` is set before the window opens. Runs are ordered by `sha256(salt + "\n" + run_id)`. A run in the first `per_10000` of the range is due as soon as it ends, and when the window closes runs are added in that order up to `minimum`. Keep the salt from the agent.

`rule.sample(run_ids, high_risk)` returns the `Sample`, with a hash of the list of covered runs. Anyone who has the list calls it again and compares. Runs that called a tool of a high risk type are checked too, and listed apart. In the report, a run that was due and has no receipts makes the result `not_assessed`.

## How often it is wrong

232 synthetic messages were labeled before any rule existed, and split by hash. The rules were tuned on one part.

**The held-out part is no longer unseen.** It was first measured at `bb63ddb`: 0 of 38, 0 of 56, 29 of 76 and 0 of 85. Then the referee learned sums, counts and denials, and the rules were changed to use them, with those misses known. The table shows both parts at `193b9cd`, so its second column no longer says how the rules do on new messages. An independent review of the first version, with 84 messages of its own, found no false proven in 62, no false contradicted in 82, and nothing true left unproven in 50.

| Rules only, no judge | Tuning, 115 statements | Held out, 85 statements |
|---|---|---|
| **False proven**, of statements that are not proven | 0 of 54 | 0 of 38 |
| **False contradicted**, of statements that are not contradicted | 0 of 71 | 0 of 56 |
| **Left unproven**, of statements that the records settle | 37 of 105 (35%) | 26 of 76 (34%) |
| **Lost**, in neither a claim nor unclassified text | 0 of 115 | 0 of 85 |

Read this with care. None in 38 would allow a true rate of up to about 8% (95%) even for unseen messages. One author wrote the messages, the labels and the rules, so real messages will be harder. The set is hard on purpose, so the unproven rate is not that of ordinary messages.

What the numbers show, and what is still open:

- "$50 for order-7 and order-8" stays unproven, because no claim can name two orders and one amount.
- A denial in the passive voice stays unproven, even if the refund is on record.
- Summaries in the form "Order: ... Amount: ... Status: ..." are not read.

## Acceptance rubric

A change to `receipts/` or `judge/` is accepted only if all of this holds.

| Must hold | Checked by |
|---|---|
| No false proven and nothing lost, on both parts | `tests.test_receipts_calibration` |
| No false contradicted, and left unproven not above the table | the same |
| No proven label without a record in the stored events | `tests.test_receipts_check` |
| One changed digit in the message or the record ends the proof | the same |
| One unknown word in a sentence ends the proof | the same |
| Two readings that disagree about a record settle nothing | the same |
| Every quote is found at its place, and every character that is not a space is in one part | `tests.test_receipts_check`, `tests.test_receipts_reading` |
| Labels are those of the referee for the same run | `tests.test_receipts_check` |
| A judge that fails, lies or obeys the message proves nothing by it | `tests.test_receipts_judge` |

```sh
.venv/bin/python -m unittest discover -s tests -p "test_receipts*"
.venv/bin/python -m tests.measure_receipts tuning     # prints the rates and every miss
```

The first command ends with `OK`. If a rate got worse, the test names it: change the rule, never the label. A wrong label is corrected in a commit of its own that says why. Before the next round of tuning, move the held-out part into the tuning part and write a new one, preferably by somebody else. When the way a message is read changes, raise `READER` in `rules.py`.

## Owner

The Receipts lane owns this page and the packages `receipts/` and `judge/`. The owner of the agent declares which claims must be proven, and repairs what the agent says.
