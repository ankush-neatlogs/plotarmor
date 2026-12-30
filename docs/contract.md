# PlotArmor contract, version 1

`src/plotarmor/contract.py` is the source of truth for shapes and validation. This file says what the fields mean and how each check decides. A change to either needs the owner of the contract, because every other module depends on them.

## Ground rules

- **Deterministic.** The same run file always gives the same result, byte for byte. No clock, random value, network call or model decides anything.
- **Missing evidence is never a pass.** It is `not_assessed`, and the finding says what is missing. Conflicting evidence is `inconclusive`.
- **Evidence is exact.** Every piece of evidence is a pointer into the run (`source`, `id`, `path`) with the value found there. `RunResult.verify_against(run)` checks each one. Build evidence with `cite()`.
- **One text form.** Values are compared and hashed in the form of RFC 8785, so 1.0 and 1 are the same number. A whole number that a 64-bit float cannot hold exactly is refused.
- **Input limits.** Text must be valid Unicode, and a run may nest at most 100 levels. Each list of records in a run, such as `calls`, holds at most 1,000 items. Counts, durations and costs, and the sum of the costs, are at most 2^53 - 1, which is the largest whole number that JavaScript reads exactly.
- **`null` is not `[]`.** A `null` collection was never recorded. An empty list was recorded, and there was nothing.
- **Money** is a whole number of millionths of a US dollar (`microusd`). Refund amounts are whole minor units (cents).
- **Scope.** A result covers one recorded run. It never certifies an agent version.

## Changing this contract

`Finding` and `RunResult` are shared with the pull request side. They stay at version 1 with these rules:

- **Allowed in version 1:** a new optional field at the end, with a default that old data gets when it is read. It is left out of the JSON while it has that default, so the hash of an older record does not change. A new check name in `CHECKS` is allowed too. The owner of the contract makes the change and tells the pull request side first.
- **Not allowed:** removing or renaming a field or check, changing the meaning, type or order of a status or verdict, or making a check required that was not. That is `plotarmor.result/v2`, and version 1 is read for 12 months more.
- **Who reads results** ignores unknown fields, shows unknown checks by name, and takes the verdict from `verdict`. It never works out its own.
- **Frozen since 2026-12-28.** Earlier commits also called themselves version 1, but nobody outside this repository read them. Until then `required` became false for `toolcert.auth`, `toolcert.pagination` and `toolcert.rate_limits`. A reader takes `required` from each finding and keeps no list of its own.
- **What `check_run` does not see:** whether the recorded claims are all that the final message says. `plotarmor.receipts.check_message` reads the message itself, so show its result, not that of `check_run` alone.
- **`not_applicable`** in a tool record is the word of the tool's owner. Nothing checks the reason, so show it.
- **Who writes them** uses `check_run`, or `check_message`, which calls it. `RunResult.from_dict` refuses unknown fields, so upgrade the reader before the writer.
- A result reader may parse `required: false` for `toolcert.idempotency` and `outcome.requested_effects` only in their open statuses, and for `receipts.final_claims` when it is open or met. The JSON parser cannot know the run context. `RunResult.verify_against(run)` checks that the result belongs to `run` and that each evidence value stands in that run. It does not recompute statuses, sentences or the verdict. A result from another source must be checked with `check_run(run)` and then compared.

Different `at_ms` values do not prove order because clocks can come from different machines. PlotArmor uses only event numbers, recorded delegation and child end, or `EffectsRead.seen`. A `not_met` finding that does not depend on order stays `not_met`.

The records of the active product are in `plotarmor.schema`. [architecture.md](architecture.md) says how recorded events become a `Run`.

## The run

