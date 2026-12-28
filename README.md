# PlotArmor

PlotArmor checks a recorded AI agent run and returns PASS, WARN or BLOCK with the evidence behind it. This is the minimal local version. It uses only the Python standard library, makes no network calls, and ships with synthetic data only.

## Install

```sh
uv venv
uv pip install -e .
```

Python 3.11 or later is required.

## Test

```sh
.venv/bin/python -m unittest discover -s tests -v
```

## Contract

[docs/contract.md](docs/contract.md) defines the run file, the result, every check and the rules that decide the verdict.
