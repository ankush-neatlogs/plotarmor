# Security rules

[architecture.md, section 11](architecture.md#11-threat-model-sec-001) has the threats. This page has the rules that answer them: who may read and change what, what is never stored, how long the rest is kept, and what is written down about changes. For each rule it names the code that enforces it and the test that proves it. **Where nothing enforces a rule, it says so and names the card.**

"Service" means the code in [`service/`](../src/plotarmor/service/), [`storage/`](../src/plotarmor/storage/) and [`client/`](../src/plotarmor/client/) of `src/plotarmor/`, on main since 29 December 2026, with [service.md](service.md) and [storage.md](storage.md). It has no addresses for assessments and certificates yet, so what is said here about those in the service is a design.

Owner: the Security lane. Each table names who owns the code behind it.

## What does not hold today

| Gap | What can happen | Card |
|---|---|---|
| A redacted effect id in a Shield decision | `shield_decision` still stores a hidden ID in its effect lists and reason. That tree stays frozen during benchmark runs | SEC-019 |
| The log of the Shield | It holds the text of an exception that the action store raised. The stores of PlotArmor put no values in theirs, but a store of your own may | SEC-019 |
| Nothing is deleted | Every retention time below is a plan. Nothing enforces one, neither in a local file nor in the service | DATA-005, PASS-014, SEC-010 |
| No audit log | Several changes leave no record of who made them | SEC-021 |
| No command to revoke | A certificate and an API key can be revoked from Python only | SEC-022 |

A test that reproduces a gap is marked `known_gap` in [tests/test_security_policy.py](../tests/test_security_policy.py). It is reported as an expected failure, and the suite fails as soon as the gap is closed and the marker is still there.

## Who may read and change a certificate (SEC-003)

| | |
|---|---|
| **Input** | A signed certificate, the reader's list of public keys, an answer about revocations, and what the reader is about to trust: project, agent version, tools |
| **Output** | One `Verification`. Only the state `valid` means certified |
| **Owner** | Certificate lane |
| **Depends on** | SEC-001, CONTRACT-011, `cryptography` for Ed25519 |
| **Verify** | `.venv/bin/python -m unittest tests.test_security_policy tests.test_certificate tests.test_drift tests.test_certificate_bundle` |

| Action | Who | Enforced by | Proof |
|---|---|---|---|
| Verify | Whoever has the file and the issuer's public keys. It needs no key of the service | `certificate.verify` | `test_certificate.VectorTest` |
| Read in a store | The project that owns it. For others it does not exist | `check_scope` in `RecordStore.put` and `get` | `ProjectTest`, `test_service_isolation` |
| Sign | The holder of the private key, and only if every reference leads to a record of the same project | `certificate.sign`, `LocalKey`: a file that only its owner can read | `ProjectTest.test_a_certificate_cannot_rest_on_the_evidence_of_another_project`, `test_certificate` |
| Issue, in the service | The scope `assess` | Not built | |
| Revoke, in the service | The scope `admin`. The name comes from the key, not from the request | Not built. `certificate.revoke` takes any name | SEC-021 |

**A revoked certificate counts nowhere.** Every way to a usable certificate goes through `open_certificate`:

| Reader | After a revocation | Proof |
|---|---|---|
| `verify`, `open_certificate`, `resolve`, `bundle.check` | `revoked`, and no certificate comes back | `RevokedTest.test_no_reader_takes_a_revoked_certificate` |
| `assess_production` | BLOCK, without a baseline | `test_drift...test_a_baseline_that_was_revoked_or_cannot_be_asked_about` |
| The same assessment, signed again | `revoked` | `RevokedTest.test_the_same_assessment_signed_again_stays_revoked` |

| Invalid state | What happens |
|---|---|
| Nobody could be asked about revocations, or the answer is over a day old | `revocation_unknown`. So a reader who works offline can trust a revoked certificate for up to one day, and not longer |
| The answer is about another project | `revocation_unknown` |
| The answer is about another assessment, or names no scope | `revocation_unknown`. Ask with `revocations_of` for that assessment, or supply an explicit `project_wide=True` list |
| The stored revocation is damaged, or gone from an assessment directory | `revocation_unknown`: `RevokedTest.test_a_revocation_that_cannot_be_read_does_not_make_it_valid`, `test_cli_records` |
| Another project revokes it | Ignored |
| The signing key leaked | `key_withdrawn`, for everything that it signed |

Three things that a revocation does not do. It takes back one assessment: an older one of the same version that is still valid counts again, so revoke each that is wrong. It does not change a production result of an earlier window, which says what was true then. And `report.json` and `report.txt` in an assessment directory are written once: `plotarmor show` and `verify` have the state of today.

## Who may read raw evidence (SEC-004)

Raw evidence is the events: what the tools got and returned, after redaction, and all messages.

| | |
|---|---|
| **Input** | A request with a key, or a path to a file |
| **Output** | Events of the project of the key. Nothing else in the request decides the project |
| **Owner** | Service and Storage lanes. For local files, the Runtime and CLI lanes |
| **Depends on** | SEC-001, CONTRACT-010, SEC-002 |
| **Verify** | `.venv/bin/python -m unittest tests.test_security_policy tests.test_service_isolation tests.test_service_api` |

| Rule | Enforced by | Proof |
|---|---|---|
| Evidence of one project cannot be reached from another | Local: every query names both ids. Service: the project comes from the key, every query names it, and row-level security holds without the query | `ProjectTest`, `test_shield_store`, `test_service_isolation`. The last one takes each protection away and shows that its probe then finds the leak |
| A record of another project looks like none | `None` from a store, 404 from the service | The same |
| An assessment cannot cite evidence of another project | `StoredEvidence` reads one project only. `drift.compare`, `receipts.report` and `Calls` refuse mixed events | `test_certificate...test_runs_of_another_version_tenant_plane_or_tool_set_prove_nothing`, `test_receipts_report`, `test_drift` |
| Local files are for their owner | The event file, the claims file, the key and the records of an assessment are made with mode 0600. A warning says when others can read an older event file | `test_shield_store`, `test_runtime_recording`, `test_certificate` |
| The local web page is for this machine | It listens on 127.0.0.1 only and refuses a request whose `Host` is another name | `test_server` for `plotarmor serve`, `test_assess` for `plotarmor show` |
| A key that only writes cannot read | The scope `ingest` cannot read events, passports or receipts | `test_service_api...test_a_key_does_what_its_scopes_allow` |

**Decision:** the scope `read` gives passports and raw events together. That is right for the team that owns the agent, and for nobody else. Do not give a `read` key to a person who may see only results: send them the certificate. A separate scope for raw evidence is needed before the service shows results to people outside the team.

| Invalid state | What happens |
|---|---|
| No key, a wrong, a revoked or an expired one | 401, the same answer for each. A revoked key stops at the next request |
| A record is stored in the place of another project | The store says that it is damaged. It never returns the record |
| A tool's `read_back` reads with wider rights than the tenant has | PlotArmor cannot see this. The owner must not do it: [architecture.md](architecture.md#reading-back) |

## Who may act on a write (SEC-005)

| | |
|---|---|
| **Input** | An action, an attempt or a stored slot, and a key of the project |
| **Output** | A `Claim`, a changed slot, or an `ActionReceipt` |
| **Owner** | Shield lane for the rules, Service lane for the keys |
| **Depends on** | SEC-001, CONTRACT-008, IDEM-001 |
| **Verify** | `.venv/bin/python -m unittest tests.test_shield_store tests.test_shield_settle tests.test_service_actions tests.test_service_isolation` |

| Action | Who | Holds today |
|---|---|---|
| Claim, retry and finish a write, and get its stored result | The scope `ingest` of the same project. So an agent's key is as secret as the results of its tools | Yes: `may("ingest")` and `own` in `service/app.py` |
| Read an action receipt | The scope `read`. A receipt has the identity and the content of the write and never the tool's result | Yes: `test_service_api...test_the_receipt_of_a_write_names_its_evidence_and_holds_no_result` |
| Settle a write in doubt | A person, never an agent. In the service that needs a key with the scope `settle`, and the name is the label of that key | Yes: `finish` in `service/app.py`, and `test_service_actions`. Locally whoever can write the claims file can settle, by `plotarmor settle` |
| Change a stored slot in any other way | Nobody. The store uses only the place and the attempt of the record that a caller sends | Service: yes, `storage/actions.py` and `test_service_actions`. Local file: `finish` in `shield/sqlite.py` takes only the place and the attempt from the caller, `SettlementTest`. Whoever can write the file itself can still change it |
| Make a receipt | Nobody. It is computed from events | Yes: `passport.action_receipts` |

| Invalid state | What happens |
|---|---|
| Two projects write to the same order with the same tool | Two actions. Neither sees the other: `ActionStoreConformance.test_tenants_projects_tools_work_and_orders_are_apart` |
| The record in a request names another project than the key | 403, and nothing is changed |
| A person settles before the tool can have ended | Refused: `test_shield_settle` |
| Somebody controls the agent's process | Out of scope. That process can report false events and false results. Stored claims are what was reported |

## What is never stored (SEC-006)

| | |
|---|---|
| **Input** | Arguments, results, messages, requests, effects and errors, live or from an import |
| **Output** | A `Payload` that says what is gone. A check that needs it is `not_assessed` |
| **Owner** | Runtime lane: `runtime/payloads.py`. The recorder and the importer use the same functions |
| **Depends on** | SEC-001 |
| **Verify** | `.venv/bin/python -m unittest tests.test_security_policy tests.test_runtime_recording tests.test_runtime_guard` |

The agent and the tool always get the whole value. Only the record goes without it.

Hidden effect IDs become `hidden-1`, `hidden-2`, and so on, in first-appearance order within one work. Helpers in the same process share these names. Call attribution uses the real IDs before this change. The map stays in memory only. If that map is gone, a later read cannot use a hidden pre-run ID to prove which effects are old. That tool stays `not_assessed`.

| What | How it is recognized | Proof |
|---|---|---|
| A field that the owner names in `redact` | By name, at any depth, also inside JSON text | `test_runtime_recording.RedactionTest` |
| A secret | By the last words of its name. `db_password`, `openaiApiKey`, `github_tokens`, `client_secret_value` | `SecretTest.test_a_secret_under_any_name_for_one_never_reaches_the_events` |
| The same in a list of names and values, such as headers | `{"name": "Cookie", "value": ...}` and `("X-Api-Key", ...)` | `SecretTest.test_a_secret_in_a_list_of_names_and_values_is_taken_out` |
| A secret in free text | An `Authorization` or `Cookie` header, what follows `Bearer` if it has a digit or 20 characters, the password in `scheme://user:password@host`, a user of 20 characters or more in such an address, and a private key block | `SecretTest.test_a_token_in_free_text_is_taken_out_and_the_text_says_so`, `..._linear_time` |
| A value from above that comes back in the text of an error | By its value, in every form that is known, also in parts | `test_runtime_recording...test_no_form_of_a_redacted_value_is_in_an_error` |
| The same in an import | The same | `SecretTest.test_an_import_takes_out_what_the_recorder_takes_out`, `..._opentelemetry_...` |
| The fields of a request for a tool that nobody in this project has wrapped yet | All of them go, because `redact` is not known yet | `SecretTest.test_a_request_for_a_tool_that_is_wrapped_later_is_stored_without_its_fields` |

**Decision about names.** The last words say what a value is. `password_policy_url` is a link, `token_count` a number and `next_page_token` a place in a list, so they stay: they are evidence, and they open nothing. `tokens` are a secret, unless the word before says that they are counted (`max_tokens`, `input_tokens`) or the value is a number. If your link does open something, put it in `redact`.

**Not found, so the owner must name them in `redact` or not send them:**

- a secret under a name such as `pin`, `cvv`, `card_number`, `otp` or `dsn`, unless its text is one of the forms above;
- a password in a sentence or after a name in free text, such as `password=...` or `?token=...`, and `user:password@host` without `scheme://`;
- a bearer token of fewer than 20 letters without a digit, outside a header, and a key such as `sk-...` that stands alone in a text;
- a secret that a tool returns under another name or in its own words, such as `card_ref abc-123 exists already` when PlotArmor has never seen `abc-123`;
- a redacted field of a request, if another tool of the same project has the same name, was wrapped before, and does not hide that field. Give each tool a name of its own.

Where values can still be, on purpose:

| Place | What is there |
|---|---|
| The claims file, and `action_slots` in the service | The result of a finished write, without `redact` but **with** fields such as `token`, because a repeat is answered with it. The service gives it to `ingest` keys only |
| Hashes | `action_key` and `content_sha256` cover redacted fields too, and `source_ref.sha256` covers the whole line of an import. Whoever can read them can try out short values, such as a phone number |
| The way to the service | A claim carries the identity and content fields as they are, also those in `redact`. The service stores their hashes only. So use TLS |
| Logs | The kind and the place of a failure, never its text. Service: `test_the_log_holds_no_key_and_nothing_that_was_sent`. Shield: see SEC-019 |
| `docker compose logs setup` | The first API key of a service. Make a new key for real use, and revoke the first one |

| Invalid state | What happens |
|---|---|
| A value that cannot be searched, such as an object with a hidden field in an error | The whole text of the error goes |
| A payload over 256 KiB | Its hash covers what is left after the redaction |
| An import that its source had cut | The value keeps `[redacted]` in the place of a secret, and counts as not whole. A list of what is gone would say that the rest is whole |
| An identity field is redacted | The write cannot be recognized from the record. The receipt is missing, and its checks are `not_assessed` |

## Personal data and how long it is kept (SEC-007)

| | |
|---|---|
| **Input** | Any stored record |
| **Output** | Deleted or emptied after its time |
| **Owner** | Storage lane, and the worker of the service when it exists. For local files, whoever runs the agent |
| **Depends on** | SEC-001, ARCH-009. SEC-010 defines erasure on request |
| **Verify** | Nothing to run: no code enforces it. `grep -rn --include='*.py' "DELETE FROM" src/plotarmor` finds only the list of migrations |

| Data | Personal data in it | Keep | Today |
|---|---|---|---|
| Events | Arguments, results, messages: names, addresses, order numbers | 90 days. Longer while a valid certificate cites them | For good |
| Stored result of a write | The same | 30 days | For good |
| Slots | Hashes, effect ids, the name of who settled it | 400 days. **Never delete one that is `claimed` or `uncertain`: its write could be made twice** | For good |
| Passports, receipts, results, reports | Identity and content of writes, quotes from messages | 400 days | For good |
| Certificates, revocations, audit events | The name of the person who revoked | 7 years | For good |
| Evidence bundle | All events of its runs | As the receiver decides. Treat it like the data of the agent | A file |

Rules for the owner of an agent:

- Put personal data that no check needs into `redact`. What is not stored need not be deleted.
- An identifier of a person as identity field, such as an email address, comes back in receipts. Use an order or ticket number.
- Names of people in `actor` and `person` are what somebody typed. Use a work name.
- Until something deletes, delete by hand: the event file when its runs are no longer needed. **Never the claims file while an agent can still repeat its work.**

| Invalid state | What must happen |
|---|---|
| A slot in doubt is old | It stays until a person settles it |
| Evidence that a valid certificate cites is due | It stays until the certificate has ended |
| Evidence was deleted | A check that needs it is `not_assessed`. It never becomes a pass |

## Deletion and erasure on request (SEC-010)

Today, no service address, CLI command, worker, or storage method accepts an erasure request. A service key has no delete scope. A database owner can delete rows outside the service, but the service does not record that change and the remaining evidence can become damaged. A local owner can remove files by hand, but the claims file must stay while an agent can repeat work.

| Data | Stored where today | What deletion can do today |
|---|---|---|
| Events, action slots, passports, results and receipts | Local files or the Postgres tables in `storage/sql/` | No service operation or PlotArmor command deletes them. Manual deletion can make a check `not_assessed` or make the store damaged |
| Signed certificates | The local assessment directory | `certificate.revoke` adds a revocation record. It does not delete the signed certificate. The service has no certificate store |
| Audit events | No audit store exists on main | Nothing can delete an audit event today. An append-only audit store is planned |

A future erasure worker is planned. It must delete only data past its retention rule, preserve a slot that is `claimed` or `uncertain`, preserve evidence cited by a valid certificate, and preserve signed certificates and append-only audit events. The owner of the service will run that worker. No service key may request it until an audited erasure address exists.

Invalid states include a deleted slot that can be repeated, a deleted certificate reference, a missing cited event, and a change without an audit event. Today the code reports some missing evidence as `not_assessed` or raises `StorageError`; it does not repair these states.

Verify the current boundary with:

```sh
.venv/bin/python -m unittest tests.test_security_policy tests.test_service_isolation
rg -n '@app\.(delete|erase)|DELETE FROM|def (remove|delete|erase)' src/plotarmor/service src/plotarmor/storage
```

## Audit events (SEC-009)

An audit event says who changed what, when and why. It is no evidence about an agent, and no check uses it.

| | |
|---|---|
| **Input** | A change from the table below |
| **Output** | One event: `org_id`, `project_id`, `at_ms` by the clock of the database, `actor` (the `key_id`, and the name of the person if there is one), `action`, `subject` (kind and id), `reason`, and the hash of the record before and after. **No values, no payload, no key** |
| **Owner** | Service lane |
| **Depends on** | SEC-001, CONTRACT-007, SEC-017: with the scope `settle`, the name comes from the key |
| **Verify** | `.venv/bin/python -m unittest tests.test_certificate tests.test_shield_settle` for what is on record today |

| Change | On record today | Missing |
|---|---|---|
| `certificate.issued` | The certificate has the time and the key that signed it | Who asked for it |
| `certificate.revoked` | `Revocation`: actor, reason, time. The first one stands and is never replaced | Whether the actor is who they say |
| `key.withdrawn` | Time and reason in the list of keys | Who |
| `action.settled` | `Settlement`: person, reason, time and what they found, on the slot for good. The next attempts keep it | Locally, whether the person is who they say. In the service the name is the label of the key |
| `action.allowed_unprotected` | `shield_decision` with `shield_failed` or `unprotected` in the events of the run | Nothing |
| `api_key.created`, `api_key.revoked` | The time, in `api_keys` | Who, and why |
| `evidence.read` in bulk, `evidence.erased` | Nothing | All of it |

Rules for the code that will write them (SEC-021):

1. The change and its audit event are stored in one transaction. If the event cannot be stored, the change does not happen.
2. They are only ever added. The role of the service may insert and read them, and not update or delete.
3. A refused try to revoke, settle or make a key is an event too.
4. `actor` comes from the key and never from the request.

| Invalid state | What must happen |
|---|---|
| A change without an audit event | It cannot occur, by rule 1. If one is found, the store is damaged |
| No reason is given | Refused. `Revocation` and `Settlement` refuse an empty reason today |
| Two people revoke the same certificate | The first revocation stands. The second try is an audit event |