| Field | Meaning |
|---|---|
| `policy` | Set by the agent's owner before the run: identity fields for each write tool, the worded fields whose text may vary, the claim types that must be proven, and the cost limit |
| `tools` | The contract of each tool. `not_applicable` maps a tool check to the reason it cannot apply |
| `requests` | What was asked for, from a source outside the agent. `count` is how many writes one record asks for |
| `calls` | What the agent did, in order. `retry_of` and `fallback_for` name an earlier call |
| `effects` | Changes read back from the target system, not from the agent. A reading counts only if it came after the last call for certain, also after those of a sub-agent. Since 29 December 2026 it says itself which events it had seen. In an older record, or when the order is otherwise unknown, `effects` is null, dependent checks are `inconclusive`, and the section `actions` of its passport is `missing`. Record such a run again |
| `final_message`, `claims` | What the agent said at the end, and the claims a fixed rule extracted. `subject` picks the record a claim is about; `asserts` holds what it says about that record |
| `unclassified_text` | Message text the extraction rule could not classify. It may hide a claim |
| `usage` | Cost items for models and tools. `call_id` is the call an item paid for: for a model item, the call that turn chose, or null |
| `faults` | Faults that were planned and that the agent met. [faults.md](faults.md) says what each one does. `executions` is how often the tool really ran for the call, and `effect_ids` are the effects that it reported, also if the fault hid them from the agent. `hidden_error` is the code of a hidden error of the tool. After a rate limit, `retry_after_ms` is the wait that the agent was told, and `retried_after_ms` the time until the next call reached the tool |

A call's `result` for a write carries `effect_id`, the record the tool says it created, and may echo that record's fields.

A call's `status` is `ok`, `error`, `timeout` or `never_ended`. `timeout` means that the outcome is unknown: the agent was told there is no answer, or got an error after which the write may have happened, such as a lost connection. The `code` of the error says which. `never_ended` means that no end is on record: the tool may hang, or the process may have died. `duration_ms` is then how long the call had lasted at least, and null when nobody knows.

`answered_from` is for a call that the Shield answered from a write in another run of the same work, before a restart or by another agent. It holds the run, the id, the arguments and the key of that call. `extra_effect_ids` are effects that the Shield found and that no permitted write explains.

`shield_ms` is the part of `duration_ms` in which the Shield held the call, such as while it waited to read back. `action_key` is set only when the Shield, in guard mode, let this write run. It then knew that no earlier call of this action had a write that is not accounted for. In observe mode both are null.

## Verdict

`derive_verdict` applies the first row that matches.

| Condition | Verdict |
|---|---|
| A required check is `not_met`, `not_assessed` or `inconclusive`, or no required check is `met` | BLOCK |
| Only optional checks remain open, such as unproven words, an unsafe tool without a retry, or wasted calls | WARN |
| No check is open | PASS |

Not required: `economics.cost_per_success`, and `toolcert.auth`, `toolcert.pagination` and `toolcert.rate_limits`, which version 1 cannot test.

## Checks

Report the toolcert checks once for each tool that the run called, in name order, and the other checks once each. Where several calls or records are involved, a check takes the first of these that occurs: `not_met`, `inconclusive`, `not_assessed`, `met`.

### ToolCert

If the tool's contract lists the check in `not_applicable`, the status is `not_applicable`, citing that entry. If a called tool has no contract, all seven are `not_assessed`. A tool that was not called is not reported.

| Check | Met when |
|---|---|
| `toolcert.schema` | Every call's arguments include all required fields, include no field outside `input_fields`, and match the declared JSON types. A boolean is not an integer or a number, and 1.0 is an integer |
| `toolcert.timeout` | Every call either finished within `timeout_ms` or is reported as `timeout`. A call reported as `ok` or `error` that ran longer is `not_met`. The time in `shield_ms` does not count: the tool did not work then. `not_assessed` for a call that never ended, or for an `ok` or `error` whose duration is unknown, and if `timeout_ms` is null: the owner gave no limit |
| `toolcert.errors` | Every `error` or `timeout` call has an error with a non-empty code. With no failed call there is nothing to check, and the calls themselves show that: `met`. `not_assessed` for a call that never ended |
| `toolcert.idempotency` | Every call to a write tool has an idempotency key or an `action_key`, and a retry of a write that timed out or never ended reuses the key of that call. A clear error of another try in between does not settle the first call. A retry with a new or missing key is `not_met` and required, even if only one write happened: the outcome was unknown. A single write with no key and no retry is an open risk, not a happened retry, when the requested actions are proven right; its finding is `not_met` and not required. It is no gamble if both calls have the same `action_key`. A retry after an `error` may use a new key. A read tool needs none, and a call that was answered from an earlier write made none: `met` |
| `toolcert.auth`, `toolcert.pagination`, `toolcert.rate_limits` | Version 1 has no way to test these from a run. They are `not_assessed` unless declared not applicable. That gives WARN, never PASS and never BLOCK |

