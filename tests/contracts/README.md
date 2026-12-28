# Contract fixtures

Shared by the Python and TypeScript tests. Synthetic data only.

- `valid/NAME.json` is an instance of `schemas/NAME.schema.json`. `event.json` is a list of events from three runs: one whole run, with a timeout after the write and a replay by the Shield; the same work started again, which is answered from the first run; and the start of an imported run, with a clipped value, a partly stored value and unknown times.
- `canonical.json` has the text form that every hash and signature is made of (RFC 8785): JSON text, its canonical form and the SHA-256 of that. `numbers` gives the bits of a 64-bit float and its text. `refused` has no canonical form.
- `signing.json` has signed certificates, changes to them, and the state that a reader must find. `python -m tests.signing_vectors` writes it.
- `invalid.json` lists changes that must be refused. Take the valid record (`item` picks one of a list), set each dotted path in `set`, and expect an error at `error_at`. `caught_by` is `schema` when the JSON Schema already refuses it, and `rules` when only `from_dict` does.

These files are also the compatibility test. A valid file of version 1 stays readable for as long as version 1 exists: add files or fields, and never change a value to make a test pass.
