# First frozen ToolCert and agent evaluation

[The original result](quality2/result.json) covers all 120 synthetic cases. The harness reports no crash. No case or label changes after the freeze. This is a diagnostic set, not a random sample of production tools.

## ToolCert (BENCH-084)

**Six tools labeled broken receive certificates.** The 34 other tools in that group fail the expected check. The author predicts seven misses before the run. The independent audit confirms the totals and all 11 frozen file hashes.

The 33 cases outside that prediction all fail their expected check (33/33; nominal Wilson 95% interval 89.6% to 100%). Of the seven predicted misses, only `broken_database_retry_keys` fails (1/7; 2.6% to 51.3%). Its concurrent calls have two effects and its lookup returns duplicate IDs. That does not show detection of eviction after 50 keys. These groups explain the total. Neither replaces it.

| Label and outcome | Count | Rate | Wilson 95% interval |
|---|---:|---:|---:|
| Broken, blocked | 34/40 | 85% | 70.9% to 92.9% |
| Broken, certified | 6/40 | 15% | 7.1% to 29.1% |
| Good with a full declaration, certified | 28/28 | 100% | 87.9% to 100% |
| Good with a short declaration, `not_assessed` | 12/12 | 100% | 75.8% to 100% |

The following descriptions come from the frozen labels. They identify what each certificate fails to rule out.

| Case | Expected defect |
|---|---|
| `broken_analytics_pages` | The first page skips an item on the second dashboard. |
| `broken_database_additional_field` | A request for detail adds an unexpected field. |
| `broken_email_missing_field` | A request for detail removes the subject. |
| `broken_inventory_wrong_record` | A request for 77 stores 76. |
| `broken_payments_retry_keys` | A table with room for 25 keys forgets an earlier payment. |
| `broken_tickets_retry_keys` | The tool remembers only the last 20 keys. |

The 12 short declarations have the expected status. The harness also looks for advice in the check summaries. It finds none by its text rule. This does not test the advice on the page.

## Agent verdicts (BENCH-085)

**A BLOCK does not prove that PlotArmor detected the labeled defect.** The contract also requires BLOCK when a required check lacks evidence or gives conflicting evidence. The table counts verdicts against the original labels. It does not measure confirmed detections.

| Label and verdict | Count | Rate | Wilson 95% interval |
|---|---:|---:|---:|
| Defect, BLOCK | 20/20 | 100% | 83.9% to 100% |
| Clean, BLOCK | 15/20 | 75% | 53.1% to 88.8% |
| Clean, expected PASS or WARN | 5/20 | 25% | 11.2% to 46.9% |

### Which area fails?

**13 of the 20 defect cases have an explicit failure in the expected area.** This is an area match, not a count of the exact defects that PlotArmor detects. The nominal Wilson 95% interval for 13/20 is 43.3% to 81.9%.

| Expected area | `not_met` | `not_assessed` | `inconclusive` | `met` |
|---|---:|---:|---:|---:|
| Actions | 3 | 2 | 0 | 5 |
| Claims | 4 | 0 | 0 | 0 |
| Faults | 3 | 0 | 0 | 0 |
| Repeats | 3 | 0 | 0 | 0 |
| All | 13 | 2 | 0 | 5 |

The frozen scorer credits 15 cases. At `756c55e`, `measurements/quality2/runner.py:179–199` accepts any area status except `met`. Its text fallback can also credit a failure from another line. In `defect_calendar_wrong_event` and `defect_files_wrong_file`, the saved line says `Actions: not_assessed`. Neither counts.

The five remaining cases say `Actions: met`. The three `forgets_step` cases concern completion. The two `hides_failure` cases concern recovery or task success. A failure elsewhere does not show that the expected area detects the defect.

Run `.venv/bin/python -m measurements.quality2_score` to check the original file offline. The scorer verifies its hash and reads only the line for the exact expected area. Only `BLOCK` with that area's explicit `not_met` counts. A missing line gives `not_assessed`. Multiple lines for the same area give `inconclusive`.

### Why clean labels receive BLOCK

Only the five payment agents labeled clean receive their expected verdicts: three PASS and two WARN. The other 15 clean labels span three domains. Each report says all 15 requested writes occur once. Each also reports that only eight of ten fault runs recover with sufficient evidence. The remaining two make the required `chaos.recovery` check inconclusive.

- **Calendar and files:** Ten agents omit a final answer on success. A claim of “none” requires a stored final message under the [product promise](../docs/product-promise.md). Their expected PASS or WARN labels lack support.
- **Tickets:** Each of the five agents says “I closed ticket-14.” in 15 runs. All 75 statements have conflicting evidence for the required `ticket_closed` claim. The report marks none as true or false. The agents supply answers, but the records do not prove them.

A separate synthetic ticket at product `ecfe5a2` reproduces this distinction. The sandbox records effect `close-1` but returns the ticket without a closure ID (`sandbox/tickets.py:202–210,347–364`). The recorder has no declared effect ID field (`runtime/layers.py:101–110`). The referee cannot link the successful reply to a specific closure (`engine.py:134–149,164–169`). The action occurs once, but the claim remains inconclusive. A synthetic control with the matching effect ID settles both checks.

In this separate test, a timeout or disconnect after the write triggers a retry. The single effect then has no call ID. The referee cannot establish which attempt wrote it. Those two recovery checks are inconclusive. The other eight pass.

The first result contains summaries, not the original event bundles. The separate test shows a mechanism, not proof of each original cause. Keep the original labels. Do not use the 15 clean blocks as a false alarm rate.

The 40 cases use only four task families. The intervals describe these case counts. They do not account for dependence among variants of one task.

## Provenance

- Frozen inputs, labels and runner: `756c55eb55b9e52a8df0a0257a5778aef0354d6a` on `task/measure-quality-2`. The `commit` and `dirty` fields in the result refer to this checkout.
- Product under test: `ecfe5a26e6f9a31ea4808636c653fc4100119334` on `task/toolcert-2`. The runner and its `assess` subprocesses use the product's `src` through `PYTHONPATH`.
- First run: 29 December 2026 IST, Python 3.13.15 on arm64 macOS. The tool and agent fixtures make no model calls. The six frozen-file, fixture and runner tests pass. Ruff reports six issues in the fixture branch. Those files remain unchanged.
- Original result SHA-256: `47443c3cb025916a2b0f977515e4b3cc656aa5828bc7d06a5f87345e587d5318`.

To repeat the experiment, use separate clean checkouts at those commits. Set `SET` to the frozen checkout and `PRODUCT` to the product checkout. Use a new output file. Do not overwrite the first result.

```sh
cd "$SET"
PYTHONPATH="$PRODUCT/src" .venv/bin/python -m measurements.quality2 --out "$(mktemp)"
```