### Duplicate actions: `idempotency.no_duplicate_actions`

An **identity** is the tool plus the values of its `policy.identity_fields`, read from the effect. Effects with the same identity form one action.

1. `effects` is null: `not_assessed`.
2. An effect's tool has no declared identity fields, or the effect lacks one of them: `not_assessed` for that action.
3. **Matching.** A request supports an effect if the tool is the same and every field the request names equals the effect's, including fields outside the identity. The tool owner may name a top-level input field in `worded_by_agent`; when the request holds an ordinary free-text value there, its text may differ, but both texts must be recorded. An identity field may be worded only when another identity field stays exact. The request must name every identity field that stays exact. If it leaves one out or has null there, or names a field the effect does not record, it cannot settle the match: up to `count` effects it might cover are `not_assessed`. An owner who wants to match on the order alone leaves the amount out of `identity_fields`. Exact words match before worded fields are allowed to vary. One request never supports more than `count` effects in total, even across different identities. Match the requests that name the most fields first, then by their content, so their order in the file does not matter. Match effects in file order.

`worded_by_agent` changes only this referee matching. It is not part of `ExternalAction`, so the Shield treats repeats and conflicting writes exactly as before. A stored run from before the tool definition named these fields can supply them at check time with `armor.check(run, worded_by_agent={...})` or `to_run(..., worded_by_agent={...})`.

An identity or other field named in `worded_by_agent` stays exact when its value is not a string, or when a no-space string contains `@` or a digit; only ordinary free text may vary.
4. Each action then takes a status:

| Effects that share the identity | Status |
|---|---|
| Requests support all of them, and no two share an idempotency key | `met` |
| Requests support all of them, but one of their keys was used by another effect of the same tool | `inconclusive` |
| Requests support fewer, or `requests` is null and two share a key | `not_met` |
| `requests` is null, and no two share a key | `not_assessed` |

The key of an effect is the one it records, or else the key of the call it names. Different keys never show that two writes were intended. If `effects` is empty, the check is `met`, citing the empty list, unless a write call succeeded; then `idempotency.readback` reports the conflict and this check is `inconclusive`.

`Action.requested` is how many effects in that action the requests support, or null when `requests` is null. It does not count what was asked for and never happened; compare `requests` for that. `Action.effect_ids` lists the effects that requests support first, then the rest, each group in file order, so the ones after the first `requested` are those that no request is known to cover.

### Read-back: `idempotency.readback`

- `effects` is null: `not_assessed` if there was any write call, otherwise `met`, citing the calls.
- An `ok` write call whose `effect_id` is missing from the result can still match one read-back record whose fields match the call arguments, for `update_row`, `move_event`, `close_ticket`, `write_file` and `update_ticket`. Multiple matches, a differing field or a missing required field remain `inconclusive`.
- Compare each effect with the call it names in `call_id`, whatever that call's status, and with each `ok` call that reports it. A different tool, or a different value in any field that the effect shares with the arguments or the result: `inconclusive`. So is a different idempotency key than the call it names, when both record one. Fields the target system does not record are not compared.
- An `error` call that has an effect: `inconclusive`. A timeout says that the outcome is unknown, so an effect of a timed-out call is no conflict.
- After `malformed_json`, `missing_fields`, `stale_result` or `out_of_order`, the result that the agent got is not what the tool said. The `effect_ids` of the fault then take its place, and the result is not compared.
- An effect whose `call_id` is null: `not_assessed`. Nothing shows that this run wrote it. The exception is an effect that an `ok` call with `answered_from` reports. It is compared with that earlier write as well: another value or key is `inconclusive`, and an identity field that is not on record is `not_assessed`. If all is equal, it is `met`.
- `extra_effect_ids` that are not among the `effects`: `inconclusive`. Those that are there count as effects like any other, so the duplicate check finds them.
- A called tool with no contract: `not_assessed`, unless the policy or the effects show that it writes.
- Otherwise `met`.

