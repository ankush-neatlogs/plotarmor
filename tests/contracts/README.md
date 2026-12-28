# Contract fixtures

Shared by the Python and TypeScript tests. Synthetic data only.

- `valid/NAME.json` is an instance of `schemas/NAME.schema.json`. `event.json` is a list: one whole run, with a timeout after the write and a replay by the Shield.
- `invalid.json` lists changes that must be refused. Take the valid record (`item` picks one of a list), set each dotted path in `set`, and expect an error at `error_at`. `caught_by` is `schema` when the JSON Schema already refuses it, and `rules` when only `from_dict` does.

These files are also the compatibility test. A valid file of version 1 stays readable for as long as version 1 exists: add files or fields, and never change a value to make a test pass.
