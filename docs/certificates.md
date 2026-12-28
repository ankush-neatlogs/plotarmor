# Certificates, passports and drift

A **certificate** says that one version of an agent passed all required checks, on recorded runs, with limits that you set before. A **passport** lists which evidence exists for one run. **Drift** is a difference between what runs in production and what was certified.

You need `pip install 'plotarmor[sign]'`. The results of ToolCert, ChaosBench, Stability, Receipts and economics must be stored before you assess them.

## Certify a version

```python
from plotarmor import certificate as c

policy = c.Policy(
    set_at_ms=...,                          # before the first run. Later limits prove nothing
    limits={"max_cost_per_success_microusd": 50_000},
    repeats=5,                              # at least 2
    comparable=(c.Comparable("completion_rate", measured_by="stability.completion", lowest=0.95),),
)
evidence = c.StoredEvidence(events, records, org_id, project_id)
assessment = c.assess_build(org_id=..., project_id=..., agent=..., tools=..., policy=policy,
                            results=[...], evidence=evidence, created_at_ms=now)
certificate = c.issue(assessment, now)      # None for a BLOCK
signed = c.sign(certificate, c.LocalKey.load("~/.plotarmor/signing-key.pem"), evidence)
```

`tools` are those of the agent and of its sub-agents. `comparable` says what production will be held to. If you leave it empty, drift is `not_assessed` and every production window ends as BLOCK. Report the model, provider, prompt hash and configuration hash of the agent: what is not reported cannot be compared.

| Result | When | What you get |
|---|---|---|
| **PASS** | Every claim is met | A certificate |
| **WARN** | Only the cost is over its limit or unknown | A baseline, titled "Not certified". Production can be compared with it |
| **BLOCK** | Anything else, also a check that nobody made | The report only |

A check counts only if each of its references leads to a stored record of this project that still holds the cited value, from a run of this version, with these tools, that started after the limits were set. If not, it becomes `not_assessed` and says what is missing. `c.unsupported(assessment, evidence)` asks the same about an assessment from elsewhere. `c.sign` asks it too, and refuses.

## Verify a certificate

```python
answer = c.verify(signed, keys, now, revocations, c.Expected(org_id, project_id, agent, c.pin(tools)))
answer.certified   # True only for `valid`
answer.reason
```

| State | Meaning | What to do |
|---|---|---|
| `valid` | Certified now | |
| `not_certified` | A sound baseline from a WARN | Do not show it as a certificate |
| `invalid` | Not readable, or not what was signed | Get it again from the issuer |
| `unknown_key` | The key is not in your list | Get the list from the issuer, never from the one who shows you the certificate |
| `key_withdrawn` | The key leaked or was retired | Ask for a certificate with the new key |
| `revoked` | Taken back for good | Assess a new version |
| `mismatch` | For another project, agent version or tool set than in `Expected` | Assess what you want to release |
| `expired`, `not_yet_valid` | Outside its time | Assess again, or check your clock |
| `revocation_unknown` | Nobody could say whether it was revoked, or the answer is over a day old | Ask again. It is not valid until then |

An `UnverifiedCertificate` is only a file. It proves nothing before `verify`. `answer.usable` is also true for a baseline, so never show it as "certified".

**Offline:** everything but revocation works without a network. Pass `None` for `revocations` if you could not ask. An empty `Revocations` says that you asked and there were none.

**Time:** 90 days from the assessment, at most 365. Signing again does not extend it.

## Keys

`c.LocalKey.create(path)` makes a key that only you can read, and never replaces one. `load` refuses a file that others can read. The key id is made from the public key. Give readers a `KeyList` with `key.public`.

If a key leaks: `keys.withdraw(key_id, now, reason)`, publish the list, and sign the stored assessments again with a new key. All certificates of the old key end at once, because with the key any date can be forged.

`c.revoke(records, org_id, project_id, assessment_id, ...)` takes back one assessment. It cannot be undone.

## The evidence bundle

```python
from plotarmor.certificate import bundle

files = bundle.build(signed, evidence, key)          # refused if a record is missing
bundle.write_zip(files, "refund-agent-1.4.0.zip")    # or write_directory
found = bundle.check(bundle.read("refund-agent-1.4.0.zip"), keys, now, revocations)
found.certified, found.problems
```

It holds the certificate, a report, all events of the assessed runs, every cited record, and a signed list with the SHA-256 of each file. Whoever has your public keys can check it without PlotArmor's database. A change of any byte is found. The bundle contains what the tools sent and received, without the fields that you redact: treat it like the data of your agent.

To check it without PlotArmor: verify the Ed25519 signature over the bytes of `payload` in `manifest.json` and in `certificate.json`, hash the files, and follow each reference to its event or record. A reference holds the SHA-256 of the canonical JSON (RFC 8785) of the value at `path`. `tests/contracts/signing.json` has test cases with their answers.

The bundle shows that the evidence is whole and that the verdict follows from the checks. To repeat the checks themselves, run each lane's rules, in the version named in the claim, on the events. A signature does not show that the events are true: whoever controls the agent's process can record false ones.

## Passports

`passport.settle(...)` opens the passport of a run and makes it final one minute after the last run of the work has ended, or after a day without any event. Call it from a schedule.

Each section is `recorded`, `none`, `not_sampled`, `missing` or `conflicting`. `missing` always says what: the end of a crashed run, lost events, a write that nobody read back, a sub-agent without a record. A final passport never changes. `passport.differences` makes it again from the events, and also finds events that came later.

## A window in production

1. `passport.passport_report` and `c.report_from_results(ClaimName.IDEMPOTENCY, ...)` make two of the reports. Receipts and economics come from their lanes. Store them.
2. `c.resolve(...)` finds the certificate of the running version. A run that names a certificate is measured against that one only.
3. `drift.compare(certificate, agent, runs, window)` makes the drift report. Store it.
4. `c.assess_production(...)` gives the result. It verifies the certificate again. No certificate, or one that expired, was revoked or is for another agent, means BLOCK.

| Drift check | Compares |
|---|---|
| `drift.version`, `model`, `prompt`, `config` | What each run reported with what was tested. One run with another value is drift |
| `drift.tools` | The definitions of all tools, also of sub-agents. A changed definition is drift, even with the same version |
| `drift.side_effects` | Every effect must come from a tested tool that is declared to write |
| `drift.behavior` | The mean over the window with your limit, by a fixed rule. The number of runs is shown |

Behaviors that can be compared: `completion_rate`, `success_rate`, `tool_calls_per_run`, `write_calls_per_run`, `failed_calls_per_run`. `cost_per_success_microusd` belongs to economics, so it gives WARN and never BLOCK. The version of a sub-agent is not compared, only its tools.

## Alerts

`drift.alerts(...)` returns records and sends nothing. The kinds are `drift`, `not_assessed`, `no_baseline` and `expires_soon` (14 days before). The same problem in a later window has the same `topic`, so a sender can tell people once.

| For whoever connects a sender | |
|---|---|
| Owner | The owner of the agent |
| Metric | Alerts of kind `drift` and `no_baseline`, by `topic` |
| Go back | Release the certified version again. Its certificate is still valid |
| It is over when | The next window has no alert with this `topic` |
