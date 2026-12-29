# Offline usage reconciliation

`measurements/reconcile_usage.py` compares provider usage evidence with a persisted reserve and settle ledger.
The tool reads two local files only. It does not contact a provider, change a ledger, or start a model call.
The comparison uses list prices from the ledger budget. It does not prove a provider invoice.
The result does not permit spending and does not release a hold.

Run the tool from the repository root:

```sh
python3 -m measurements.reconcile_usage --ledger spent.jsonl --usage provider-usage.jsonl
```

The tool prints one JSON report to standard output. It exits with code 0 only when every record matches and no finding exists.
It exits with code 1 for an invalid file, an unknown record, a duplicate record, an unmatched record, or a mismatch.
The report has these fields:

- `scope` states the list-price limit and the absence of invoice or spending authority.
- `ok` is `true` only when `findings` is empty.
- `counts` gives accepted record and match totals. It also gives legacy, open reservation, and unknown settlement counts.
- `findings` lists each failure with `code`, `message`, `source`, and the source `line` and `reservation` when available.
- `unknowns` lists each unknown record with its amount or field.

The tool never shows a nonzero amount as zero. It keeps sufficient decimal digits for small amounts.

Findings and unknowns have a stable order. The same input files always give the same output.
An empty ledger and an empty provider file give the `empty_evidence` unknown and code 1. Missing evidence is not a pass.

## Input files

Both files use UTF-8 JSON Lines. Each line is one JSON object and ends with a newline.
Blank lines, duplicate JSON keys, and non-finite numbers such as `NaN` or `Infinity` are invalid.
A line break is a newline character only. Other control characters do not divide records.
A string with an invalid Unicode surrogate is invalid.
All numeric fields must have the stated unit and type. A boolean is not a number.
The tool reads every JSON number from the raw JSON text as an exact decimal value.
It does not convert monetary amounts through a binary float.
A number with more than 1000 digits or an exponent magnitude above 1000 is invalid.
A monetary amount above the finite float range is invalid.

### Ledger file

The ledger uses the current reserve and settle format.

A `reserve` record has these fields:

- `kind`: the string `reserve`.
- `reservation`: a non-empty reservation ID without surrounding spaces.
- `usd`: the reserved amount in US dollars, a finite non-negative number.
- `request_bytes`: the request size in bytes, a non-negative integer.
- `budget`: an object with `model`, `cap`, `in`, `out`, and `max`.
- `at`: an optional finite non-negative timestamp.

The `budget` object has these fields:

- `model`: the exact model string.
- `cap`: the cap in US dollars, a finite non-negative number.
- `in`: the input price in US dollars per million tokens, a finite non-negative number.
- `out`: the output price in US dollars per million tokens, a finite non-negative number.
- `max`: the maximum output count in tokens, a positive integer.

The `budget` object has these exact fields. It must not have other fields.
The tool recomputes the reserve amount from `request_bytes`, `max`, `in`, and `out`.
It uses the same upward float rounding as `measurements/responses_bridge.py`.
It compares the recomputed cost with the exact decimal amount in the record.
A mismatch gives `reserve_cost_mismatch`.
A cost outside the finite numeric range is an invalid record.

A `settle` record has these fields:

- `kind`: the string `settle`.
- `reservation`: the reservation ID of an earlier `reserve` record.
- `usd`: the settled amount in US dollars, a finite non-negative number.
- `known`: a boolean that states whether usage counts exist.
- `note`: an optional string.
- `input_tokens` and `output_tokens`: non-negative integer token counts when `known` is `true`.

When `known` is `true`, the tool recomputes the cost from the token counts and the reserve budget.
A mismatch gives `settlement_cost_mismatch`.
When `known` is `false`, token fields are invalid. The record is an explicit `unknown_settlement` unknown, and `usd` must equal the reserved amount.

A legacy ledger record has no `kind` field. The tool reports it as an explicit `legacy_ledger_record` unknown with its amount.
All reserve records in one ledger must have the same budget. A different budget gives `budget_mismatch`.
A reserve without a settle record gives an explicit `open_reservation` unknown. The reserved amount is not zero.

### Provider usage file

Each provider usage record has these exact fields:

- `id`: the non-empty provider response or request ID without surrounding spaces.
- `reservation`: the non-empty persisted reservation ID without surrounding spaces.
- `model`: the exact model string.
- `input_tokens`: the input token count, a non-negative integer.
- `output_tokens`: the output token count, a non-negative integer.

The file has no cost field. The tool computes the list-price cost from the provider token counts and the reserve budget prices.
A missing or invalid ID gives an explicit `missing_provider_id` or `missing_reservation_id` unknown.
A missing or unresolved served-model identity gives an explicit `unresolved_provider_identity` unknown.
A missing or invalid ledger reservation ID gives an explicit `missing_ledger_id` unknown.

## Comparison rules

The tool checks these conditions after it validates both files:

- A provider record must reference a reservation with a settled record.
- A settle record must have one provider record with its reservation ID.
- A provider model must equal the budget model of the reservation.
- Provider token counts must equal the settled token counts.
- The provider list-price cost must equal the settled `usd` amount.
- Provider IDs and reservation IDs must not repeat.
- Ledger reserve IDs and settle IDs must not repeat.

Each failed condition gives a finding and code 1. Duplicate or unmatched records fail the run.
An open reservation, an unknown settlement, or a legacy record fails the run too.
Missing evidence is never a pass. Only a provider invoice can establish the final charge.

## Cap checks

The tool replays the ledger records in file order with exact decimal amounts. It reads caps, prices, and amounts from the raw JSON text without a binary float. A reserve record adds its reserved amount to outstanding holds. A settle record removes that hold and adds the full settled amount to spent cost. A legacy record adds its amount to spent cost. An unknown settlement adds its full amount to spent cost.

The tool compares the committed cost, which is spent cost plus outstanding holds, with the authorized cap.
A committed cost above the cap gives `cap_exceeded`.
A settled amount above the reserved maximum of its reservation gives `settlement_above_reserved`.
The tool keeps the full settled amount in later cap checks after an excess debit.
These checks run even when the provider usage record matches the settlement exactly.
They use only the input files and do not prove that no other spend exists.
