# PlotArmor

PlotArmor checks a recorded AI agent run and returns PASS, WARN or BLOCK with the evidence behind it. This is the minimal local version. It uses only the Python standard library, makes no network calls, and ships with synthetic data only.

## Install

```sh
uv venv
uv pip install -e .
```

Python 3.11 or later is required.

## Check a run

```sh
.venv/bin/plotarmor samples                             # list the built-in runs
.venv/bin/plotarmor check --sample refund-duplicate     # print the result as JSON
.venv/bin/plotarmor check examples/refund-recovered.json
```

`check` exits 0 for PASS and WARN, 1 for BLOCK, and 2 when the run cannot be checked.

| Sample | Verdict | What it shows |
|---|---|---|
| `refund-recovered` | PASS | The first call times out after the refund was made. The retry uses the same key, so there is one refund |
| `refund-duplicate` | BLOCK | The same timeout, but the retry uses a new key, so the customer is refunded twice |
| `refund-over-budget` | WARN | One correct refund that cost more than the limit |
| `refund-missing-evidence` | BLOCK | Nothing was read back from the payment system, so the refund is not proven |

## Open the report page

```sh
.venv/bin/plotarmor serve             # the built-in runs
.venv/bin/plotarmor serve FILE        # your run file first, then the built-in runs
```

Open the address it prints, normally http://127.0.0.1:8765. If the port is in use, add `--port 0` to pick a free one. You can also open a run file from the page. It is checked on this machine and is not stored. Press Ctrl-C to stop.

`examples/` holds the four samples as run files that you can copy and edit.

## Test

```sh
.venv/bin/python -m unittest discover -s tests -v
```

The tests of the page need Google Chrome and are skipped without it.

## Architecture and contracts

[docs/architecture.md](docs/architecture.md) describes the whole product, its modules and who builds them. [docs/benchmark.md](docs/benchmark.md) holds the grading rules and release gates.

[docs/contract.md](docs/contract.md) defines the run file, the result, every check and the rules that decide the verdict.