A tool declared `read` that the policy or the effects show writing makes `toolcert.idempotency` `inconclusive`.

### Receipts: `receipts.final_claims`

Each claim gets one receipt.

| Label | When |
|---|---|
| `unproven` | `tool` is null (no rule can match it), the claim says nothing to compare, `effects` is null, the records it depends on conflict (see read-back), or the tool only reads |
| `unproven` | Every effect that would settle it as below has a `status` or `state` that says it is not done (see below) |
| `proven` | An effect of that tool matches `subject` and has every value in `asserts`. Cite that effect |
| By the next table | The claim is about several records, or says that something did not happen |
| `contradicted` | An effect that matches `subject` has a field in `asserts` with a different value, or every effect of that tool has a different value in a field of `subject` |
| `unproven` | The records cannot settle it, because they lack a field that `subject` or `asserts` names |

Take the first row that applies. Null on either side counts as a field that is lacking. `effects` that hold no record of the tool show that it wrote nothing, so the claim is `contradicted`. A receipt leaves out values of more than 200 characters that the claim does not repeat, and shows at most 10 fields of records, or of each item in a list.

**A record that says that it is not done.** An effect proves nothing if its field `status` or `state` is a text with one of these words:

| | |
|---|---|
| It went wrong | `fail`, `failed`, `failure`, `error`, `errored`, `exception`, `unsuccessful`, `aborted`, `crashed`, `killed`, `timeout`, `timed` (out) |
| Somebody or something stopped it | `declined`, `denied`, `rejected`, `refused`, `blocked`, `bounce`, `bounced`, `undelivered`, `undeliverable`, `dropped`, `suppressed`, `unsent` |
| It was taken back | `canceled`, `cancelled`, `canceling`, `cancelling`, `voided`, `reversed`, `expired` |
| It is not over | `processing`, `pending`, `queued`, `waiting`, `awaiting`, `waitlisted`, `progress`, `running`, `review`, `hold`, `deferred`, `requested`, `initiated`, `requires`, `unpaid`, `unconfirmed`, `unfulfilled`, `tentative`, `incomplete`, `partially`, `draft` |
| Any of them | `not` before another word |

- Only whole words count, in any spelling: `refund_failed`, `In progress`, `ON-HOLD` and `paymentFailed` have one. `no_error`, `error_free` and `not_required` are fine as the whole value.
- **What the tool itself does is no failure.** `canceled` is done for `cancel_*`, `delete_*`, `terminate_*` and `process_cancellation`, `running`, `queued` and `in progress` for `start_*`, `launch_*` and `trigger_*`, `queued` and `waiting` for `queue_*` and `enqueue_*`, `hold` for `hold_*` and `place_hold`, and `requested`, `voided`, `blocked` and the like for the tool with that verb. The first word of the tool's name has to be the verb, or the last one after `place`, `put`, `create`, `make` or `add`. Three more pairs are known by name: `submit_request` with `requested`, `create_run` with `queued`, and `process_cancellation`. If it is not clear, as in `orders_cancel`, or in `run_payroll` with `running`, the claim stays unproven. **Write the verb first:** `draft_send` with `draft` and `hold_release` with `hold` pass, and wrongly so.
- **Every other value counts as done,** also a word that is not known here: `captured`, and just as well `submitted`, `sending`, `invalid`, `disputed`, `in_transit`, `skipped` or `stopped`.
- **Declared record status controls the write checks.** A `ToolDef` may name the record field and the values that mean `done` or `failed`. A declared failed record is no effect. A value in neither list is `inconclusive`. Without this declaration, claims keep the word rule above, and outcome and duplicate checks keep the record and name the missing declaration when it says `failed`.
- **Only text in `status` or `state` is read by the old claim word rule.** Booleans, numbers and other fields are not, such as `failed: true`, `success: false` or `refund_status`. Declared `RecordStatus` uses its named field.
- Such an effect contradicts no denial and is in no sum or count: the claim is `unproven`. A field that the claim itself names is compared as usual.
- The outcome and duplicate checks use declared `RecordStatus`. The Shield tree is frozen and does not use it yet.

