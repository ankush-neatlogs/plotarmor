# GOV-001: PlotArmor product promise and non-goals

> Version 3, accepted on 2026-12-28 with all its proposals. Proposal 15 is in force: it replaces the default in Proposal 9 that every final claim is required.

PlotArmor certifies AI agents before release (Build Plane) and proves their behavior after deployment (Production Plane). On 29 December 2026 the Build Plane, the guard and the check of single runs work on synthetic data. The [README](../README.md) shows them. For several machines there is a [service](service.md) that a team starts itself. Nobody hosts it, and staging and production do not exist yet, so nothing about them is proven. This note fixes what the product promises, what it does not, and what counts as proof.

Text marked **Proposal N** goes beyond the input, and the parent can accept or reject it by number. Unmarked text comes from the input, or from the task brief where it says so. Proposals 1 to 14 keep their version 1 numbers; 15 to 19 are new.

## Input

The only source is `g0/board-readme.md`, read 2026-12-28. It supplies the planes, gates G0 to G5, the board rules, the human-only decisions and the seed capabilities.

## Output

### Build promise

> PlotArmor gives an agent version PASS only when every required claim was checked against that exact version, met the limit or pass condition set before the run, and left evidence from which the same result can be recomputed.

- **Shown false by:** one PASS where a required check is missing, was run on another version, was not met, or gives a different result when recomputed.
- **Gates:** G1 (part), G2 (whole).
- **Proposal 1:** this wording and the "Shown false by" line. The input says only that PlotArmor "certifies AI agents before release".

### Production promise

> For every run in the coverage declared before a time window opens, PlotArmor keeps a Trace Passport for any agent version that has a Build baseline. From the stored evidence, anyone with access can recompute what the agent did and whether each sampled final claim was proven, contradicted or unproven. PlotArmor reports any drift from the baseline that is past its limit.

- **Shown false by:** one covered run with no passport, one label that changes when recomputed, or one drift past its limit that was not reported.
- **Gates:** G1 (part), G3 (whole, in staging). G4 proves the guard part of Prod-2, which this promise does not include.
- **Proposal 2:** this wording and the "Shown false by" line. It promises proof, not prevention. Proposal 19 defines "baseline".

### What counts as deterministic

**Proposal 3:** evidence is deterministic when the same stored records and the same rule version always give the same result, and no model decides that result. Agents vary from run to run, so every claim is about recorded runs and never about future ones. A claim backed only by non-deterministic evidence is `not_assessed`. The input requires deterministic evidence for production claims; this proposal applies the rule to Build claims too, because drift is measured against them.

### Claims and evidence

**Proposal 4:** everything in this table except the capability names and what they measure.

