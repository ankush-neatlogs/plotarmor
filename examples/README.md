# Examples

`own_agent/studio.py` is an agent with tools of its own, to copy for `plotarmor assess`. `langgraph/`, `openai_agents/` and `anthropic/` show the frameworks.

## Example runs

The JSON files are generated from `src/plotarmor/fixtures/`. All data is synthetic. Do not edit them by hand. To write them again, run this from the repository root:

```sh
.venv/bin/python -m plotarmor.fixtures
```

`tests/test_refund_fixture.py` fails if a file differs from what the code produces.
