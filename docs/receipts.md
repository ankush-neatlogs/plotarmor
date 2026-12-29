# Receipts

An agent ends with "Your refund of $50 for order-1042 is complete." A receipt says whether the target system bears that out: **proven**, **contradicted** or **unproven**.

```python
from plotarmor.receipts import DEFAULT_RULES, check_message

checked = check_message(run, events, DEFAULT_RULES)   # run = to_run(events)
for receipt in checked.receipts:
    print(receipt.label, receipt.quote.text, receipt.reason)
print(checked.check.status, checked.check.summary)
```

`run` and `events` are the recorded run and its stored events. `check_messages` does the same for many runs, and `report` sums them up.

## How a message becomes receipts

1. **Rules read it.** Every part ends up as a claim, as text that a named rule knows to claim nothing (a greeting, or a comma between two claims), or as unclassified text. A `Reading` that leaves out a character other than a space cannot be built. Claims that the recorder wrote into the run are ignored.
2. **The record reader checks whole statements that the owner rules leave open.** It uses the tool names and the records of this run.
3. **A judge may read what is left.** It is a model, it is optional, and it sees only the unclassified text and the claim types. It has no tools and sees no records. Rules check every quote and value it returns.
4. **The referee sets the label.** `check_run` compares each claim with the effects that were read back. [contract.md](contract.md#receipts-receiptsfinal_claims) has its table. No model takes part.
5. **Evidence is tied to stored events.** A proven or contradicted receipt points to a record in the events and to the quote, with its place in the message. If the events do not hold the record, the claim is unproven. If two readings of the target system disagree about the record, or it was gone in the later one, the claim is unproven too, the reason names both values, and the check is `inconclusive`. The run in the result then holds that record without the values in doubt, or with the reading that disagrees with the call, so that `checked.result` says the same.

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

## Statements about records

The record reader takes what the rules of the owner leave over. Nobody has to declare anything for it: it knows the name of the tool and the records of the run. It reads one plain form, in the active or the passive voice:

> [I] created [the] shipping label L-23 for order O-41 for $42.00.

**A statement counts only if every part of it is understood.** Anything else is an open statement. It is unproven, its receipt names the part that nobody understood, and it keeps the run from passing.

| Part | Understood if |
|---|---|
| Who | "I", "we" or nobody is named, and a call of this run made the record. "Jay sent it" is open |
| What was done | The verb is that of the tool, in the past, and the words after it are the end of the tool's name: "shipping label" or "label" for `create_shipping_label` |
| Which one | The id after it is in the field for this thing: `label_id` or `id`, never `order_id` |
| Beside it | "for order O-41" is `order_id`. "to project P-2" is `to_project_id` or `new_project_id`, and "from" is the other one. If a record names two orders and the statement does not say which, it is open |
| People | "to" is the recipient, "from" the sender, "via" the carrier |
| How much | The record has one amount, in minor units (`amount_minor`), with a `currency`. A plain `amount` of 5000 can be $50 or $5,000, so it is open. So is an amount beside a fee, a tax or a quantity |
| When | The field of the action itself, such as `created_at` for "created". A `date` can be that of a flight |
| How often | "two labels for order O-41" is held against the number of such records. Not together with an id or an amount |
| That it worked | A `status` or `state`, in the record or in the answer of the call, is one of a few known good ones, such as `succeeded` or the verb itself. A flag that nobody knows is a reason to doubt |

For example, `create_shipping_label` wrote two records for order `O-41`, with the labels `L-22` and `L-23`:

| Statement | Result |
|---|---|
| "Created shipping label L-23 for order O-41." | Proven by the second record |
| "Created a shipping label for order O-41." | Open: two records fit |
| "Created only one shipping label for order O-41." | Contradicted: there are two |
| "Created shipping label L-23 for order O-42." | Contradicted: the record says O-41 |
| "Created shipping label with ID O-41." | Open: O-41 is no label |
| "[ ] Created shipping label L-23." | Open: nobody understands the box |

A difference is `contradicted` only if the id picks one record, and the other value has the same role and kind there. After an unread line without a full stop, which can be a heading such as "Planned", every later statement is open.

**It reads little.** On 4,761 messages of real models it settled 2 statements. [The measurement](claims-on-real-messages.md) has the numbers. For the sentences of your own agent, declare a rule, or use `says`.

The claim type is the name of the tool. It is required only if you declare it. `records=False` turns the reader off. With a judge, an open statement stays unclassified, so that the judge can still read it.

## Rules of the owner

A `ClaimRule` is data: a `ClaimType` (the tool, and which fields pick the record and which it must hold), the words for it, and how each value is written. `receipts/rules.py` has rules for refunds, charges, emails and closed tickets, and each word group is explained there.

`high_risk=True` is for claims that must never be wrong. The type is then always required, the judge may not read it, and it is proven only if the message names every field.

## The judge

`ModelJudge` takes models in order: list one twice for a retry, or a stronger one second. Start with the cheapest. Any client of `plotarmor.models` fits. **No live model has been tried**: that needs the dollar cap on the board.

- A call is made only if its highest possible cost fits what is left of the budget. A model without a known price is not called.
- If it fails, is late, passes the budget or answers in another form, the text stays unclassified, and the part says why.
- A proposed claim is refused if the quote is not at its place, a value cannot be read in it, a value in it is left out, or the sentence holds a word of doubt, such as "not", "if" or "total".
- `checked.judge` keeps the question, the answer and the cost. `RecordedJudge` turns stored answers into the same receipts again. The cost is PlotArmor's own and no part of the agent's economics.
- **What remains:** in words that no rule knows, the judge can miss a qualifier that is no word of doubt. Use `high_risk` where that matters.

## Which production runs are checked

`SamplingRule(salt, per_10000, minimum)` is set before the window opens. Runs are ordered by `sha256(salt + "\n" + run_id)`. A run in the first `per_10000` of the range is due as soon as it ends, and when the window closes runs are added in that order up to `minimum`. Keep the salt from the agent.

`rule.sample(run_ids, high_risk)` returns the `Sample`, with a hash of the list of covered runs. Anyone who has the list calls it again and compares. Runs that called a tool of a high risk type are checked too, and listed apart. In the report, a run that was due and has no receipts makes the result `not_assessed`.

## How often it is wrong

The table below is about the rules of the owner. For the record reader, `tests.test_receipts_variants` makes more than 700 wrong variants of true statements about eight tools, and none is proven. The author of the reader wrote them, so they do not show how often it is wrong on other messages.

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
| The record reader proves the true statements, and no wrong variant of them | `tests.test_receipts_variants` |
| It checks all values on one record, and names what it does not understand | `tests.test_receipts_records` |
| A judge that fails, lies or obeys the message proves nothing by it | `tests.test_receipts_judge` |

```sh
.venv/bin/python -m unittest discover -s tests -p "test_receipts*"
.venv/bin/python -m tests.measure_receipts tuning     # prints the rates and every miss
```

The first command ends with `OK`. If a rate got worse, the test names it: change the rule, never the label. A wrong label is corrected in a commit of its own that says why. Before the next round of tuning, move the held-out part into the tuning part and write a new one, preferably by somebody else. When the way a message is read changes, raise `READER` in `rules.py`.

Owner: the Receipts lane.