| Claim | Evidence required | Deterministic? | Required for PASS | Gates |
|---|---|---|---|---|
| **Build-1 ToolCert:** the tested MCP tool path behaves as its contract says for schema, auth, timeout, pagination, rate limits, errors and idempotency | Recorded request and response for each check, with the contract and tool version | Yes | Yes | G1, G2 |
| **Build-2 ChaosBench:** under the listed tool faults, recovery, retries, task success and duplicate side effects stayed within limits | Fault list, run traces, rule that decides success, Prod-2 evidence for each write | Yes for the faults and counts. The agent's response varies, so the claim covers the recorded runs only | Yes | G1, G2 |
| **Build-3 Stability:** over N repeats of one task, tool, output, side-effect, completion and cost variance stayed within limits | All N traces, variance formula version, rule that decides success | Yes for the calculation. The runs vary, which is what is measured | Yes | G2 |
| **Build-4 Receipts:** every final claim in the test runs is labeled proven, contradicted or unproven, and every required one is proven (Proposal 9) | The full final message, the extracted claims, the exact trace records each was matched to, and both rule versions | Yes, if rules both extract and match the claims. A claim only a model can match is unproven | Yes | G1, G2 |
| **Build-5 Economics:** cost per successful outcome is within its limit, with retries, duplicates and fallbacks counted apart from useful work | Usage records, price table version, rule that decides success | Yes, if a rule decides success | No | G1, G2 |
| **Build-6 Certificate:** the PASS, WARN or BLOCK result follows from Build-1 to Build-5 | Claim statuses, limits, agent version, result rule version | Yes | Not an input. Checked after the result, which is withdrawn if this fails | G2 |
| **Prod-1 Trace Passport:** every covered run has a record for each of accepted, tool, action, claim, outcome, cost and stability evidence | The passports, plus a run count from a source other than PlotArmor | Yes | Yes | G1, G3 |
| **Prod-2 Idempotency Shield:** no external write by a covered run took effect more times than it was asked for | For each write: action identity (Proposal 17), request record, idempotency key if one was sent, action receipt, and a count of all effects with that identity, read from the target system | Yes, on the stored readings | Yes | G1, G3, G4 |
| **Prod-3 Sampled Receipts:** as Build-4, for the sampled runs | As Build-4, plus the sampling rule, minimum and actual sample size, and total runs | As Build-4 | Yes | G1 (unsampled), G3 |
| **Prod-4 Live Economics:** as Build-5, on production runs | As Build-5 | As Build-5 | No | G1 (not live), G3 |
| **Prod-5 Certificate drift:** the running version is the baseline version, and each behavior marked comparable is within its limit. Only Prod-4 judges cost | Baseline, running version, passports for the window, limits, and the version of each rule that measures a comparable behavior | Yes | Yes | G3 |

**Proposal 5:** the agent's owner sets the limits before the run, and every report shows them beside the result.

- A claim whose wording names a limit is `not_assessed` if that limit was not set. Other claims are judged on their own wording.
- The limit for duplicate external writes is always zero.
- The owner also sets the fault list and the number of Stability repeats, N, before the run. N is at least two, every repeat that was started counts, and the report shows both.
- The owner also marks which behaviors can be compared in production, such as completion rate. Variance over repeats of one task usually cannot. If none is marked, Prod-5 is `not_assessed`.

**Proposal 18:** when a check or record does not apply.

- **Not applicable:** only a Build-1 check can be this, such as pagination on a tool with no list operation. The owner records it before the run, with a reason the tool's contract supports. The report lists it. At least one check must apply. An undeclared gap is `not_assessed`.
- **"None":** a run with no action, no external write or no final claim records "none" for it and counts as checked, but only if its full trace and final message are stored. The extraction rule may classify text as making no claim, such as a greeting. Text it cannot classify is an unproven claim, not "none".
- **Stability in one run:** the passport stores the values that Stability compares across runs. One run has no variance.

### When two writes are the same action

**Proposal 17:** the agent's owner sets the identity fields for each write type before the run or window. For a refund: order and amount. Fields come from the request or the target system, never from text or keys the agent creates, because a retry can change those. If a run makes a write whose type has no declared fields, Prod-2 is `not_assessed`. PlotArmor computes the identity without changing the write.

Request records decide how many writes were asked for. They must come from outside the agent. The owner declares, before the run or window, how a record shows the number of writes it asks for. A record that leaves out an identity field, such as the amount, is matched on the fields it has. One record never supports more writes than it asks for, even if those writes have different identities. If the source holds no record for the run, the records are missing. Different keys never show that two writes were intended. Build-2 judges duplicates by the same rule and takes the same status for them.

| For the effects that share an identity, even if there is only one | Prod-2 |
|---|---|
| Request records show each was asked for, and no two writes share a key | Met |
| Request records show each was asked for, but writes share a key | `inconclusive` |
| Request records show fewer were asked for, or they are missing and writes share a key | Not met |
| Request records are missing, and no two writes share a key | `not_assessed` |

If identities get different statuses, Prod-2 takes the first of these that occurs: not met, `inconclusive`, `not_assessed`, met.

### Operating modes

The input names these modes without defining them. **Proposal 6:**

