"""Write the JSON Schema files that TypeScript and other languages use.

    python -m plotarmor.schema schemas           # write them
    python -m plotarmor.schema schemas --check   # fail if they are out of date

A schema refuses only what Python refuses. The other way round there are rules that a schema cannot
hold: schemas/README.md lists them, so the service checks every record again.
"""

from __future__ import annotations

import json
import sys
import types
from dataclasses import fields, is_dataclass
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal, Union, get_args, get_origin

from plotarmor import contract, schema
from plotarmor.contract import MAX_INT, NOT_BLANK, AtLeast, Match, MaxItems, MayBeBlank, Name
from plotarmor.schema.base import dict_hints, has_default

# File name -> record. These are the records that leave the process.
PUBLISHED: dict[str, type] = {
    "tool-definition": schema.ToolDef,
    "run-context": schema.RunContext,
    "event": schema.Event,
    "external-action": schema.ExternalAction,
    "action-record": schema.ActionRecord,
    "action-receipt": schema.ActionReceipt,
    "claim-receipt": schema.ClaimReceipt,
    "evidence-reference": schema.EvidenceRef,
    "economics": schema.OutcomeEconomics,
    "receipt-report": schema.ReceiptReport,
    "claim-report": schema.ClaimReport,
    "passport": schema.Passport,
    "assessment": schema.Assessment,
    "certificate": schema.Certificate,
    "signed-certificate": schema.UnverifiedCertificate,
    "revocation": schema.Revocation,
    "verification": schema.Verification,
    "drift": schema.DriftReport,
    "fault-plan": schema.FaultPlan,
    "scenario": schema.Scenario,
    "price-table": schema.PriceTable,
    "judge-input": schema.JudgeInput,
    "judge-output": schema.JudgeOutput,
    "run": contract.Run,
    "run-result": contract.RunResult,
}


MANUAL = frozenset({"compare-scenario.schema.json", "pull-request-result.schema.json"})


# The referee cites every field by its name, so in its records each key must be a name. An event also
# holds what cannot be cited.
_KEYS_ARE_NAMES = (contract.Run, contract.RunResult)


def json_schema(cls: type) -> dict[str, Any]:
    defs: dict[str, Any] = {}
    body = _record(cls, defs)
    if cls in _KEYS_ARE_NAMES:
        for record in (body, *defs.values()):
            for part in record["properties"].values():
                if "propertyNames" in part:
                    part["propertyNames"] = _of(Name, defs)
    out: dict[str, Any] = {"$schema": "https://json-schema.org/draft/2020-12/schema", "title": cls.__name__}
    out |= body
    if defs:
        out["$defs"] = dict(sorted(defs.items()))
    return out


def _record(cls: Any, defs: dict[str, Any]) -> dict[str, Any]:
    hints = dict_hints(cls)
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {f.name: _of(hints[f.name], defs) for f in fields(cls)},
        "required": [f.name for f in fields(cls) if not has_default(f)],
    }


def _of(hint: Any, defs: dict[str, Any]) -> dict[str, Any]:
    if hint is Any:
        return {}
    if hint is str:
        return {"type": "string", "pattern": NOT_BLANK}
    if hint is int:
        return {"type": "integer", "minimum": 0, "maximum": MAX_INT}
    if hint is float:
        return {"type": "number"}
    if hint is bool:
        return {"type": "boolean"}
    if isinstance(hint, type) and issubclass(hint, StrEnum):
        return {"enum": [item.value for item in hint]}
    if is_dataclass(hint):
        name = hint.__name__  # type: ignore[union-attr]
        if name not in defs:
            defs[name] = {}  # a record that contains itself refers to this
            defs[name] = _record(hint, defs)
        return {"$ref": f"#/$defs/{name}"}
    origin, args = get_origin(hint), get_args(hint)
    if origin is Annotated:
        return _annotated(args[0], args[1:], defs)
    if origin is Literal:
        return {"enum": list(args)}
    if origin in (Union, types.UnionType):
        options: list[dict[str, Any]] = [
            {"type": "null"} if a is types.NoneType else _of(a, defs) for a in args
        ]
        if sum("$ref" in option for option in options) > 1:  # `kind` tells them apart, so it must be there
            options = [option | {"required": ["kind"]} if "$ref" in option else option for option in options]
        return {"anyOf": options}
    if origin is tuple:
        return {"type": "array", "items": _of(args[0], defs)}
    if origin is dict:
        return {
            "type": "object",
            "propertyNames": _of(args[0], defs),
            "additionalProperties": _of(args[1], defs),
        }
    raise TypeError(f"{hint!r} has no JSON Schema")


def _annotated(hint: Any, rules: tuple[Any, ...], defs: dict[str, Any]) -> dict[str, Any]:
    out = _of(hint, defs)
    for rule in rules:
        if isinstance(rule, MayBeBlank):
            out.pop("pattern", None)
        elif isinstance(rule, Match):
            out["pattern"] = f"^(?:{rule.pattern})$"
        elif isinstance(rule, AtLeast):
            out["minItems" if out["type"] == "array" else "minimum"] = rule.least
        elif isinstance(rule, MaxItems):
            out["maxItems"] = rule.most
    return out


def files() -> dict[str, str]:
    return {
        f"{name}.schema.json": json.dumps(json_schema(cls), indent=2, ensure_ascii=False) + "\n"
        for name, cls in PUBLISHED.items()
    }


def main(argv: list[str]) -> int:
    paths = [arg for arg in argv if arg != "--check"]
    if len(paths) != 1:
        print("usage: python -m plotarmor.schema DIRECTORY [--check]", file=sys.stderr)
        return 2
    folder, wanted = Path(paths[0]), files()
    if "--check" not in argv:
        folder.mkdir(parents=True, exist_ok=True)
        for name, text in wanted.items():
            (folder / name).write_text(text, encoding="utf-8")
        return 0
    found = {path.name: path.read_text(encoding="utf-8") for path in folder.glob("*.schema.json") if path.name not in MANUAL}
    stale = sorted(name for name in wanted.keys() | found.keys() if wanted.get(name) != found.get(name))
    if stale:
        print(f"Out of date: {', '.join(stale)}. Run python -m plotarmor.schema {folder}", file=sys.stderr)
    return 1 if stale else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
