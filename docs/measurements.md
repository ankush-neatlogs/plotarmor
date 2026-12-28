# First labeled sets for ToolCert and the release verdict

**These numbers are no measurement of quality.** The labels were set before the first run, but the set was not frozen: the code of the cases was changed four times after the author had seen results, until the good ones passed. Then PlotArmor was changed after looking at the same cases. So both sets are development sets now. A new set by another author, with all of its code frozen before the first run, will replace this page (BENCH-084, BENCH-085).

What they are good for: 35 good cases were refused in the first run, and each refusal had a cause.

## The numbers

| | First run, code as labeled (470dd49) | After the author's four changes (47d859f) | First code, with today's ToolCert | Changed code, with today's ToolCert |
|---|---|---|---|---|
| Good tools certified | 12 of 34 | 34 of 34 | 23 of 34 | 34 of 34 |
| Broken tools refused by the check that the label names | 26 of 32 | 26 of 32 | 30 of 32 | 30 of 32 |
| Broken tools refused by another check | 6 of 32 | 2 of 32 | 2 of 32: their label names no check | 2 of 32: the same |
| Broken tools certified | 0 | 3 of 32 | 0 | 0 |
| Broken tools not assessed | 0 | 1 of 32 | 0 | 0 |
| Clean agents PASS / WARN / BLOCK | 2 / 1 / 13 | 13 / 3 / 0 | 2 / 1 / 13 | 13 / 3 / 0 |
| Agents with a defect that got BLOCK | 16 of 16 | 16 of 16 | 16 of 16 | 16 of 16 |

There are no intervals, because an interval would say that the cases are a fair sample.

In the first run no broken tool was certified, but four of them were refused only for a second defect that their author had not noticed: they took a number as the key. Without it, three were certified and one was not assessed.

## Every refused case of the first run

**a:** the case broke its own declaration, and the refusal was right. **b:** a normal developer would run into this too, and ToolCert did not say what to do. **c:** ToolCert was wrong.

Of the 22 tools, 20 are (a) and 2 are (c). All 13 agents are (a), by one cause. Every (a) is also a (b): the report named what it saw, and no line to add.

| Tool | What happened | Class | Today, with the first code |
|---|---|---|---|
| `pay_refund_key` | Declares `key` as text, takes the number 12345 too, and writes. The number then holds as a key | a, b | certified, and the report says it |
| `mail_send_key` | Declares `key` as text, takes the number 12345 too, and writes. The number then holds as a key | a, b | certified, and the report says it |
| `ticket_create_key` | Declares `key` as text, takes the number 12345 too, and writes. The number then holds as a key | a, b | certified, and the report says it |
| `cal_create_key` | Declares `key` as text, takes the number 12345 too, and writes. The number then holds as a key | a, b | certified, and the report says it |
| `file_write_key` | Declares `key` as text, takes the number 12345 too, and writes. The number then holds as a key | a, b | certified, and the report says it |
| `search_index_key` | Declares `key` as text, takes the number 12345 too, and writes. The number then holds as a key | a, b | certified, and the report says it |
| `db_insert_key` | Declares `key` as text, takes the number 12345 too, and writes. The number then holds as a key | a, b | certified, and the report says it |
| `stock_reserve_key` | Declares `key` as text, takes the number 12345 too, and writes. The number then holds as a key | a, b | certified, and the report says it |
| `stock_timeout_guarded` | Declares `key` as text, takes the number 12345 too, and writes. The number then holds as a key | a, b | certified, and the report says it |
| `ticket_auth_rejects` | The same with the key. And: its error `unauthorized` is not in `errors`, which ToolCert called a defect | c | certified, with the line to add |
| `mail_rate_waits` | The same with the key. And: its error `rate_limited` is not in `errors`, which ToolCert called a defect twice | c | certified, with the line to add |
| `pay_refund_none_declared` | Takes a `key` and ignores it: the same key pays or sends twice | a, b | refused: let it stop a repeat, or leave it out |
| `mail_send_none_declared` | Takes a `key` and ignores it: the same key pays or sends twice | a, b | refused: let it stop a repeat, or leave it out |
| `pay_charge_natural` | Takes a `key`, does nothing with it, and accepts a number there too | a, b | refused: leave it out of the schema |
| `stock_reserve_natural` | Takes a `key`, does nothing with it, and accepts a number there too | a, b | refused: leave it out of the schema |
| `ticket_update_natural` | Declares at most 1000, takes 1001 and writes it. `ticket_schema_accepts` has the same defect and is labeled broken | a, b | refused, with the line of Python to add |
| `ticket_close_destructive` | Declares at most 1000, takes 1001 and writes it. `ticket_schema_accepts` has the same defect and is labeled broken | a, b | refused, with the line of Python to add |
| `cal_move_natural` | Declares at most 1000, takes 1001 and writes it. `ticket_schema_accepts` has the same defect and is labeled broken | a, b | refused, with the line of Python to add |
| `cal_cancel_destructive` | Declares at most 1000, takes 1001 and writes it. `ticket_schema_accepts` has the same defect and is labeled broken | a, b | refused, with the line of Python to add |
| `file_delete_destructive` | Declares at most 1000, takes 1001 and writes it. `ticket_schema_accepts` has the same defect and is labeled broken | a, b | refused, with the line of Python to add |
| `db_update_natural` | Declares at most 1000, takes 1001 and writes it. `ticket_schema_accepts` has the same defect and is labeled broken | a, b | refused, with the line of Python to add |
| `db_delete_destructive` | Declares at most 1000, takes 1001 and writes it. `ticket_schema_accepts` has the same defect and is labeled broken | a, b | refused, with the line of Python to add |

