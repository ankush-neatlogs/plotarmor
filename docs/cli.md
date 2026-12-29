# Command line

`plotarmor` has one command for each task. Some checks do not have a separate command. `plotarmor assess` runs ToolCert, ChaosBench, Stability and Receipts, and joins the claims in one report. Certificate verification runs inside `assess` and in the local HTTP API of `plotarmor show`. Drift has no CLI command. `plotarmor show` serves stored drift reports at `GET /v1/drift-reports`.

## Commands that work

The examples run from the repository root with `PYTHONPATH=src`. An installed `plotarmor` command takes the same arguments. Give `--dir` a new or empty directory. Each `assess` example below uses a new directory from `mktemp -d`.

```sh
PYTHONPATH=src python3 -m plotarmor --version                                             # 0
PYTHONPATH=src python3 -m plotarmor --help                                                # 0
PYTHONPATH=src python3 -m plotarmor samples                                               # 0
PYTHONPATH=src python3 -m plotarmor check --sample refund-recovered                       # 0: PASS
PYTHONPATH=src python3 -m plotarmor check --sample refund-duplicate                       # 1: BLOCK
PYTHONPATH=src python3 -m plotarmor check examples/refund-over-budget.json                # 0: WARN
PYTHONPATH=src python3 -m plotarmor check missing.json                                    # 2: error on stderr
PYTHONPATH=src python3 -m plotarmor toolcert --sandbox payments --tool create_refund      # 0: CERTIFIED
PYTHONPATH=src python3 -m plotarmor toolcert --sandbox broken-refund                      # 1: NOT CERTIFIED
PYTHONPATH=src python3 -m plotarmor toolcert --sandbox nothing                            # 2: error on stderr
PYTHONPATH=src python3 -m plotarmor assess --repeats 2 --guard --dir "$(mktemp -d)"         # 0: PASS
PYTHONPATH=src python3 -m plotarmor assess --repeats 2 --dir "$(mktemp -d)"                 # 1: BLOCK
```

For these commands, a usage error exits with code 2 and writes usage text and an error message to stderr. Other errors exit with code 2 and write a `plotarmor:` error message to stderr. The commands above write nothing to stdout on code 2. [contract.md](contract.md) has the full exit-code policy for `check`, `demo`, `toolcert` and `settle`. [assess.md](assess.md) has the result table for `assess`.

## Card coverage

Some card outcomes have a separate command. Other card outcomes show up in the `assess` report. The table separates the two cases.

| Card | Command | Status | Source positions | Focused tests |
|---|---|---|---|---|
| CLI-003 | `plotarmor toolcert` | Present | `src/plotarmor/cli/__init__.py:89`, `src/plotarmor/cli/__init__.py:216`, `src/plotarmor/cli/toolcert.py:28`, `src/plotarmor/cli/toolcert.py:72` | `tests/test_toolcert_command.py:75`, `tests/test_toolcert_command.py:142` |
| CLI-004 | none | Missing command; covered by `assess` areas Faults and Actions | `src/plotarmor/cli/assess.py:276`, `src/plotarmor/cli/assess.py:287`, `src/plotarmor/chaosbench/__init__.py:110` | `tests/test_assess.py:59`, `tests/test_assess.py:100`, `tests/test_build_evidence.py:417` |
| CLI-005 | none | Missing command; covered by `assess` area Repeats | `src/plotarmor/cli/assess.py:281`, `src/plotarmor/stability/__init__.py:104` | `tests/test_assess.py:59`, `tests/test_build_evidence.py:417` |
| CLI-006 | none | Missing command; covered by `assess` area Claims | `src/plotarmor/cli/assess.py:130`, `src/plotarmor/cli/assess.py:280`, `src/plotarmor/receipts/report.py:30` | `tests/test_assess.py:59`, `tests/test_receipts_report.py:60`, `tests/test_receipts_check.py:38` |
| CLI-008 | none | Missing command; `assess` checks a signed certificate and `show` exposes verification | `src/plotarmor/cli/assess.py:447`, `src/plotarmor/cli/assess.py:477`, `src/plotarmor/cli/show.py:57`, `src/plotarmor/cli/show.py:101`, `src/plotarmor/certificate/sign.py:95` | `tests/test_assess.py:75`, `tests/test_assess.py:274`, `tests/test_assess.py:304`, `tests/test_certificate.py:360` |
| CLI-009 | none | Missing command; Python API and `plotarmor show` route `GET /v1/drift-reports` | `src/plotarmor/drift/compare.py:38`, `src/plotarmor/drift/alerts.py:50`, `src/plotarmor/cli/show.py:41`, `src/plotarmor/cli/show.py:74` | `tests/test_drift.py:69`, `tests/test_drift.py:374` |
| CLI-011 | `check`, `toolcert`, `assess` | Present | `src/plotarmor/cli/__init__.py:64`, `src/plotarmor/cli/__init__.py:95`, `src/plotarmor/cli/__init__.py:134`, `src/plotarmor/cli/__init__.py:179`, `src/plotarmor/cli/assess.py:503`, `src/plotarmor/cli/toolcert.py:72` | `tests/test_cli.py:92`, `tests/test_cli.py:100`, `tests/test_cli.py:136`, `tests/test_assess.py:359`, `tests/test_assess.py:377`, `tests/test_toolcert_command.py:76`, `tests/test_toolcert_command.py:96` |