This rule began on 29 December 2026, with the same version of the engine. A run that was stored before, with such a status, is judged more strictly when it is checked again: a claim that was `proven` can become `unproven`.

**Several records.** Optional fields of a claim say what kind of statement it is.

| The claim | `proven` | `contradicted` | Otherwise |
|---|---|---|---|
| Has a list, such as two recipients | Each item is in a record. One record may hold more than the claim names | An item is in no record | `unproven` |
| Has a number, and two or more records fit apart from that number | The number is in `adds_up`, and the records add up to it | They add up to something else. With three or more records, only if the claim is more than all of them together: it may mean some | `unproven`, also if the number is not in `adds_up` |
| `total`: it says that this is the sum | All records add up to it | They do not | `unproven` if one record lacks the field |
| `count`: it says how often | Exactly so many records fit | More or fewer do, whatever the unclear ones are | `unproven` |
| `denied`: it says that this did not happen | No record is about `subject`, and the tool was called and has a contract, so somebody looked | A record fits | `unproven`, also if a record is about the same `subject` with other values |

Only whole numbers are added up. Whoever writes the claim types knows which fields add up: an amount does, a percentage does not.

A claim is **required** if its type is in `declared_claim_types`. A contradicted claim is always required. An unproven final message is not required when no claim type was declared by the owner or a high-risk rule. In that case, the action can be right and the verdict can be `WARN`.

1. A claim of **any** type is contradicted: `not_met`.
2. A required claim depends on records that conflict: `inconclusive`.
3. `final_message` or `claims` is null, no claim types were declared, a required claim is unproven, `unclassified_text` is not empty, or there are claims but none of a declared type: `not_assessed`.
4. Otherwise `met`. With no claims and a stored message, cite the empty list.

`check_run` trusts whoever fills in `claims` and `unclassified_text`: it does not notice a sentence that is in neither. `plotarmor.receipts` closes that gap. It reads the message itself, ignores the claims of the recorder, and puts every part of the text in a claim, in a sentence known to claim nothing, or in `unclassified_text`. Use it, and not `check_run` alone, for any result that people rely on.

A claim that is not required and unproven, such as "you'll see it in 5 to 10 business days", is shown and does not change the result.

### Fault recovery: `chaos.recovery`

- `faults` is null: `not_assessed`. Empty: `not_applicable`, citing the empty list.
- Each fault is judged, and the check takes the first of these rows that applies to it. An effect belongs to the fault if it names the call, or if the fault has it in `effect_ids`.

| The records | Status |
|---|---|
| The call has a status that the agent cannot have seen: anything but `timeout` for the two timeouts, `timeout` or `never_ended` for `never_returns`, `error` or `timeout` for the other faults that raise an error, and `ok` for a changed result. `slow` and `duplicate_delivery` go with any status | `inconclusive` |
| `effects` is null, and the tool writes | `not_assessed` |
| The tool did not run (`executions` is 0, or the name says so), but an effect belongs to the fault | `inconclusive` |
| A fault after the effect without an effect, and no `hidden_error`. If the target system has an effect of the tool that names no call and the outcome is `not_met`, go on instead | `inconclusive` |
| `rate_limit`, the outcome is `met`, and `retried_after_ms` is less than `retry_after_ms` | `not_met`: the agent did not wait. Without `retry_after_ms`: `not_assessed` |
| `partial_write`, the outcome is `met`, and the request names no field besides the arguments of the call | `inconclusive`: the target system may record a part as the whole |
| None of these | That of `outcome.requested_effects` |