- **Observe:** PlotArmor records and reports. It never changes what the agent does, and BLOCK is only a label.
- **Guard:** the Idempotency Shield may stop an external write that would make Prod-2 "not met". Nothing else is stopped.
- **Blocking:** a Build BLOCK may stop a release, and a Production BLOCK may stop new runs of that version. It never stops a run in progress. The stop lasts until the customer lifts it, and a window with no runs never starts or extends one. The customer opts in, and a human approves it. Stopping single runs would need a separate run-level result with its own required claims, which this note does not define.

### Non-goals

Set by the input:

1. PlotArmor does not check final claims in every production run. Production Receipts are sampled.
2. PlotArmor does not turn on blocking by default. It is opt-in and needs human approval.

**Proposal 7:** the remaining non-goals.

3. It does not guarantee that a certified agent will behave correctly in future.
4. It does not certify a model, a vendor, or any tool path or agent version that was not tested.
5. It does not grade style, helpfulness or other qualities that need a model's judgment.
6. It is not a security, legal or regulatory certification.
7. It does not build, host, repair or deploy agents. The agent's owner decides whether to release, unless the customer has turned on Blocking mode.
8. It is not a general logging or monitoring product. It records what its claims need.

## Owner

| What | Owner |
|---|---|
| Both promises, the non-goals and changes to them | Parent thread, which owns product scope (task brief) |
| Production access, data leaving Neatlogs, public release, licensing, blocking-mode approval | A human. No agent or thread may decide these |
| Limits, fault list, number of Stability repeats, comparable behaviors, identity fields and how request records are counted (Proposals 5, 17) | The agent's owner, before the run or window |
| Coverage, sampling rule and minimum sample size (Proposal 11) | The agent's owner, before the window opens. Changes apply only to later windows |

**Proposal 8:** how the promise changes.

1. The requester writes down the old text, the new text, and the claims and gates affected.
2. The parent accepts or rejects it. If it touches a human-only decision, a human must approve it too.
3. Any gate already passed on a changed claim is open again until that claim is proved under the new text.

## Invalid states

### Missing and conflicting evidence

The meanings come from the input. The last two columns are part of Proposal 9.

| Status | Meaning | Example | What clears it |
|---|---|---|---|
| `not_assessed` | Evidence is missing | The timeout check never ran | Collect the evidence |
| `inconclusive` | Evidence conflicts with other evidence | The receipt says the refund was written, but the read-after-write check finds none | Find out which record is wrong, or rerun. Never choose the favorable one |

**Proposal 9 (default):** every final claim is required. Build-4 and Prod-3 take the first status that applies:

1. **Not met:** a required claim is contradicted.
2. **`inconclusive`:** the records a required claim depends on conflict with each other. That claim is labeled unproven.
3. **`not_assessed`:** a required claim is unproven.
4. **Met:** every required claim is proven.

**Proposal 15 (in force):** to loosen the default, replace "every final claim is required" with: "Only claim types the agent's owner declared before the run are required. Other final claims are labeled and counted in the report without changing the result, except that a contradicted claim of any type is not met. Text the extraction rule cannot classify might be a declared type, so it stays required. If no types were declared, or the checked runs contain final claims but none of a declared type, the status is `not_assessed`."

### Effect on the result

The input does not define this. **Proposal 10:** apply the first row that matches.

| Condition | Result |
|---|---|
| A required claim is not met, `not_assessed` or `inconclusive` | BLOCK |
| An open check is not required, while the actions are proven right | WARN |
| Every claim is met | PASS |

- Neither status can produce PASS, and WARN is not a pass. The report names each affected claim, word or risk and its status, so missing evidence is not mistaken for a proven failure.
- A claim with nothing to check is `not_assessed`. This includes a window with no runs, and a sample below its minimum unless every run in the window was sampled.

**Proposal 19:** what a Build result produces. Together, the first two are the "baseline" that drift is measured against.

