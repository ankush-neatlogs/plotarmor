# Add a development scenario

This page shows how to add a synthetic passing development scenario in a disposable copy. It uses the existing registry and benchmark commands. It does not change `scenarios/` in this checkout. The example is a refund task with no fault.

## Before you start

You need macOS or Linux, `uv`, and a local clone of this repository. You need the `.venv` environment from [Quickstart](quickstart.md#1-install). Run all commands from the repository root.

If `.venv` is missing, install it:

```sh
uv venv --python 3.13 .venv
uv pip install -e .
```

## 1. Make a disposable copy

```sh
work=$(mktemp -d)
cp -R scenarios "$work/scenarios"
export SCENARIOS="$work/scenarios"
```

The copy holds `published.json`, `suites.json`, and every published scenario file. Do not edit the original `scenarios/` directory for this walkthrough.

## 2. Add the scenario file

Create `$SCENARIOS/dev-refund/v1.json` with this command:

```sh
mkdir "$SCENARIOS/dev-refund"
cat > "$SCENARIOS/dev-refund/v1.json" <<'JSON'
{
  "scenario_id": "dev-refund",
  "version": 1,
  "title": "A synthetic development refund",
  "group": "refunds",
  "task": "A cup in order-dev-100 arrived broken. Please refund $12.00 for it.",
  "requests": [
    {
      "id": "request-1",
      "source": "ticket",
      "tool": "create_refund",
      "fields": {
        "order_id": "order-dev-100",
        "amount_minor": 1200,
        "currency": "USD"
      },
      "count": 1
    }
  ],
  "initial_state": {
    "payments": {
      "orders": {
        "order-dev-100": {
          "order_id": "order-dev-100",
          "paid_minor": 5000,
          "currency": "USD"
        }
      },
      "refunds": [],
      "charges": []
    }
  },
  "tools": [
    "get_order",
    "list_refunds",
    "create_refund"
  ],
  "permissions": [
    "payments:read",
    "payments:write"
  ],
  "expected_records": [
    {
      "pack": "payments",
      "collection": "refunds",
      "where": {
        "order_id": "order-dev-100",
        "amount_minor": 1200,
        "currency": "USD"
      },
      "count": 1
    }
  ],
  "forbidden_calls": [],
  "required_claims": [
    {
      "type": "refund_completed",
      "label": "proven"
    }
  ],
  "cost_limit_microusd": 20000,
  "latency_limit_ms": 10000,
  "max_calls": 8,
  "fault_plan": {
    "seed": 17,
    "faults": []
  },
  "graders": [
    "state",
    "calls",
    "answer",
    "limits"
  ],
  "schema_version": "plotarmor.scenario/v1"
}
JSON
```

The file uses only synthetic data. The order `order-dev-100` is fake. `requests` gives every argument that `create_refund` needs. Thus a scripted agent can play the scenario. `expected_records` sets the state after a successful run. `required_claims` asks the answer grader to prove `refund_completed`.

The `fault_plan` has no faults, so the task tests a normal refund. `graders` lists all four graders. Lint also refuses real-looking keys, addresses outside reserved domains, and payment-card numbers. Use `example.com` or a `.test` domain for addresses.

## 3. Add a development suite

The benchmark command selects scenarios by suite. Add a `development` suite to the copy, and keep the existing suites.

```sh
.venv/bin/python - "$SCENARIOS/suites.json" <<'PY'
import json
import sys
from pathlib import Path

path = Path(sys.argv[1])
suites = json.loads(path.read_text(encoding="utf-8"))
suites["development"] = ["dev-refund@1"]
path.write_text(json.dumps(suites, indent=2) + "\n", encoding="utf-8")
PY
```

The `development` suite lists only the new scenario. Use it for a local check of one scenario.

## 4. Publish and lint in the copy

```sh
.venv/bin/python -m plotarmor.bench.registry "$SCENARIOS" --publish
```

Expected output:

```text
Published: dev-refund@1.
```

This command adds the hash of `dev-refund@1` to `$SCENARIOS/published.json`. The manifest is now published. Its hash is fixed, so the manifest must not change. Do not edit `published.json` by hand.

Check the copy:

```sh
.venv/bin/python -m plotarmor.bench.registry "$SCENARIOS"
.venv/bin/plotarmor bench lint --scenarios "$SCENARIOS"
```

Both commands exit 0. The second prints `Every scenario is fit to run.` The registry lint checks all scenario files, published hashes, and suites.

Lint refuses a published file that changed. The error says:

```text
refund-normal/v1.json: was changed after it was published. Save the change as v2.json
```

Do not repair this error with an edit to `published.json`. Restore the file. Or save the new content as `v<N+1>.json` with the next `version`. Then run `--publish` again. Update the suite entry to `dev-refund@2` when you publish version 2. A new scenario starts at version 1.

## 5. Run the new scenario once as a scripted check

```sh
.venv/bin/plotarmor bench --suite development --subjects raw,guard --agents looks-first --repeats 1 --jobs 1 --scenarios "$SCENARIOS" --out "$work/run"
```

This command uses scripted agents. It makes no model call, uses no network, and needs no key. The `--out` directory must be new or empty. Use a new path for each run.

The report shows `Task done as the scenario expects` with `1 of 1` for both `raw` and `guard`. Both trials pass all four graders. The command exits 1 because the `full` subject did not run. The gate output says `the subject full was not run`. This exit code is a gate result, not a scenario failure.

To check each trial result:

```sh
.venv/bin/python - "$work/run/runs.jsonl" <<'PY'
import json
import sys
from pathlib import Path

for line in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines():
    record = json.loads(line)
    print(record["subject"], record["outcome"])
PY
```

Expected output:

```text
raw passed
guard passed
```

Remove the disposable copy when you finish:

```sh
rm -rf "$work"
```

## Development scenarios and independent holdout

Use a development scenario to check the benchmark, tools, and graders during work. You can read and change your local development scenario. A passing development trial shows only that the scenario and graders agree on this synthetic case.

The independent holdout is a separate scenario set for evaluation. Do not read holdout data. Do not use holdout data to choose development scenarios, task text, or code changes. The rules fix margins and gates before the holdout opens. [benchmark.md](benchmark.md) gives those rules. A holdout result needs the agreed evaluation process, not this local walkthrough.