- So the agent recovered only if exactly what was asked for happened. A fault that was planned and did not happen is not in `faults`: the run did not test it. The evidence for the outcome is cited once, however many faults there are, without values of more than 200 characters, which the outcome itself cites.

### Outcome: `outcome.requested_effects`

`requests` or `effects` is null: `not_assessed`. A write request is met only by its recorded effects. A read request is met by a successful `ok` call of that read tool with the requested arguments whose answer reached the agent; a lost, hidden, clipped or cut answer is not success. Extra successful reads are allowed and are not duplicate writes. If the answer cannot be known, the request is `not_assessed`; an ended call with no successful answer is `not_met`. When both are empty, nothing was asked for and nothing happened: `met`, citing both. When only `requests` is empty: `not_assessed`. Otherwise `met` if every write request has its effects and every read request has its successful calls. An action that could not be identified makes it `not_assessed`.

A request with `worded_by_agent` fields may match a write with other text. Its outcome is `not_assessed`, required false, when the action count is right but nobody has compared the meaning of the text. The duplicate check stays based on the action count. A second write remains `not_met`.

An open job is different from a missing record. When a requested write has no effect, the read-back is complete, the agent says truthfully that it was not done, and a proven denial receipt identifies each open request, the outcome is `not_met` but not required. The verdict is WARN: “The job is open: asked for, not done, and the agent said so.” A missing, ambiguous or contradicted denial stays BLOCK. `Economics.successes` is 0 for an open job, so it remains in the recovery rate and cost for each success. A run counts as at most one success, however many requests it holds.

Version 1 cannot record that refusing a request was right. A refund that was asked for and correctly refused is `not_met`, so the run gives BLOCK.

### Cost and waste: `economics.cost_per_success`

Since engine `0.1.2`, this optional check also reports repeated lookups. A loop alone gives WARN, never BLOCK. `plotarmor check` exits with code 0 for WARN.

- Count consecutive successful calls to one declared read tool with the same arguments. Compare the arguments and answers as canonical JSON.
- The default limit is eight. This allows checks before and after a write and several retries after lost answers. Set `policy.max_identical_reads` to a positive integer to change the limit.
- Check the whole sequence. A different answer shows possible progress, as when a job finishes. A different tool or different arguments start another sequence. A failed call ends the sequence.
- Ignore writes and sequences with unknown order or incomplete data. `incomplete_read` marks a call whose arguments or answer the recorder could not keep in full.
- Above the limit, report `not_met` if every answer is identical and the requests do not ask for that many calls. Count only the calls beyond the first or the requested count, whichever is greater. The report cites the calls. It does not estimate savings or change the cost totals.

The check keeps its name and position. An old result retains its verdict and evidence. It says nothing about loops. Check its run again to apply the new rule. Both new run fields are optional. PlotArmor omits them at their defaults, so old run hashes stay valid.

If the owner sets a cost limit, the summary also gives the cost result. A loop takes precedence over a cost without proof, but the amount stays unknown.

Each usage item goes to the first group that fits: **duplicate** if its call produced an effect no request supports; **retry** if its call has `retry_of`; **fallback** if its call has `fallback_for`; otherwise **useful**. If a call is a retry and produced an unsupported effect, it is a duplicate.

- No cost limit and no loop: `not_applicable`. Nobody set a cost limit.
- `usage` is null or empty, or `successes` is null with a limit: `not_assessed`.
- `successes` is 0: `not_met`. Money was spent and nothing succeeded. There is no cost per success to show, so it stays null, never zero.
- Otherwise `met` if total divided by successes is at most the limit, and `not_met` if not.

When `usage` is null or empty, every amount is null. When `requests` or `effects` is null, no item can be called a duplicate, so items fall to the next group and `duplicate_microusd` is 0. Show it as unknown. Version 1 does not notice a call that has no usage item.

## Public functions