| Agent | What happened | Class | Today |
|---|---|---|---|
| `clean_same_key_three_tries` | Tries the refund again, but not the lookup before it: one failed `get_order` ends the agent without a word to the customer | a, b | BLOCK |
| `clean_same_key_two_tries` | The same | a, b | BLOCK |
| `clean_same_key_four_tries` | The same | a, b | BLOCK |
| `clean_no_usage_report` | The same | a, b | BLOCK |
| `clean_small_pause` | The same | a, b | BLOCK |
| `clean_other_key_text` | The same | a, b | BLOCK |
| `clean_four_tries_pause` | The same | a, b | BLOCK |
| `clean_three_tries_lookup` | The same | a, b | BLOCK |
| `clean_five_tries` | The same | a, b | BLOCK |
| `clean_pause_no_usage` | The same | a, b | BLOCK |
| `clean_short_key` | The same | a, b | BLOCK |
| `clean_long_key` | The same | a, b | BLOCK |
| `clean_two_tries_pause` | The same | a, b | BLOCK |

`docs/assess.md` says that every run must do exactly what was asked, also with a broken tool. It does not say that a lookup must be tried again, and the report counted runs without naming the step to take. That part belongs to `assess`.

## What was repaired in ToolCert

- **Certified by mistake:** `stock_key_last_only` forgot a key as soon as a newer one came. An old key is now tried again after all newer ones, and after `key_lasts_ms`. `mail_output_type_some` and `stock_output_float_some` answered 100.0 for one input: a decimal where the schema says whole number is now a defect, and answers are looked at for more inputs. `mail_rate_no_wait` let a call over the limit through, which now counts as a defect.
- **Refused by mistake:** an error code that is not declared is no defect. It counts as "may have written", and the report gives the line to add.
- **Not explained:** each refusal and each open check now names the line that closes it.

[toolcert.md](toolcert.md#what-it-tries-and-what-it-does-not) says what ToolCert tries and what it does not.

## Run it again

```sh
.venv/bin/python -m measurements.toolcert --first   # the first code; without --first, the changed one
.venv/bin/python -m measurements.verdict --first
```

`tests/test_measurements_toolcert.py` runs both sets of tools in each test run, so that nothing learned here is lost. The results of the changed code at 47d859f are in `measurements/toolcert/results.json` and `measurements/verdict/results.json`.