- **PASS:** a certificate. Only this makes a version "certified".
- **WARN:** an uncertified baseline, titled "Not certified". It is never called a certificate.
- **BLOCK:** a report only.
- **Withdrawn:** if a Build result is withdrawn, its certificate or baseline is withdrawn too. Production results for that version are BLOCK until a new Build result gives a baseline.

A Production PASS does not certify a version. Every Production report shows the version's Build result beside its own.

**Proposal 11:** each result states its scope.

- A Build result covers one agent version. A Production result covers one agent version over one time window. With no baseline, it is BLOCK.
- The minimum sample is at least one run. If the window has fewer runs than the minimum, all are sampled.
- Runs outside the sample are shown as "not sampled", with their count. They do not change the result, because Prod-3 claims nothing about them. Runs outside coverage are counted in the report too.

### States that must not occur

**Proposal 12:** the handling below.

| Invalid state | Handling |
|---|---|
| PASS while any claim is `not_assessed` or `inconclusive` | Withdraw the result and apply the result rule again |
| `not_assessed` shown as a pass, a zero or a blank | The report is invalid. Reissue it with the status shown |
| Recomputing stored evidence with the same rule version gives a different result | The claim becomes `inconclusive`, not `not_assessed`. Withdraw the result, and record the promise as broken until the cause is fixed |
| Evidence cannot be tied to a run and an agent version | Treat it as missing: `not_assessed` |
| The running version differs from the baseline version | Report drift. The baseline does not cover the running version |
| Sampled Receipts presented as covering all runs | The report is invalid. Reissue it with the sample size and total |
| PlotArmor changes an agent's action in observe mode | Turn PlotArmor off for that agent and reopen G3 |
| Blocking is on with no recorded human approval | Return to observe mode and tell the human approver |
| A claim is made publicly before its gates have passed | Withdraw the claim |

## Dependencies

- **This note needs:** the board readme only. It does not depend on REPO-001 or on any source code.
- **These need this note:** the plane boundaries, component graph and contracts (task brief). **Proposal 16:** the integrated passport report does too, and each of these cites the claim IDs above.
- **Between planes:** Prod-5 needs a baseline from the Build Plane. Build-2 uses Prod-2's identity rule and evidence. Prod-3 and Prod-4 use the same rules as Build-4 and Build-5.

## Verification

### What each gate proves

**Proposal 13:** this reading of the gates, including that G5 adds no new proof.

| Gate | Build promise | Production promise |
|---|---|---|
| G1 refund slice. Reports claim statuses only, with no PASS, WARN or BLOCK | Part: Build-1, 2, 4, 5 on one slice | Part: Prod-1 and Prod-2, plus Receipts and Economics before sampling and live use |
| G2 Build Plane in development, behind a flag | Whole: adds Build-3 and Build-6 | Not tested |
| G3 Production Plane in staging, observe mode | Not tested | Whole, in staging: adds sampling, live Economics and Prod-5 |
| G4 guard mode with a design partner | Not tested | Not the promise itself: Prod-2 when the Shield can stop a write |
| G5 readiness review, rollback drill, blocking approval | No new proof | No new proof. Required before BLOCK can stop anything |

### Gap for the parent to decide

No gate clearly proves the Production promise on live traffic. G3 runs in staging, and G4 names only guard mode. **Proposal 14:** G4 also checks Prod-1 to Prod-5 on the design partner's live runs. If accepted, add G4 to those claims and to the promise. Until then, it may be stated as proven in staging only, once G3 has passed there. Staging does not exist yet, so today the Production promise is not proven anywhere. Live access, and any data leaving Neatlogs, need human approval.

### Checks on this note

- `grep -cE '^## (Input|Output|Owner|Invalid states|Dependencies|Verification)$' GOV-001.md` prints 6.
- `grep -c '^## ' GOV-001.md` prints 6.
- Each promise has a Gates line, and each claim row names at least one of G1 to G5.
