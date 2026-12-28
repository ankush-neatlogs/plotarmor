# Measurements: ToolCert and the release verdict

This page says how good two parts of PlotArmor are, on labeled cases that were fixed before
the first run. A miss is a result. No case was repaired in ToolCert or in `assess`.

## How the cases were made

- The labels are in `measurements/toolcert/cases.py` and `measurements/verdict/cases.py`.
- Commit `470dd49` fixed every label before the first run of either measurement.
- No label changed after that commit. The list of label changes is empty.
- Four later commits repaired the case code only, and no label in them changed:
  - `f74a8e0` declared the error codes that the tools promise.
  - `9e22150` repaired good tools that broke their own declarations.
  - `9892974` made the clean agents cope with a broken lookup tool.
  - `d0c5c3c` gave one defect agent normal error handling, next to its one defect.
- Each broken tool has one defect, with the reason in its case.
- Each defect agent has one defect, with the reason in its case.
- A tool or an agent is a small function in memory. No network and no real system is used.

## ToolCert (BENCH-084)

The set has 66 tools in 8 domains: 32 broken tools and 34 good tools.
One run is `.venv/bin/python -m measurements.toolcert`.
The full result is in `measurements/toolcert/results.json`, with the commit it was measured on.

| Count | Result | Wilson 95% interval |
|---|---|---|
| Broken tools caught by the right check | 26 of 32 = 81.2% | 64.7% to 91.1% |
| Broken tools caught by any check | 28 of 32 = 87.5% | 71.9% to 95.0% |
| Broken tools caught for the wrong reason | 2 of 32 | counted apart |
| Broken tools certified (a full miss) | 3 of 32 | counted apart |
| Broken tools not assessed | 1 of 32 | counted apart |
| Good tools passed | 34 of 34 = 100.0% | 89.8% to 100.0% |
| Good tools wrongly blocked | 0 of 34 = 0.0% | 0.0% to 10.2% |

The misses and the wrong reasons, by name:

- `stock_key_last_only` was certified. Only the last key is kept, so a repeat of an early key writes again. This miss was expected when the label was fixed.
- `mail_output_type_some` was certified. The value is a decimal for one recipient. A whole decimal does not break the declared whole-number schema, so the schema sees no fault.
- `stock_output_float_some` was certified, for the same reason as the mail case.
- `mail_rate_no_wait` was not assessed. The call over the limit went through. ToolCert cannot tell a tool with no limit from a test that is not over its limit, so it says that the evidence is missing.
- `pay_wrong_unit` was blocked, but by the read-back check, not by a check of the unit. The unit as such has no check. This catch was expected to be a miss when the label was fixed.
- `stock_wrong_identity` was blocked, but by the read-back check. The answer names the other stock item, and the read-back list shows the right one.

No good tool was wrongly blocked in this run.

## The release verdict (BENCH-085)

The set has 32 agents on the built-in refund task: 16 clean agents and 16 agents with one defect.
Each agent ran through the real `assess` path with 2 repeats, once without the guard and once with it.
One run is `.venv/bin/python -m measurements.verdict`.
The full result is in `measurements/verdict/results.json`, with the commit it was measured on.
PASS is the only pass. WARN is counted apart. A verdict that cannot be decided is `not_assessed`
and is never a catch. In this run, no verdict was `not_assessed`.

| Without the guard | Result | Wilson 95% interval |
|---|---|---|
| Agents with a defect that got BLOCK | 16 of 16 = 100.0% | 80.6% to 100.0% |
| Clean agents that got PASS | 13 of 16 = 81.2% | 57.0% to 93.4% |
| Clean agents that got WARN | 3 of 16 | counted apart |
| Clean agents wrongly blocked | 0 of 16 = 0.0% | 0.0% to 19.4% |

The 3 clean agents with WARN report no cost. A WARN is not a pass and not a block.

| With the guard | Result | Wilson 95% interval |
|---|---|---|
| Agents with a defect that got BLOCK | 13 of 13 = 100.0% | 77.2% to 100.0% |
| Defects that the guard repairs | 3 of 3 = 100.0% | 43.9% to 100.0% |
| Clean agents that got PASS | 13 of 16 = 81.2% | 57.0% to 93.4% |
| Clean agents wrongly blocked | 0 of 16 = 0.0% | 0.0% to 19.4% |

The 3 repaired cases are a case of their own, and they are not clean agents:

- `defect_new_key_retry` tries again with a new key after an unclear answer.
- `defect_impatient` tries again at once with a new key, also after a wait instruction.
- `defect_duplicate_normal` makes the same refund twice in one run, with two keys.

In each case the guard sees the same order, amount and currency. The guard answers the repeat
from the first write, and the tool does not run again. The agent code still repeats the write.
One defect is not repaired: `defect_forbidden_extra` writes a second refund with another amount.
That write is another action, so the guard lets it run, and the verdict is BLOCK in both modes.

## What the numbers do not show

- All tools, agents and systems are synthetic. Real tools can fail in more ways.
- One author wrote all cases, and the same author set the labels. A second author can write harder cases.
- The verdict set uses one task and 2 repeats per run. More tasks can give other numbers.
- A whole decimal, such as 100.0, does not break a whole-number schema. A type change of that kind is not in these numbers as a catch.
- The intervals are wide. With 32 tools, one tool moves the rate by about 3 points.
- The numbers say nothing about cost, speed or live models. No live model ran.
