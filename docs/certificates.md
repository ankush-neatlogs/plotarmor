# Certificates, passports and drift

A **certificate** says that one version of an agent passed all required checks, on recorded runs, with limits that you set before. A **passport** lists which evidence exists for one run. **Drift** is a difference between production and what was certified.

Signatures need an extra package. In your PlotArmor checkout, run `uv pip install -e '.[sign]'`. Without it everything can be read, and a certificate is `not_checked`.

## Certify a version

```python
from plotarmor import certificate as c

policy = c.Policy(set_at_ms=..., limits={"max_cost_per_success_microusd": 50_000}, repeats=5,
                  comparable=(c.Comparable("completion_rate", "stability.completion", lowest=0.95),))
evidence = c.StoredEvidence(events, records, org_id, project_id)
assessment = c.assess_build(..., policy=policy, results=reports, evidence=evidence, created_at_ms=now)
certificate = c.issue(assessment, now)                               # None for a BLOCK
signed = c.sign(certificate, c.LocalKey.load("~/.plotarmor/key.pem"), evidence)
```

`reports` are the stored results of ToolCert, ChaosBench, Stability, Receipts and economics. Set the policy before the first run: later limits prove nothing. `comparable` says what production is held to. Without it, no window in production can pass.

| Result | When | What you get |
|---|---|---|
| **PASS** | Every claim is met | A certificate |
| **WARN** | Only the cost is over its limit or unknown | A baseline, titled "Not certified" |
| **BLOCK** | Anything else, also a check that nobody made | The report only |

A single run is judged more mildly: its WARN also means that the actions are right and only words are open. A certificate never rests on such a WARN.

A check counts only if each reference leads to a stored record of this project that still holds the cited value, from a run of this version with these tools. If not, it is `not_assessed` and says what is missing. `c.sign` checks this again and refuses otherwise.

## Verify a certificate

```python
answer = c.verify(signed, keys, now, revocations, c.Expected(org_id, project_id, agent, c.pin(tools)))
answer.certified, answer.state, answer.reason
```

| State | Meaning |
|---|---|
| `valid` | Certified now. The only state that means this |
| `not_certified` | A sound baseline from a WARN |
| `invalid` | Not readable, or not what was signed |
| `unknown_key` | Not in your list of keys. Get the list from the issuer, never from the one who shows you the certificate |
| `not_checked` | This machine has no package for signatures, so nobody knows if it is good. The reason has the command that installs it |
| `key_withdrawn`, `revoked` | Taken back for good |
| `mismatch` | For another project, agent version or tool set than in `Expected` |
| `expired`, `not_yet_valid` | Outside its time: 90 days from the assessment, at most 365 |
| `revocation_unknown` | Nobody could say whether it was revoked, or the answer is over a day old. Ask again |

Everything but revocation works offline. Pass `None` for `revocations` if you cannot ask. Use `c.revocations_of(records, org_id, project_id, assessment_id, now)` for one assessment. An empty answer proves no revocation only when it names that assessment. A complete project list uses `c.Revocations(org_id, project_id, now, items, project_wide=True)`. An older answer without either scope gives `revocation_unknown`. An `UnverifiedCertificate` is only a file: never show it as a result.

The signature is Ed25519 over the UTF-8 bytes of `payload`. `tests/contracts/signing.json` has cases with their answers for other languages.

## Keys

- `c.LocalKey.create(path)` makes a key that only you can read. It never replaces a file.
- Readers need `c.KeyList((key.public,))`. A key id is made from the public key.
- If a key leaks: `keys.withdraw(key_id, now, reason)`, publish the list, and sign the stored assessments again with a new key. This does not make them last longer.
- `c.revoke(records, org_id, project_id, assessment_id, ...)` takes back one assessment.
- In the directory of `plotarmor assess`, `revocations.json` lists every revocation. If it is missing or does not agree with the files in `records/Revocation`, or one of them cannot be read, the state is `revocation_unknown`. A directory from before this list has none: assess the version again. Copy a directory as a whole.
- **What this local check cannot see:** somebody who can write to the directory can change the files and the list together, or put back an older copy of the whole directory. Keep it where only you can write. For others, publish your revocations and let them pass these to `c.verify`.

## The evidence bundle

`certificate.bundle.build(signed, evidence, key)` collects the certificate, a report, all events of the runs and every cited record, with a signed list of hashes. `write_zip` or `write_directory` stores it. `check(read(path), keys, now, revocations)` needs only your public keys and finds a change of any byte. The bundle holds what the tools sent and received: treat it like the data of your agent.

Whoever checks certificates or bundles upgrades PlotArmor before those who make them: a reader refuses a field that it does not know, such as `seen` of an `effects_read` event since 29 December 2026.

It shows that the evidence is whole and that the verdict follows from the checks. It does not run the checks again, and it cannot show that the events are true: whoever controls the agent's process can record false ones.

## Passports

`passport.settle(...)` opens the passport of a run, and makes it final one minute after its work has ended or after a day without events. Call it from a schedule. A section is `recorded`, `none`, `not_sampled`, `missing` or `conflicting`, and `missing` says what: the end of a crashed run, lost events, a write that nobody read back, a sub-agent without a record. `passport.differences` makes a passport again from the events and compares.

## Production

`c.resolve` finds the certificate of the running version, `drift.compare` compares, and `c.assess_production` gives the result of a window. No certificate, or one that expired, was revoked or is for another agent, means BLOCK.

On one machine, `plotarmor drift DIR EVENTS` does the comparison: `DIR` is what `plotarmor assess --key FILE --dir DIR` filled, and `EVENTS` the file of `Armor(..., events=EVENTS)`. `assess` certifies for the organization `local` and the project `default`, so record production runs with the default `Armor(..., events=EVENTS)` project. Directories made before this change with project `trials` remain readable. The command changes nothing on the side of production, also while the agent runs: it reads a private copy of `EVENTS`, which needs as much free space in the temporary folder. It stores its report in `DIR`, where `plotarmor show` finds it, and changes nothing else there. If `DIR` cannot be written, it says so and gives the same answer. It says how many runs of the agent it left out, because they are of another project or time. It cannot see a run of which no event is left.

| Drift check | Compares |
|---|---|
| `version`, `model`, `prompt`, `config` | What each run reported with what was tested. Not reported is `not_assessed` |
| `tools` | The definitions of all tools, also of sub-agents |
| `side_effects` | Every effect must come from a tested tool that is declared to write |
| `behavior` | The mean over the window with your limit: `completion_rate`, `success_rate`, `tool_calls_per_run`, `write_calls_per_run` or `failed_calls_per_run` |

`cost_per_success_microusd` belongs to economics, so it gives WARN and never BLOCK. The version of a sub-agent is not compared.

`drift.alerts` returns records and sends nothing. The same problem in a later window has the same `topic`. The owner of the agent acts on them: release the certified version again. It is over when the next window has no alert with this topic.