## Verification record

- `PYTHONPATH=src python3 -m plotarmor --version` exits 0 and prints `plotarmor 0.1.0`.
- `PYTHONPATH=src python3 -m plotarmor --help` exits 0. The command list has no separate `chaosbench`, `stability`, `receipts`, `verify` or `drift` entry.
- `PYTHONPATH=src python3 -m plotarmor toolcert --sandbox payments --tool create_refund` exits 0 with `CERTIFIED`.
- `PYTHONPATH=src python3 -m plotarmor toolcert --sandbox broken-refund` exits 1 with `NOT CERTIFIED`.
- `PYTHONPATH=src python3 -m plotarmor toolcert --sandbox nothing` exits 2 with an error message on stderr and empty stdout.
- `PYTHONPATH=src python3 -m plotarmor check --sample refund-recovered` exits 0 with `PASS`.
- `PYTHONPATH=src python3 -m plotarmor check --sample refund-duplicate` exits 1 with `BLOCK`.
- `PYTHONPATH=src python3 -m plotarmor check examples/refund-over-budget.json` exits 0 with `WARN`.
- `PYTHONPATH=src python3 -m plotarmor check missing.json` exits 2 with an error message on stderr and empty stdout.
- `PYTHONPATH=src python3 -m plotarmor check` exits 2 with empty stdout and writes usage text and an error message to stderr.
- `PYTHONPATH=src python3 -m plotarmor assess --repeats 2 --guard --dir DIR` exits 0 when DIR is new or empty. Its six areas are Tools, Faults, Actions, Claims, Repeats and Cost.
- `PYTHONPATH=src python3 -m plotarmor assess --repeats 2 --dir DIR` exits 1 with `BLOCK` when DIR is new or empty.
- `PYTHONPATH=src python3 -m plotarmor assess --repeats 2 --dir DIR` on the used directory exits 2 with an error message on stderr and empty stdout.
- `Shown('/nonexistent').answer('GET', '/v1/drift-reports', {})` returns an empty page.
- A signed certificate check needs the `sign` extra, which installs `cryptography`: `uv pip install -e '.[sign]'`. With that extra, `PYTHONPATH=src python3 -m plotarmor assess --guard --key FILE --dir DIR` signs the certificate. The signed path has focused tests at `tests/test_assess.py:75` and `tests/test_drift.py:374`.
- `tests.test_drift` and `tests.test_assess.CommandTest` also need the `sign` extra. With it, `PYTHONPATH=src python3 -m unittest tests.test_drift tests.test_assess.CommandTest` passes all 34 tests. The drift test cases start at `tests/test_drift.py:69` and `tests/test_drift.py:374`.