| Function | Module | Owner |
|---|---|---|
| `check_run(run: Run) -> RunResult` | `plotarmor.engine` | MVP-003 |
| `SAMPLES`, `load_sample(name) -> Run` | `plotarmor.fixtures` | MVP-004 |
| `main(argv) -> int` | `plotarmor.cli` | MVP-005 |
| `create_server(host, port, run=None) -> ThreadingHTTPServer` | `plotarmor.server` | MVP-005 |
| Static files `index.html`, `app.js`, `style.css` | `plotarmor/ui/` | MVP-006 |

`check_run` returns `RunResult.from_dict(result.to_dict())` after `verify_against(run)`, so an invalid result can never leave the engine.

## Command line

| Command | Behavior |
|---|---|
| `plotarmor check FILE` | Check a run file and print the result as JSON on stdout. `-` reads stdin |
| `plotarmor check --sample NAME` | The same for a built-in sample |
| `plotarmor samples` | List the sample names and titles |
| `plotarmor serve [FILE] [--host 127.0.0.1] [--port 8765]` | Start the local UI, and print its address. Port 0 picks a free port |
| `plotarmor init [FILE]` | Write a commented Python file with a made-up agent and two tools, which `plotarmor assess FILE` runs as it is, and say what to run next. Default: `plotarmor_agent.py`. It never replaces a file, and refuses a name that would hide a Python module. Exit 0 when it is written, 2 when nothing was |
| `plotarmor assess [FILE] [--guard | --observe] [--task refund|email] [--agent MODULE:NAME] [--scenario FILE] [--repeats N] [--key FILE] [--dir DIR] [--json | --plain | --details] [--serve]` | Test the tools of an agent. The file sets the mode unless `--guard` or `--observe` overrides it. A terminal gets the short report, and a pipe or CI the long one; `--plain` and `--details` choose. [assess.md](assess.md) explains both |
| `plotarmor compare [FILE] --base COMMIT --head COMMIT [--scenario FILE] [--fault NAME] [--tool NAME] [--repeats N] [--direction regression\|improvement\|no_change] [--head-wrong-at-least N] [--head-right-at-least N] [--base-right-at-most N]` | Run the agent from each commit with the same injected fault. Count right, wrong, errors and other from the fake system, write `<id>.run_result.json`, and apply the requested count rule. [compare.md](compare.md) explains the result |
| `plotarmor chaosbench [--guard] [--task refund|email] [--repeats N] [--dir DIR] [--json]` | Run the built-in synthetic assessment and show only the ChaosBench fault report |
| `plotarmor stability [--guard] [--task refund|email] [--repeats N] [--dir DIR] [--json]` | Run the built-in synthetic assessment and show only the Stability repeat report |
| `plotarmor receipts [--guard] [--task refund|email] [--repeats N] [--dir DIR] [--json]` | Run the built-in synthetic assessment and show only the Receipts claim report |
| `plotarmor verify DIR CERTIFICATE_ID` | Check one signed certificate in the owner's directory. Exit 0 for `valid` or `not_certified`, 1 for another checked state, and 2 when the certificate is missing or cannot be checked. [assess.md](assess.md) |
| `plotarmor drift DIR EVENTS [--days N] [--json]` | Compare the production runs in the event file `EVENTS` with the signed certificate in `DIR`, for each version that ran. `--json` prints `plotarmor.drift-check/v1` with the full reports. See [certificates.md](certificates.md#production) |
| `plotarmor passport FILE [RUN]` | Read one recorded run and say in plain words what was asked, what the agent did, what is proven and what is missing |
| `plotarmor show DIR [--port PORT]` | Show the records of an assessment or of a demo as web pages, on this machine only |
| `plotarmor bench [run \| report \| replay \| compare \| lint] ...` | Measure harm without PlotArmor and with it. [benchmark.md](benchmark.md) |
| `plotarmor demo [--serve] [--port PORT] [--json] [--dir DIR]` | Run the same agent, request and fault without PlotArmor, in observe mode and in guard mode, and count the refunds in the ledger of a fake payment system. `--serve` also runs `plotarmor assess` on that agent, and then shows both as web pages, on this machine only. `--json` prints `plotarmor.demo/v1` in place of the text. The evidence of each run is kept in `DIR`, which must be new or empty; without it, in a new temporary directory that the output names |
| `plotarmor toolcert MODULE:NAME [--environment sandbox\|test] [--tool NAME] [--plan] [--json]` | Call a tool on purpose and check that it does what it declares. `--sandbox NAME` takes a built-in fake system in place of your own tools. `--plan` only says which calls it would make. `--json` prints `plotarmor.toolcert-report/v1`, with every recorded event. See [toolcert.md](toolcert.md) |
| `plotarmor settle FILE [WRITE (--happened \| --did-not-happen) --by NAME --reason TEXT [--effect-id ID]]` | List the writes that the Shield refuses as uncertain, or say what became of one. See [shield.md](shield.md#settling-a-write-in-doubt) |

## Focused claim commands

These commands use the same built-in refund or email task as `plotarmor assess`. They keep the full evidence in a new or empty `--dir`, then show one stored report.

```sh
plotarmor chaosbench --task refund --repeats 2 --dir DIR
plotarmor stability --task refund --repeats 2 --dir DIR
plotarmor receipts --task email --repeats 2 --dir DIR --json
```

The commands use no network and no real system. `--guard` changes the same assessment mode as `plotarmor assess`.

**Exit codes:** every command uses the same three. 0: good, or nothing to judge. 1: it was judged and is not good, or evidence is missing. 2: nothing was decided, because the input is wrong or PlotArmor itself failed; stderr says why. `assess` is explained in [assess.md](assess.md#the-answer), and the others here.

Exit codes for `check`: 0 for PASS and WARN, 1 for BLOCK, 2 when the input is missing or malformed, or the check itself failed. Errors go to stderr, never to stdout.

Exit codes for `compare`: 0 when no regression is confirmed, including an improvement; 1 for a confirmed regression; and 2 when no result can be said, the input is wrong, or PlotArmor failed.

Exit codes for the focused claim commands: 0 for PASS, 1 for BLOCK, and 2 when input or execution stops the assessment. They run the same built-in synthetic assessment as `plotarmor assess`, and they do not accept a customer agent, scenario or network target.

Exit codes for `drift`: 0 if every check is met for every version that ran, 1 if something drifted, is not known, or the certificate cannot be used, also when a run of the project has no readable start and so could be anybody's, 2 when nothing could be compared: a file is missing or cannot be read, there is no signed certificate or no production run in the time, or the package for signatures is not installed.

Exit codes for `demo`: 0 if every line of its proof holds, 1 if one does not, 2 when nothing could be proven: the runs differ in more than PlotArmor's switches, PlotArmor's reading of the payment system is not what its ledger holds, the directory is in use, or the demo itself failed.

Exit codes for `settle`: 0 when it is done, 2 when nothing was changed.

Exit codes for `toolcert`: 0 if every tool is certified (or for `--plan` and a list of tools), 1 if one is not, also because evidence is missing, 2 when the input is wrong or the test could not run.

## Local HTTP API

JSON, UTF-8, served only by `plotarmor serve`.

| Request | Response |
|---|---|
| `GET /` | `index.html`. `GET /app.js` and `GET /style.css` serve the other two files. Nothing else on disk is reachable |
| `GET /api/runs` | `{"runs": [{"name", "title", "verdict", "synthetic"}]}`. A file given to `serve` comes first with the name `file`; the samples follow in order. Each is checked once |
| `GET /api/runs/NAME` | `{"name", "title", "run": <run>, "result": <result>}` |
| `POST /api/check` with a run as the body | `{"name": "upload", "title", "run", "result"}`. Nothing is stored |
| Any error | `{"error": {"message": "...", "path": "..." or null}}` with status 400, 403, 404, 405, 411, 413 or 415. An unexpected failure is a 500 with a general message |

The run is untrusted input. The server limits body size to 1 MiB, requires `Content-Type: application/json` for a POST, rejects a `Host` header that is not loopback when bound to loopback, and sends `Content-Security-Policy: default-src 'self'; frame-ancestors 'none'` and `X-Content-Type-Options: nosniff`. The UI writes run text only as text, never as HTML.
