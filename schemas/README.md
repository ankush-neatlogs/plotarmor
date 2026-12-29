# JSON Schema files

Generated from the dataclasses in `src/plotarmor/schema/` and `src/plotarmor/contract.py`. Do not edit them: run `.venv/bin/python -m plotarmor.schema schemas`. `compare-scenario.schema.json` and `pull-request-result.schema.json` are hand-written CLI schemas and are not generated.

A schema never refuses what Python accepts. `tests/test_schema_agreement.py` changes every fixture in every place to show it.

## Only Python checks

Data that a schema accepts can still be refused. The service checks every record with Python, so a client may leave these out, but must expect the error.

| Rule | Where |
|---|---|
| A number is at most 2^53 - 1 in size | Every free JSON value, such as arguments, results and limits |
| Text is valid Unicode, without half of a surrogate pair | All text |
| At most 100 levels deep | All records |
| No key appears twice, and no NaN | The JSON text itself |
| Rules between fields: sums, "is needed for", "belongs to", start before end | `validate` of each record. `tests/contracts/invalid.json` has examples with `caught_by: rules` |
| `seen` of an `effects_read` names only events before the reading: of its own run, only lower numbers. Of the other runs, only what is on record; if it claims more, the reading covers nothing | Events. The second part when the run is judged |
| An id is not repeated, and names something that exists | Runs, results, fault plans, scenarios |
| A check that is known, and its `required` | `run-result`. A reader shows an unknown check by its name |
| The verdict and statuses follow from the checks | Results, assessments |
| Evidence and signatures are true | Nowhere on reading. Call `EvidenceRef.verify` and the certificate functions |

Numbers have one form: 1 and 1.0 are the same, also for an integer. Text that must not be blank needs one character that is white space neither in Python nor in JavaScript.
