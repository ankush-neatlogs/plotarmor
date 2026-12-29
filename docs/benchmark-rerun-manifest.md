# Benchmark rerun manifest

`measurements/rerun_manifest.py` writes one atomic `plotarmor.bench-rerun/v1` file before a benchmark child starts.

The manifest freezes:

- `external`: benchmark commit and recorded external tree hashes.
- `plotarmor`: PlotArmor commit and source tree hashes, including the Shield tree.
- `selection` and `selection_sha256`: benchmark, model, trial, plan, and dispatch commands.
- `declarations`: declaration versions and hashes.
- `model` and `provider`: pinned model and provider settings.
- `caps`: list-price caps.
- `ledgers`: absolute ledger paths.
- `resume_binding`: the immutable evidence and dispatch-unit hash.

`units` records each dispatch unit. `lifecycle` records `planned`, `running`, `stopped`, or `completed` state.
A stop records `stop_reason`, and `resume_units` lists incomplete units. `reservations` stores only IDs received from the ledger.

Resume refuses changed evidence, changed dispatch units, missing ledgers, legacy ledgers, conflicting reservations, or a changed Shield tree.
`accept_result` runs offline list-price reconciliation. Missing or conflicting usage or charge evidence is `not_assessed`.

The manifest does not contact a provider, invent a provider ID, or prove an invoice.
