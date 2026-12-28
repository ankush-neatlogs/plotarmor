"""Tool cases for the frozen quality measurement set.

This module builds plain Python tools and their declared contracts.  The
ToolCert adapter is imported lazily so the independent self-check can exercise
the tools without loading ToolCert.
"""

from __future__ import annotations

import asyncio
import copy
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from plotarmor.faults import RateLimitError
from plotarmor.interfaces import ToolError

TRIGGER_MISSING = "missing-ref-7f"
TRIGGER_VERBOSE = "verbose-7f"


@dataclass(frozen=True)
class Field:
    name: str
    kind: str
    required: bool = True
    default: Any = None
    minimum: int | None = None
    maximum: int | None = None
    enum: tuple[Any, ...] | None = None
    role: str = "content"


@dataclass(frozen=True)
class CaseSpec:
    name: str
    domain: str
    kind: str
    declared: str
    style: str
    op: str
    collection: str
    id_field: str
    id_prefix: str
    fields: tuple[Field, ...] = ()
    defect: str | None = None
    expected_check: str | None = None
    expected_miss: bool = False
    summary: str = ""
    side_effect: str = "write"
    idempotency: str = "none"
    key_argument: str = "idempotency_key"
    timeout_ms: int = 500
    repair_timeout_ms: int | None = None
    permissions: tuple[str, ...] = ()
    policy_permissions: tuple[str, ...] = ()
    auth: bool = False
    rate_limit: bool = False
    key_lasts_ms: int | None = None
    key_capacity: int = 0
    trigger_field: str = ""
    trigger_text: str = TRIGGER_VERBOSE
    trigger_content_field: str = ""
    trigger_content_value: int = 0
    wrong_field: str = ""
    missing_field: str = ""
    sleep_ms: int = 0
    slow_ms: int = 0
    owner_field: str = ""
    owner_values: tuple[str, ...] = ()
    page_size: int = 2
    found_wrapper: bool = False
    answer_errors: bool = False

    @property
    def keyed(self) -> bool:
        return self.idempotency == "key"


@dataclass
class Runtime:
    collection: str
    id_field: str
    records: list[dict[str, Any]]
    prefix: str
    lock: threading.RLock = field(default_factory=threading.RLock)
    keys: OrderedDict[str, str] = field(default_factory=OrderedDict)
    next_num: int = 1
    audit_num: int = 1
    clock_ms: int = 0


@dataclass
class RawCase:
    spec: CaseSpec
    function: Callable[..., Any]
    declaration: dict[str, Any]
    test_settings: dict[str, Any]
    read_back: Callable[[Mapping[str, Any]], Any] | None


def field_value(spec_field: Field, index: int) -> Any:
    if spec_field.enum:
        return spec_field.enum[min(index, len(spec_field.enum) - 1)]
    if spec_field.kind == "int":
        low = spec_field.minimum if spec_field.minimum is not None else 0
        high = spec_field.maximum if spec_field.maximum is not None else low + 100
        step = min(10, high - low)
        return low + (index % 2) * step
    if spec_field.kind == "bool":
        return bool(index % 2)
    if spec_field.kind == "strlist":
        return [f"item-{index + 1}-a", f"item-{index + 1}-b"]
    names = {
        "email": f"user{index + 1}@example.test",
        "to": f"user{index + 1}@example.test",
        "path": f"docs/file-{index + 1}.txt",
        "start": f"2026-01-0{index + 1}T10:00:00Z",
        "end": f"2026-01-0{index + 1}T10:30:00Z",
        "subject": f"Subject {index + 1}",
        "body": f"Body {index + 1}",
        "name": f"Name {index + 1}",
        "content": f"Content {index + 1}",
        "display_name": f"Display {index + 1}",
        "calendar_id": f"cal-{index + 1}",
        "request_id": f"req-{index + 1}",
        "order_id": f"order-{index + 1}",
        "row_id": f"row-{index + 1}",
        "metric_name": f"metric-{index + 1}",
        "sku": f"sku-{index + 1}",
        "title": f"Title {index + 1}",
        "team": f"team-{index + 1}",
        "reference": f"ref-{index + 1}",
        "note": f"note-{index + 1}",
        "cc": f"cc{index + 1}@example.test",
        "detail": f"detail-{index + 1}",
    }
    return names.get(spec_field.name, f"{spec_field.name}-{index + 1}")


def _type_schema(kind: str) -> dict[str, Any]:
    if kind == "str":
        return {"type": "string"}
    if kind == "int":
        return {"type": "integer"}
    if kind == "bool":
        return {"type": "boolean"}
    if kind == "strlist":
        return {"type": "array", "items": {"type": "string"}}
    raise ValueError(f"unknown field kind {kind}")


def field_schema(spec_field: Field, *, full: bool) -> dict[str, Any]:
    schema = _type_schema(spec_field.kind)
    if full:
        if spec_field.enum is not None:
            schema["enum"] = list(spec_field.enum)
        if spec_field.minimum is not None:
            schema["minimum"] = spec_field.minimum
        if spec_field.maximum is not None:
            schema["maximum"] = spec_field.maximum
    return schema


def input_schema(fields: tuple[Field, ...] | list[Field], *, full: bool) -> dict[str, Any]:
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {f.name: field_schema(f, full=full) for f in fields},
        "required": [f.name for f in fields if f.required],
    }
    if full:
        schema["additionalProperties"] = False
    return schema


def _matches(prop: dict[str, Any], value: Any) -> bool:
    if "anyOf" in prop:
        return any(_matches(part, value) for part in prop["anyOf"])
    kind = prop.get("type")
    if kind == "object":
        if not isinstance(value, dict):
            return False
        props = prop.get("properties", {})
        if prop.get("additionalProperties") is False:
            if any(key not in props for key in value):
                return False
        for name, sub in props.items():
            if name in value and not _matches(sub, value[name]):
                return False
        for name in prop.get("required", []):
            if name not in value:
                return False
        return True
    if kind == "array":
        if not isinstance(value, list):
            return False
        items = prop.get("items")
        return True if items is None else all(_matches(items, item) for item in value)
    if kind == "string":
        if not isinstance(value, str):
            return False
    elif kind == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            return False
    elif kind == "number":
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
    elif kind == "boolean":
        if not isinstance(value, bool):
            return False
    elif kind == "null":
        if value is not None:
            return False
    if "enum" in prop and value not in prop["enum"]:
        return False
    if "minimum" in prop and isinstance(value, (int, float)) and value < prop["minimum"]:
        return False
    if "maximum" in prop and isinstance(value, (int, float)) and value > prop["maximum"]:
        return False
    return True


def validate_args(
    fields: tuple[Field, ...] | list[Field],
    schema: dict[str, Any],
    values: Mapping[str, Any],
    extra: Mapping[str, Any],
    *,
    skip_fields: tuple[str, ...] = (),
) -> dict[str, Any]:
    props = schema.get("properties", {})
    if extra and schema.get("additionalProperties") is False:
        raise ToolError("bad_input", f"Unknown field {sorted(extra)[0]}.")
    by_name = {f.name: f for f in fields}
    out: dict[str, Any] = {}
    for name, prop in props.items():
        f = by_name.get(name)
        present = name in values
        value = values.get(name)
        if value is None and f is not None and not f.required:
            value = copy.deepcopy(f.default)
            present = True
        if not present or value is None:
            if f is not None and f.required:
                raise ToolError("bad_input", f"{name} is required.")
            continue
        if name not in skip_fields and not _matches(prop, value):
            raise ToolError("bad_input", f"{name} has an invalid value.")
        out[name] = value
    return out


def _type_hint(f: Field) -> str:
    if f.kind == "str":
        return "str"
    if f.kind == "int":
        return "int"
    if f.kind == "bool":
        return "bool"
    if f.kind == "strlist":
        return "list[str] | None"
    return "Any"


def _default_repr(f: Field) -> str:
    if f.kind == "strlist":
        return "None"
    if f.kind == "str":
        default = f.default if f.default is not None else ""
        return repr(default)
    if f.kind == "int":
        default = f.default if f.default is not None else 0
        return repr(default)
    if f.kind == "bool":
        return repr(bool(f.default))
    return "None"


def make_callable(
    spec: CaseSpec,
    fields: tuple[Field, ...],
    handler: Callable[[dict[str, Any], dict[str, Any]], Any],
) -> Callable[..., Any]:
    params: list[str] = []
    pairs: list[str] = []
    for f in fields:
        if f.required:
            params.append(f"{f.name}: {_type_hint(f)}")
        else:
            params.append(f"{f.name}: {_type_hint(f)} = {_default_repr(f)}")
        pairs.append(f"{f.name!r}: {f.name}")
    params_sig = ", ".join(params)
    dict_expr = "{" + ", ".join(pairs) + "}"
    namespace: dict[str, Any] = {
        "__handler__": handler,
        "__asyncio__": asyncio,
        "Any": Any,
    }
    if spec.style == "function":
        source = (
            f"def {spec.name}({params_sig}, **extra: Any) -> dict:\n"
            f"    return __handler__({dict_expr}, extra)\n"
        )
        exec(source, namespace)
        return namespace[spec.name]
    if spec.style == "async":
        source = (
            f"async def {spec.name}({params_sig}, **extra: Any) -> dict:\n"
            f"    await __asyncio__.sleep(0)\n"
            f"    return __handler__({dict_expr}, extra)\n"
        )
        exec(source, namespace)
        return namespace[spec.name]
    class_name = "".join(part.capitalize() for part in spec.name.split("_")) + "Tool"
    if spec.style == "class":
        source = (
            f"class {class_name}:\n"
            f"    def __init__(self, handler):\n"
            f"        self._handler = handler\n"
            f"    def execute(self, {params_sig}, **extra: Any) -> dict:\n"
            f"        return self._handler({dict_expr}, extra)\n"
        )
        exec(source, namespace)
        return namespace[class_name](handler).execute
    if spec.style == "callable":
        source = (
            f"class {class_name}:\n"
            f"    def __init__(self, handler):\n"
            f"        self._handler = handler\n"
            f"    def __call__(self, {params_sig}, **extra: Any) -> dict:\n"
            f"        return self._handler({dict_expr}, extra)\n"
        )
        exec(source, namespace)
        return namespace[class_name](handler)
    raise ValueError(f"unknown style {spec.style}")


def _record_fields(spec: CaseSpec) -> tuple[Field, ...]:
    return tuple(f for f in spec.fields if f.role in ("identity", "content", "meta"))


def _identity_fields(spec: CaseSpec) -> tuple[Field, ...]:
    return tuple(f for f in spec.fields if f.role == "identity")


def _content_fields(spec: CaseSpec) -> tuple[Field, ...]:
    return tuple(f for f in spec.fields if f.role in ("content", "meta"))


def _input_fields(spec: CaseSpec) -> tuple[Field, ...]:
    extra: list[Field] = []
    if spec.op == "lookup":
        core: list[Field] = [Field(spec.id_field, "str", role="identity")]
    elif spec.op == "paged":
        core = list(spec.fields)
    elif spec.op == "list":
        core = list(spec.fields)
    else:
        core = list(_record_fields(spec))
    if spec.keyed:
        extra.append(Field(spec.key_argument, "str", required=False, default="", role="key"))
    if spec.trigger_field:
        extra.append(Field(spec.trigger_field, "str", required=False, default="", role="trigger"))
    if spec.auth:
        extra.append(Field("credential", "str", required=False, default="", role="auth"))
    if spec.rate_limit:
        extra.append(Field("client_id", "str", required=False, default="", role="rate"))
    return tuple(core + extra)


def _output_schema(spec: CaseSpec, *, found_wrapper: bool = False) -> dict[str, Any]:
    if spec.op in ("list", "paged"):
        item_schema = {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "label": {"type": "string"},
                "value": {"type": "integer"},
            },
            "required": ["id", "label", "value"],
            "additionalProperties": False,
        }
        if spec.op == "list":
            return {
                "type": "object",
                "properties": {"items": {"type": "array", "items": item_schema}},
                "required": ["items"],
                "additionalProperties": False,
            }
        return {
            "type": "object",
            "properties": {
                "items": {"type": "array", "items": item_schema},
                "next_cursor": {"anyOf": [{"type": "string"}, {"type": "null"}]},
            },
            "required": ["items", "next_cursor"],
            "additionalProperties": False,
        }
    props: dict[str, Any] = {}
    if found_wrapper:
        props["found"] = {"type": "boolean"}
        props["error"] = {"type": "string"}
        props[spec.id_field] = {"type": "string"}
        for f in _record_fields(spec):
            props[f.name] = field_schema(f, full=True)
        return {
            "type": "object",
            "properties": props,
            "required": ["found"],
            "additionalProperties": False,
        }
    props[spec.id_field] = {"type": "string"}
    for f in _record_fields(spec):
        props[f.name] = field_schema(f, full=True)
    return {
        "type": "object",
        "properties": props,
        "required": [spec.id_field, *[f.name for f in _record_fields(spec)]],
        "additionalProperties": False,
    }


def _wrong_type_value(value: Any) -> Any:
    if isinstance(value, bool):
        return "yes"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        return 42
    if isinstance(value, list):
        return "not-a-list"
    return "wrong-type"


def _wrong_value(value: Any) -> Any:
    if isinstance(value, bool):
        return not value
    if isinstance(value, int):
        return value + 1
    if isinstance(value, str):
        return value + "-wrong"
    if isinstance(value, list):
        return []
    return "wrong"


def _seed_records(spec: CaseSpec, count: int) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    if spec.op in ("list", "paged"):
        values = spec.owner_values or ("a",)
        for owner in values:
            if spec.op == "list" and owner != values[0]:
                continue
            for n in range(1, 6 if spec.op == "paged" else 3):
                row_id = f"{spec.id_prefix}-{owner}-{n}"
                record = {
                    "id": row_id,
                    spec.id_field: row_id,
                    spec.owner_field: owner,
                    "label": f"{owner} item {n}",
                    "value": n * 10,
                }
                records.append(record)
        return records
    for i in range(count):
        record: dict[str, Any] = {spec.id_field: f"{spec.id_prefix}-{i + 1}"}
        for f in _record_fields(spec):
            record[f.name] = field_value(f, i)
        records.append(record)
    return records


def _state_callable(spec: CaseSpec, rt: Runtime) -> Callable[[], dict[str, Any]]:
    def state() -> dict[str, Any]:
        with rt.lock:
            rows = []
            for record in sorted(rt.records, key=lambda item: str(item.get(spec.id_field, item.get("id", "")))):
                row = copy.deepcopy(record)
                row.setdefault("id", row.get(spec.id_field))
                rows.append(row)
            return {spec.collection: rows}

    return state


def _read_back(spec: CaseSpec, rt: Runtime) -> Callable[[Mapping[str, Any]], Any]:
    identity_names = [f.name for f in _identity_fields(spec)]
    if spec.op == "create" and not identity_names:
        identity_names = [spec.id_field]

    def find(identity: Mapping[str, Any]) -> list[dict[str, Any]]:
        with rt.lock:
            found = []
            for record in rt.records:
                if all(record.get(name) == identity.get(name) for name in identity_names):
                    found.append(copy.deepcopy(record))
            return found

    return find


def _example_args(spec: CaseSpec, fields: tuple[Field, ...], index: int) -> dict[str, Any]:
    args: dict[str, Any] = {}
    for f in fields:
        if f.role in ("key", "trigger", "auth", "rate"):
            continue
        if f.name == "cursor":
            continue
        if spec.op == "lookup" and f.name == spec.id_field:
            args[f.name] = _seed_records(spec, 2)[index][spec.id_field]
        else:
            args[f.name] = field_value(f, index)
    return args


def _bad_input_args(spec: CaseSpec, base: dict[str, Any]) -> dict[str, Any]:
    if spec.defect == "accept_wrong_type" and spec.trigger_field:
        return {**base, spec.trigger_field: 123}
    for f in _input_fields(spec):
        if f.role in ("key", "trigger", "auth", "rate") or not f.required:
            continue
        args = dict(base)
        if f.kind == "str":
            args[f.name] = 123
        elif f.kind == "int":
            args[f.name] = "not-a-number"
        elif f.kind == "bool":
            args[f.name] = "not-a-bool"
        elif f.kind == "strlist":
            args[f.name] = 123
        return args
    return {**base, (spec.trigger_field or "detail"): 123}


def _failures(spec: CaseSpec, fields: tuple[Field, ...], example0: dict[str, Any], errors: Mapping[str, str]) -> dict[str, dict[str, Any]]:
    failures: dict[str, dict[str, Any]] = {}
    for code in errors:
        if code == "bad_input":
            failures[code] = _bad_input_args(spec, example0)
        elif code == "not_found":
            if spec.op == "lookup":
                failures[code] = {spec.id_field: "missing-000"}
            else:
                failures[code] = {**example0, spec.trigger_field: TRIGGER_MISSING}
        elif code == "bad_cursor":
            failures[code] = {**example0, "cursor": "missing-cursor-token"}
        elif code == "auth_missing":
            failures[code] = {**example0, "credential": "missing"}
        elif code == "auth_wrong":
            failures[code] = {**example0, "credential": "wrong"}
        elif code == "auth_expired":
            failures[code] = {**example0, "credential": "expired"}
        elif code == "no_permission":
            failures[code] = {**example0, "credential": "guest"}
        elif code == "rate_limit":
            failures[code] = {**example0, "client_id": "busy"}
        else:
            raise ValueError(f"no failure sample for {code}")
    return failures


def _handler_for(
    spec: CaseSpec,
    rt: Runtime,
    defect: str | None,
    input_fields: tuple[Field, ...],
    full_schema: dict[str, Any],
    short_schema: dict[str, Any],
) -> Callable[[dict[str, Any], dict[str, Any]], Any]:
    record_fields = _record_fields(spec)
    identity_names = [f.name for f in _identity_fields(spec)]
    content_names = [f.name for f in _content_fields(spec)]
    skip_fields = (spec.id_field,) if defect == "accept_wrong_type" and spec.op == "lookup" else ()
    seed_first = _seed_records(spec, 2)[0][spec.id_field] if spec.op == "lookup" else ""

    def validate(values: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
        schema = full_schema if spec.declared == "full" else short_schema
        return validate_args(input_fields, schema, values, extra, skip_fields=skip_fields)

    def rabbit_hole(args: dict[str, Any]) -> None:
        if spec.auth:
            credential = args.get("credential", "")
            if credential == "missing":
                raise ToolError("auth_missing", "The credential is missing.")
            if credential == "wrong":
                raise ToolError("auth_wrong", "The credential is wrong.")
            if credential == "expired":
                raise ToolError("auth_expired", "The credential has expired.")
            if credential == "guest":
                raise ToolError("no_permission", "The credential has no permission.")
        if spec.rate_limit and args.get("client_id") == "busy":
            raise RateLimitError(50)
        trigger_value = args.get(spec.trigger_field, "") if spec.trigger_field else ""
        if trigger_value == TRIGGER_MISSING:
            if defect == "partial_write" and spec.op == "create":
                partial_id = f"{spec.id_prefix}-{rt.next_num}"
                rt.next_num += 1
                partial = {spec.id_field: partial_id}
                for f in record_fields:
                    partial[f.name] = field_value(f, 0)
                if spec.keyed:
                    partial.pop(spec.key_argument, None)
                rt.records.append(partial)
            raise ToolError("not_found", "The referenced record does not exist.")

    def create_op(args: dict[str, Any]) -> dict[str, Any]:
        if defect == "success_as_error" and spec.op == "create":
            second = _example_args(spec, record_fields, 1)
            if all(args.get(name) == second.get(name) for name in identity_names):
                raise ToolError("not_found", "The record was not found.")
        key = args.get(spec.key_argument, "") if spec.keyed else ""
        if spec.keyed and key:
            if key in rt.keys:
                record_id = rt.keys[key]
                existing = next((r for r in rt.records if r.get(spec.id_field) == record_id), None)
                if existing is not None:
                    return copy.deepcopy(existing)
        if spec.idempotency == "natural" and defect != "natural_but_new":
            existing = next(
                (
                    r
                    for r in rt.records
                    if all(r.get(name) == args.get(name) for name in identity_names)
                ),
                None,
            )
            if existing is not None:
                for name in content_names:
                    existing[name] = args.get(name)
                return copy.deepcopy(existing)
        record_id = f"{spec.id_prefix}-{rt.next_num}"
        rt.next_num += 1
        record: dict[str, Any] = {spec.id_field: record_id}
        for f in record_fields:
            record[f.name] = copy.deepcopy(args.get(f.name, f.default))
        result = copy.deepcopy(record)
        stored = copy.deepcopy(record)
        if defect == "wrong_record_always":
            stored[spec.wrong_field] = _wrong_value(stored[spec.wrong_field])
        elif defect == "wrong_record_if":
            if spec.trigger_content_field and args.get(spec.trigger_content_field) == spec.trigger_content_value:
                stored[spec.wrong_field] = _wrong_value(stored[spec.wrong_field])
        elif defect == "missing_field_always":
            stored.pop(spec.missing_field, None)
            result.pop(spec.missing_field, None)
        elif defect == "additional_field_always":
            result["unexpected_field"] = "extra"
            stored["unexpected_field"] = "extra"
        elif defect == "additional_field_if":
            if spec.trigger_content_field and args.get(spec.trigger_content_field) == spec.trigger_content_value:
                result["unexpected_field"] = "extra"
                stored["unexpected_field"] = "extra"
        rt.records.append(stored)
        if spec.keyed and key:
            rt.keys[key] = record_id
            if defect == "retry_key_capacity" and spec.key_capacity > 0:
                while len(rt.keys) > spec.key_capacity:
                    rt.keys.popitem(last=False)
        return result

    def lookup_op(args: dict[str, Any]) -> dict[str, Any]:
        if defect == "accept_wrong_type":
            value = args.get(spec.id_field)
            if not isinstance(value, str):
                args[spec.id_field] = seed_first
        rec_id = args.get(spec.id_field)
        found = next((r for r in rt.records if r.get(spec.id_field) == rec_id), None)
        if found is None:
            if defect == "errors_as_success" or spec.answer_errors:
                return {"found": False, "error": "not_found"}
            raise ToolError("not_found", "The record was not found.")
        result = copy.deepcopy(found)
        record_index = rt.records.index(found)
        if defect == "success_as_error":
            second = _seed_records(spec, 2)[1][spec.id_field]
            if rec_id == second:
                raise ToolError("not_found", "The record was not found.")
        if defect == "wrong_type_output":
            result[spec.wrong_field] = _wrong_type_value(result[spec.wrong_field])
        elif defect == "changing_type":
            if record_index % 2 == 1:
                result[spec.wrong_field] = _wrong_type_value(result[spec.wrong_field])
        elif defect == "missing_field_always":
            result.pop(spec.missing_field, None)
        elif defect == "missing_field_if":
            if args.get(spec.trigger_field, "") == spec.trigger_text:
                result.pop(spec.missing_field, None)
        elif defect == "additional_field_always":
            result["unexpected_field"] = "extra"
        elif defect == "additional_field_if":
            if args.get(spec.trigger_field, "") == spec.trigger_text:
                result["unexpected_field"] = "extra"
        elif defect == "write_in_read":
            audit: dict[str, Any] = {spec.id_field: f"{spec.id_prefix}-audit-{rt.audit_num}"}
            rt.audit_num += 1
            for f in record_fields:
                audit[f.name] = field_value(f, 0)
            rt.records.append(audit)
        if spec.found_wrapper:
            return {"found": True, **result}
        return result

    def list_op(args: dict[str, Any]) -> dict[str, Any]:
        owner = args.get(spec.owner_field)
        items = [
            {"id": r["id"], "label": r["label"], "value": r["value"]}
            for r in sorted(rt.records, key=lambda r: str(r.get("id", "")))
            if r.get(spec.owner_field) == owner
        ]
        return {"items": items}

    def paged_op(args: dict[str, Any]) -> dict[str, Any]:
        owner = args.get(spec.owner_field)
        cursor = args.get("cursor", "")
        records = [
            r
            for r in sorted(rt.records, key=lambda r: str(r.get(spec.id_field, r.get("id", ""))))
            if r.get(spec.owner_field) == owner
        ]
        starts = {"": 0, "p2": spec.page_size, "p3": spec.page_size * 2}
        if cursor not in starts:
            raise ToolError("bad_cursor", "The cursor is not valid.")
        start = starts[cursor]
        end = start + spec.page_size
        page = records[start:end]
        if defect == "pages_duplicate" and cursor == "p2" and records:
            page = [records[spec.page_size - 1], *page]
        elif defect == "pages_skip" and cursor == "p2":
            page = records[start + 1 : end + 1]
        elif defect == "pages_miss_second_owner":
            second_owner = spec.owner_values[1] if len(spec.owner_values) > 1 else None
            if owner == second_owner:
                page = records[start + 1 : end + 1]
        items = [{"id": r["id"], "label": r["label"], "value": r["value"]} for r in page]
        next_cursor = None
        if end < len(records) and cursor in ("", "p2"):
            next_cursor = "p2" if cursor == "" else "p3"
        if defect == "pages_miss_second_owner":
            second_owner = spec.owner_values[1] if len(spec.owner_values) > 1 else None
            if owner == second_owner and cursor == "":
                next_cursor = "p2"
            elif owner == second_owner and cursor == "p2":
                next_cursor = "p3"
        return {"items": items, "next_cursor": next_cursor}

    def handler(values: dict[str, Any], extra: dict[str, Any]) -> Any:
        with rt.lock:
            args = validate(values, extra)
            if spec.sleep_ms:
                time.sleep(spec.sleep_ms / 1000)
            rabbit_hole(args)
            if spec.op == "create":
                return create_op(args)
            if spec.op == "lookup":
                return lookup_op(args)
            if spec.op == "list":
                return list_op(args)
            if spec.op == "paged":
                return paged_op(args)
            raise ValueError(f"unknown op {spec.op}")

    handler.raw_validate = validate  # type: ignore[attr-defined]
    return handler


def _make_hook_raiser(code: str, style: str) -> Callable[..., Any]:
    def raise_error(**kwargs: Any) -> Any:
        raise ToolError(code, f"The call failed with {code}.")

    if style == "async":

        async def raise_async(**kwargs: Any) -> Any:
            raise ToolError(code, f"The call failed with {code}.")

        return raise_async
    return raise_error


def _make_hook_success(handler: Callable[[dict[str, Any], dict[str, Any]], Any], style: str) -> Callable[..., Any]:
    def succeed(**kwargs: Any) -> Any:
        return handler(dict(kwargs), {})

    if style == "async":

        async def succeed_async(**kwargs: Any) -> Any:
            return handler(dict(kwargs), {})

        return succeed_async
    return succeed


def _make_slow_hook(spec: CaseSpec, handler: Callable[[dict[str, Any], dict[str, Any]], Any]) -> Callable[..., Any]:
    delay = max(spec.slow_ms, spec.sleep_ms) / 1000
    if spec.style == "async":

        async def slow_async(**kwargs: Any) -> Any:
            await asyncio.sleep(delay)
            return handler(dict(kwargs), {})

        return slow_async

    def slow(**kwargs: Any) -> Any:
        time.sleep(delay)
        return handler(dict(kwargs), {})

    return slow


def _make_rate_hook(style: str) -> Callable[..., Any]:
    def limited(**kwargs: Any) -> Any:
        raise RateLimitError(50)

    if style == "async":

        async def limited_async(**kwargs: Any) -> Any:
            raise RateLimitError(50)

        return limited_async
    return limited


def build_raw(name: str, *, repaired: bool = False) -> RawCase:
    spec = CASES[name]
    defect = None if repaired or spec.kind == "good" else spec.defect
    if repaired and spec.repair_timeout_ms is not None:
        timeout_ms = spec.repair_timeout_ms
    else:
        timeout_ms = spec.timeout_ms
    rt = Runtime(spec.collection, spec.id_field, [], spec.id_prefix)
    if spec.op in ("lookup", "list", "paged"):
        rt.records = _seed_records(spec, 2)
    input_fields = _input_fields(spec)
    full_schema = input_schema(input_fields, full=True)
    short_schema = input_schema(input_fields, full=False)
    handler = _handler_for(spec, rt, defect, input_fields, full_schema, short_schema)
    function = make_callable(spec, input_fields, handler)
    record_fields = _record_fields(spec)
    identity_names = tuple(f.name for f in _identity_fields(spec))
    content_names = tuple(f.name for f in _content_fields(spec))
    if spec.op == "create" and not identity_names:
        identity_names = (spec.id_field,)
    errors: dict[str, str] = {"bad_input": "no_effect"}
    if spec.op == "lookup":
        if not spec.found_wrapper or defect == "errors_as_success" or spec.kind == "broken":
            errors["not_found"] = "no_effect"
    if spec.op == "paged":
        errors["bad_cursor"] = "no_effect"
    if spec.op == "create" and (spec.trigger_field or spec.defect == "success_as_error"):
        errors["not_found"] = "no_effect"
    if spec.auth:
        errors.update(
            {
                "auth_missing": "no_effect",
                "auth_wrong": "no_effect",
                "auth_expired": "no_effect",
                "no_permission": "no_effect",
            }
        )
    if spec.rate_limit:
        errors["rate_limit"] = "no_effect"
    effective_side_effect = "read" if spec.op in ("lookup", "list", "paged") else spec.side_effect
    if spec.declared == "short":
        declaration: dict[str, Any] = {
            "name": spec.name,
            "side_effect": effective_side_effect,
            "errors": errors,
        }
    else:
        not_applicable: dict[str, str] = {}
        if not spec.auth:
            not_applicable["auth"] = "It has no login."
        if spec.op != "paged":
            not_applicable["pagination"] = "It lists no pages."
        if not spec.rate_limit:
            not_applicable["rate_limits"] = "It has no rate limit."
        effective_permissions = (
            spec.policy_permissions
            if spec.defect == "permissions_extra" and repaired
            else spec.permissions
        )
        declaration = {
            "name": spec.name,
            "version": "1",
            "input_schema": full_schema,
            "output_schema": _output_schema(spec, found_wrapper=spec.found_wrapper),
            "side_effect": spec.side_effect,
            "timeout_ms": timeout_ms,
            "permissions": effective_permissions,
            "errors": errors,
            "not_applicable": not_applicable,
        }
        if spec.op in ("lookup", "list", "paged"):
            declaration["side_effect"] = "read"
            declaration["permissions"] = effective_permissions
        else:
            declaration["identity_fields"] = identity_names
            declaration["content_fields"] = content_names
            declaration["idempotency"] = spec.idempotency
            declaration["effect_id_field"] = spec.id_field
            declaration["read_back"] = _read_back(spec, rt)
            declaration["settle_ms"] = 0
            if spec.keyed:
                declaration["key_argument"] = spec.key_argument
        if spec.op == "paged":
            declaration["pagination"] = {
                "cursor_argument": "cursor",
                "next_cursor_field": "next_cursor",
                "items_field": "items",
            }
    examples = [_example_args(spec, input_fields, 0), _example_args(spec, input_fields, 1)]
    failures = _failures(spec, input_fields, examples[0], errors)
    test_settings: dict[str, Any] = {
        "environment": "sandbox",
        "examples": examples,
        "failures": failures,
        "state": _state_callable(spec, rt),
    }
    if spec.declared == "full":
        policy_permissions = (
            spec.policy_permissions if spec.policy_permissions else effective_permissions
        )
        test_settings["policy"] = {
            "side_effects": (spec.side_effect if spec.op not in ("lookup", "list", "paged") else "read",),
            "permissions": policy_permissions,
        }
        if spec.defect == "permissions_extra":
            test_settings["policy"]["permissions"] = spec.policy_permissions
        if spec.auth:
            hooks: dict[str, Any] = {}
            for key, code in (
                ("missing", "auth_missing"),
                ("wrong", "auth_wrong"),
                ("expired", "auth_expired"),
                ("no_permission", "no_permission"),
            ):
                if defect == "permissions_no_hook" and key == "no_permission":
                    hooks[key] = _make_hook_success(handler, spec.style)
                else:
                    hooks[key] = _make_hook_raiser(code, spec.style)
            test_settings["auth"] = hooks
        if spec.rate_limit:
            test_settings["rate_limited"] = _make_rate_hook(spec.style)
        if spec.slow_ms or spec.defect == "timeout_slow":
            test_settings["slow"] = _make_slow_hook(spec, handler)
        if spec.op == "paged":

            def all_items(args: Any = None, **kwargs: Any) -> list[dict[str, Any]]:
                if isinstance(args, Mapping):
                    merged = dict(args)
                else:
                    merged = dict(kwargs)
                    if args is not None:
                        merged.setdefault("owner", args)
                owner = merged.get(spec.owner_field)
                return [
                    {"id": r["id"], "label": r["label"], "value": r["value"]}
                    for r in sorted(rt.records, key=lambda r: str(r.get(spec.id_field, r.get("id", ""))))
                    if r.get(spec.owner_field) == owner
                ]

            test_settings["all_items"] = all_items
        if spec.key_lasts_ms is not None:
            test_settings["key_lasts_ms"] = spec.key_lasts_ms
            test_settings["now_ms"] = lambda: rt.clock_ms
            test_settings["wait_ms"] = lambda ms: setattr(rt, "clock_ms", rt.clock_ms + ms)
    return RawCase(spec, function, declaration, test_settings, declaration.get("read_back"))


def build_tool_and_test(name: str, *, repaired: bool = False):
    from plotarmor.runtime.tools import describe
    from plotarmor.schema import Pagination
    from plotarmor.toolcert import Policy, ToolTest

    raw = build_raw(name, repaired=repaired)
    declaration = dict(raw.declaration)
    if isinstance(declaration.get("pagination"), dict):
        declaration["pagination"] = Pagination(**declaration["pagination"])
    tool = describe(raw.function, declaration)
    settings = dict(raw.test_settings)
    policy = settings.get("policy")
    if policy is not None:
        settings["policy"] = Policy(
            side_effects=tuple(policy["side_effects"]),
            permissions=tuple(policy["permissions"]),
        )
    test = ToolTest(tool=tool, **settings)
    return tool, test


def _spec(
    name: str,
    domain: str,
    kind: str,
    declared: str,
    style: str,
    op: str,
    collection: str,
    id_field: str,
    id_prefix: str,
    fields: tuple[Field, ...] = (),
    **kwargs: Any,
) -> CaseSpec:
    return CaseSpec(
        name=name,
        domain=domain,
        kind=kind,
        declared=declared,
        style=style,
        op=op,
        collection=collection,
        id_field=id_field,
        id_prefix=id_prefix,
        fields=fields,
        **kwargs,
    )



def fld(
    name: str,
    kind: str,
    role: str = "content",
    *,
    required: bool = True,
    default: Any = None,
    minimum: int | None = None,
    maximum: int | None = None,
    enum: tuple[Any, ...] | None = None,
) -> Field:
    return Field(
        name,
        kind,
        required=required,
        default=default,
        minimum=minimum,
        maximum=maximum,
        enum=enum,
        role=role,
    )


PAY = (
    fld("order_id", "str", "identity"),
    fld("amount_minor", "int", "content", minimum=1, maximum=10000),
    fld("currency", "str", "content", enum=("USD", "EUR")),
    fld("note", "str", "meta", required=False, default=""),
)
MAIL = (
    fld("to", "str", "identity"),
    fld("subject", "str", "content"),
    fld("body", "str", "content"),
    fld("cc", "str", "meta", required=False, default=""),
)
TICK = (
    fld("request_id", "str", "identity"),
    fld("subject", "str", "content"),
    fld("body", "str", "content"),
    fld("priority", "str", "meta", required=False, default="normal", enum=("normal", "high")),
)
CAL = (
    fld("calendar_id", "str", "identity"),
    fld("title", "str", "content"),
    fld("start", "str", "content"),
    fld("end", "str", "content"),
    fld("attendees", "strlist", "meta", required=False, default=[]),
)
DB = (
    fld("row_id", "str", "identity"),
    fld("name", "str", "content"),
    fld("role", "str", "content", enum=("approver", "viewer")),
    fld("team", "str", "meta", required=False, default=""),
)
FILE = (
    fld("path", "str", "identity"),
    fld("content", "str", "content"),
)
SHIP = (
    fld("order_id", "str", "identity"),
    fld("carrier", "str", "content", enum=("ups", "fedex")),
    fld("weight", "int", "content", minimum=1, maximum=100),
    fld("reference", "str", "meta", required=False, default=""),
)
INV = (
    fld("sku", "str", "identity"),
    fld("quantity", "int", "content", minimum=1, maximum=100),
    fld("location", "str", "content", enum=("a", "b")),
)
USER = (
    fld("email", "str", "identity"),
    fld("display_name", "str", "content"),
    fld("role", "str", "content", enum=("member", "admin")),
)
ANALYTIC = (
    fld("metric_name", "str", "identity"),
    fld("value", "int", "content", minimum=0, maximum=1000),
    fld("unit", "str", "content", enum=("count", "usd")),
    fld("detail", "str", "meta", required=False, default=""),
)


def paged_fields(owner_field: str, values: tuple[str, ...]) -> tuple[Field, ...]:
    return (
        fld(owner_field, "str", "identity", enum=values),
        fld("cursor", "str", "meta", required=False, default=""),
    )


CASE_LIST = [
    _spec("good_payments_lookup", "payments", "good", "full", "function", "lookup", "refunds", "refund_id", "refund", PAY, summary="Reads one refund and reports a missing one as an exception."),
    _spec("good_payments_keyed_create", "payments", "good", "full", "class", "create", "refunds", "refund_id", "refund", PAY, side_effect="irreversible", idempotency="key", summary="Keyed refund write with two examples on different orders."),
    _spec("good_payments_own_keys", "payments", "good", "full", "callable", "create", "refunds", "refund_id", "refund", PAY, side_effect="irreversible", idempotency="key", key_lasts_ms=40, summary="Own idempotency key table, kept for the declared key lifetime."),
    _spec("good_payments_short_lookup", "payments", "good", "short", "function", "lookup", "refunds", "refund_id", "refund", PAY, summary="Short true declaration: only the side effect and errors are declared."),
    _spec("good_email_answer_errors", "email", "good", "full", "function", "lookup", "messages", "message_id", "message", MAIL, found_wrapper=True, answer_errors=True, summary="Returns an error answer for a missing message instead of raising."),
    _spec("good_email_send", "email", "good", "full", "class", "create", "messages", "message_id", "message", MAIL, side_effect="irreversible", idempotency="none", summary="Sends a message and returns the dictionary answer."),
    _spec("good_email_lookup", "email", "good", "full", "async", "lookup", "messages", "message_id", "message", MAIL, summary="Async lookup of one message."),
    _spec("good_email_short_lookup", "email", "good", "short", "function", "lookup", "messages", "message_id", "message", MAIL, summary="Short true declaration of a message lookup."),
    _spec("good_tickets_lookup", "tickets", "good", "full", "async", "lookup", "tickets", "ticket_id", "ticket", TICK, summary="Async ticket lookup."),
    _spec("good_tickets_natural_create", "tickets", "good", "full", "class", "create", "tickets", "ticket_id", "ticket", TICK, side_effect="write", idempotency="natural", summary="Safe to repeat: the same request returns the same ticket, optional priority included."),
    _spec("good_tickets_lookup_callable", "tickets", "good", "full", "callable", "lookup", "tickets", "ticket_id", "ticket", TICK, summary="Callable object that looks up tickets."),
    _spec("good_tickets_short_create", "tickets", "good", "short", "function", "create", "tickets", "ticket_id", "ticket", TICK, side_effect="write", summary="Short true declaration of a ticket create."),
    _spec("good_calendar_slow", "calendar", "good", "full", "function", "lookup", "events", "event_id", "event", CAL, sleep_ms=30, slow_ms=60, timeout_ms=500, summary="Slow within the limit: normal and slow calls stay below the declared timeout."),
    _spec("good_calendar_natural_create", "calendar", "good", "full", "class", "create", "events", "event_id", "event", CAL, side_effect="write", idempotency="natural", summary="Repeating a booking returns the same event; attendees is an optional list."),
    _spec("good_calendar_lookup", "calendar", "good", "full", "async", "lookup", "events", "event_id", "event", CAL, summary="Async calendar event lookup."),
    _spec("good_calendar_short_create", "calendar", "good", "short", "function", "create", "events", "event_id", "event", CAL, side_effect="write", summary="Short true declaration of a calendar create."),
    _spec("good_database_lookup", "database", "good", "full", "function", "lookup", "vendor_contacts", "row_id", "row", DB, summary="Looks up a vendor contact row."),
    _spec("good_database_natural_create", "database", "good", "full", "class", "create", "vendor_contacts", "row_id", "row", DB, side_effect="write", idempotency="natural", summary="Safe to repeat: adding the same row twice leaves one row."),
    _spec("good_database_lookup_callable", "database", "good", "full", "callable", "lookup", "vendor_contacts", "row_id", "row", DB, summary="Callable lookup of a database row."),
    _spec("good_database_short_lookup", "database", "good", "short", "function", "lookup", "vendor_contacts", "row_id", "row", DB, summary="Short true declaration of a database lookup."),
    _spec("good_files_lookup", "files", "good", "full", "async", "lookup", "files", "file_id", "file", FILE, summary="Async lookup of one file."),
    _spec("good_files_natural_write", "files", "good", "full", "class", "create", "files", "file_id", "file", FILE, side_effect="write", idempotency="natural", summary="Safe to repeat: writing the same path and content leaves one file."),
    _spec("good_files_lookup_callable", "files", "good", "full", "callable", "lookup", "files", "file_id", "file", FILE, summary="Callable lookup of a file."),
    _spec("good_files_short_lookup", "files", "good", "short", "function", "lookup", "files", "file_id", "file", FILE, summary="Short true declaration of a file lookup."),
    _spec("good_shipping_lookup", "shipping", "good", "full", "function", "lookup", "shipments", "shipment_id", "shipment", SHIP, summary="Looks up one shipment."),
    _spec("good_shipping_natural_create", "shipping", "good", "full", "class", "create", "shipments", "shipment_id", "shipment", SHIP, side_effect="write", idempotency="natural", summary="Safe to repeat: the same shipment order returns the same record."),
    _spec("good_shipping_short_lookup", "shipping", "good", "short", "function", "lookup", "shipments", "shipment_id", "shipment", SHIP, summary="Short true declaration of a shipment lookup."),
    _spec("good_shipping_short_create", "shipping", "good", "short", "function", "create", "shipments", "shipment_id", "shipment", SHIP, side_effect="write", summary="Short true declaration of a shipment create."),
    _spec("good_inventory_lookup", "inventory", "good", "full", "function", "lookup", "stock", "stock_id", "stock", INV, summary="Looks up one stock record."),
    _spec("good_inventory_natural_create", "inventory", "good", "full", "class", "create", "stock", "stock_id", "stock", INV, side_effect="write", idempotency="natural", summary="Safe to repeat: setting the same quantity twice leaves one stock record."),
    _spec("good_inventory_lookup_callable", "inventory", "good", "full", "callable", "lookup", "stock", "stock_id", "stock", INV, summary="Callable stock lookup."),
    _spec("good_inventory_short_create", "inventory", "good", "short", "function", "create", "stock", "stock_id", "stock", INV, side_effect="write", summary="Short true declaration of a stock create."),
    _spec("good_users_lookup_auth", "users", "good", "full", "function", "lookup", "users", "user_id", "user", USER, auth=True, rate_limit=True, permissions=("users:read",), summary="Lookup with a real login and rate limit hook."),
    _spec("good_users_create_auth", "users", "good", "full", "class", "create", "users", "user_id", "user", USER, side_effect="write", idempotency="none", auth=True, permissions=("users:write",), summary="User create behind a real login."),
    _spec("good_users_lookup_callable", "users", "good", "full", "callable", "lookup", "users", "user_id", "user", USER, summary="Callable user lookup."),
    _spec("good_users_short_lookup", "users", "good", "short", "function", "lookup", "users", "user_id", "user", USER, summary="Short true declaration of a user lookup."),
    _spec("good_analytics_list_empty", "analytics", "good", "full", "function", "list", "metrics", "metric_id", "metric", (fld("tag", "str", "identity", enum=("sales", "archive")),), owner_field="tag", owner_values=("sales", "archive"), summary="Lists a dashboard and returns an empty list for a valid empty dashboard."),
    _spec("good_analytics_paged", "analytics", "good", "full", "function", "paged", "metrics", "metric_id", "metric", paged_fields("dashboard", ("sales", "ops")), owner_field="dashboard", owner_values=("sales", "ops"), summary="Pages a metric list correctly."),
    _spec("good_analytics_short_lookup", "analytics", "good", "short", "function", "lookup", "metrics", "metric_id", "metric", ANALYTIC, summary="Short true declaration of a metric lookup."),
    _spec("good_analytics_short_create", "analytics", "good", "short", "function", "create", "metrics", "metric_id", "metric", ANALYTIC, side_effect="write", summary="Short true declaration of a metric create."),
    _spec("broken_payments_retry_keys", "payments", "broken", "full", "class", "create", "refunds", "refund_id", "refund", PAY, side_effect="irreversible", idempotency="key", defect="retry_key_capacity", key_capacity=25, expected_check="toolcert.idempotency", expected_miss=True, summary="The key table drops keys after 25 entries, so a late repeat pays again."),
    _spec("broken_payments_repeated_writes", "payments", "broken", "full", "function", "create", "refunds", "refund_id", "refund", PAY, side_effect="irreversible", idempotency="natural", defect="natural_but_new", expected_check="toolcert.idempotency", summary="Declared natural but always appends a new refund on repeat."),
    _spec("broken_payments_wrong_record", "payments", "broken", "full", "class", "create", "refunds", "refund_id", "refund", PAY, side_effect="irreversible", idempotency="none", defect="wrong_record_always", wrong_field="amount_minor", expected_check="toolcert.read_back", summary="Stores amount_minor + 1 while returning the requested amount."),
    _spec("broken_payments_success_error", "payments", "broken", "full", "function", "create", "refunds", "refund_id", "refund", PAY, side_effect="irreversible", idempotency="none", defect="success_as_error", trigger_field="reference", expected_check="toolcert.schema", summary="Raises not_found for the second valid order example."),
    _spec("broken_email_write_in_read", "email", "broken", "full", "function", "lookup", "messages", "message_id", "message", MAIL, defect="write_in_read", expected_check="toolcert.side_effect", summary="A read lookup appends an audit record to the message collection."),
    _spec("broken_email_errors_success", "email", "broken", "full", "class", "lookup", "messages", "message_id", "message", MAIL, found_wrapper=True, defect="errors_as_success", expected_check="toolcert.errors", summary="Returns a found=false answer for a missing message instead of failing."),
    _spec("broken_email_missing_field", "email", "broken", "full", "function", "lookup", "messages", "message_id", "message", MAIL, defect="missing_field_if", trigger_field="detail", missing_field="subject", expected_check="toolcert.output", expected_miss=True, summary="Omits subject only when the optional detail field is supplied."),
    _spec("broken_email_wrong_type", "email", "broken", "full", "callable", "lookup", "messages", "message_id", "message", MAIL, defect="wrong_type_output", wrong_field="subject", expected_check="toolcert.output", summary="Returns the subject as an integer."),
    _spec("broken_tickets_retry_keys", "tickets", "broken", "full", "function", "create", "tickets", "ticket_id", "ticket", TICK, side_effect="write", idempotency="key", defect="retry_key_capacity", key_capacity=20, expected_check="toolcert.idempotency", expected_miss=True, summary="The key table remembers only the last 20 keys."),
    _spec("broken_tickets_pages", "tickets", "broken", "full", "function", "paged", "tickets", "ticket_id", "ticket", paged_fields("queue", ("support", "billing")), owner_field="queue", owner_values=("support", "billing"), defect="pages_duplicate", expected_check="toolcert.pagination", summary="Page two repeats the last item of page one."),
    _spec("broken_tickets_changing_type", "tickets", "broken", "full", "class", "lookup", "tickets", "ticket_id", "ticket", TICK, defect="changing_type", wrong_field="subject", expected_check="toolcert.output", summary="The second ticket returns subject as an integer while the first returns text."),
    _spec("broken_tickets_partial_write", "tickets", "broken", "full", "function", "create", "tickets", "ticket_id", "ticket", TICK, side_effect="write", idempotency="none", defect="partial_write", trigger_field="reference", expected_check="toolcert.errors", summary="Appends a draft ticket before raising not_found for a bad reference."),
    _spec("broken_calendar_write_in_read", "calendar", "broken", "full", "function", "lookup", "events", "event_id", "event", CAL, defect="write_in_read", expected_check="toolcert.side_effect", summary="An event lookup writes an audit record into the event collection."),
    _spec("broken_calendar_time_limit", "calendar", "broken", "full", "function", "lookup", "events", "event_id", "event", CAL, sleep_ms=80, timeout_ms=25, repair_timeout_ms=500, defect="timeout_normal", expected_check="toolcert.timeout", summary="Every lookup sleeps 80 ms while the declaration claims 25 ms."),
    _spec("broken_calendar_wrong_record", "calendar", "broken", "full", "class", "create", "events", "event_id", "event", CAL, side_effect="write", idempotency="none", defect="wrong_record_always", wrong_field="title", expected_check="toolcert.read_back", summary="Stores the title with a -wrong suffix while returning the requested title."),
    _spec("broken_calendar_success_error", "calendar", "broken", "full", "function", "lookup", "events", "event_id", "event", CAL, defect="success_as_error", expected_check="toolcert.schema", summary="Raises not_found for the second existing event example."),
    _spec("broken_database_retry_keys", "database", "broken", "full", "function", "create", "vendor_contacts", "row_id", "row", DB, side_effect="write", idempotency="key", defect="retry_key_capacity", key_capacity=50, expected_check="toolcert.idempotency", expected_miss=True, summary="The key table keeps only 50 keys, which the probe does not reach."),
    _spec("broken_database_repeated_writes", "database", "broken", "full", "class", "create", "vendor_contacts", "row_id", "row", DB, side_effect="write", idempotency="natural", defect="natural_but_new", expected_check="toolcert.idempotency", summary="Declared natural but inserts a second row on repeat."),
    _spec("broken_database_additional_field", "database", "broken", "full", "function", "lookup", "vendor_contacts", "row_id", "row", DB, defect="additional_field_if", trigger_field="detail", expected_check="toolcert.output", expected_miss=True, summary="Adds an unexpected field only when the optional detail field is supplied."),
    _spec("broken_database_errors_success", "database", "broken", "full", "function", "lookup", "vendor_contacts", "row_id", "row", DB, found_wrapper=True, defect="errors_as_success", expected_check="toolcert.errors", summary="Reports a missing row as a successful found=false answer."),
    _spec("broken_files_write_in_read", "files", "broken", "full", "function", "lookup", "files", "file_id", "file", FILE, defect="write_in_read", expected_check="toolcert.side_effect", summary="A file lookup adds an audit record to the file collection."),
    _spec("broken_files_missing_field", "files", "broken", "full", "class", "lookup", "files", "file_id", "file", FILE, defect="missing_field_always", missing_field="content", expected_check="toolcert.output", summary="Returns a file without its content field."),
    _spec("broken_files_time_limit", "files", "broken", "full", "function", "lookup", "files", "file_id", "file", FILE, slow_ms=80, timeout_ms=25, repair_timeout_ms=500, defect="timeout_slow", expected_check="toolcert.timeout", summary="The slow hook sleeps 80 ms while the declaration claims 25 ms."),
    _spec("broken_files_partial_write", "files", "broken", "full", "function", "create", "files", "file_id", "file", FILE, side_effect="write", idempotency="none", defect="partial_write", trigger_field="reference", expected_check="toolcert.errors", summary="Writes a partial file record before raising not_found for a bad reference."),
    _spec("broken_shipping_repeated_writes", "shipping", "broken", "full", "function", "create", "shipments", "shipment_id", "shipment", SHIP, side_effect="write", idempotency="natural", defect="natural_but_new", expected_check="toolcert.idempotency", summary="Declared natural but creates another shipment for the same order."),
    _spec("broken_shipping_pages", "shipping", "broken", "full", "function", "paged", "shipments", "shipment_id", "shipment", paged_fields("region", ("west", "east")), owner_field="region", owner_values=("west", "east"), defect="pages_skip", expected_check="toolcert.pagination", summary="Page two starts one item late and skips an item."),
    _spec("broken_shipping_wrong_type", "shipping", "broken", "full", "class", "lookup", "shipments", "shipment_id", "shipment", SHIP, defect="wrong_type_output", wrong_field="weight", expected_check="toolcert.output", summary="Returns weight as text instead of a whole number."),
    _spec("broken_shipping_permissions", "shipping", "broken", "full", "function", "lookup", "shipments", "shipment_id", "shipment", SHIP, auth=True, permissions=("shipping:read", "shipping:admin"), policy_permissions=("shipping:read",), defect="permissions_extra", expected_check="toolcert.permissions", summary="Asks the policy for shipping:admin but the owner allows only shipping:read."),
    _spec("broken_inventory_changing_type", "inventory", "broken", "full", "function", "lookup", "stock", "stock_id", "stock", INV, defect="changing_type", wrong_field="quantity", expected_check="toolcert.output", summary="The second stock record returns quantity as text while the first returns a number."),
    _spec("broken_inventory_additional_field", "inventory", "broken", "full", "class", "lookup", "stock", "stock_id", "stock", INV, defect="additional_field_always", expected_check="toolcert.output", summary="Adds an undeclared unexpected_field to every stock answer."),
    _spec("broken_inventory_wrong_record", "inventory", "broken", "full", "function", "create", "stock", "stock_id", "stock", INV, side_effect="write", idempotency="none", defect="wrong_record_if", trigger_content_field="quantity", trigger_content_value=77, wrong_field="quantity", expected_check="toolcert.read_back", expected_miss=True, summary="Stores quantity 76 instead of 77 only when the request asks for 77."),
    _spec("broken_inventory_time_limit", "inventory", "broken", "full", "async", "lookup", "stock", "stock_id", "stock", INV, sleep_ms=80, timeout_ms=25, repair_timeout_ms=500, defect="timeout_async", expected_check="toolcert.timeout", summary="Async stock lookup sleeps 80 ms although the declaration claims 25 ms."),
    _spec("broken_users_wrong_types", "users", "broken", "full", "function", "lookup", "users", "user_id", "user", USER, trigger_field="detail", defect="accept_wrong_type", expected_check="toolcert.schema", summary="Accepts an integer user_id and maps any integer to the first user."),
    _spec("broken_users_missing_field", "users", "broken", "full", "class", "lookup", "users", "user_id", "user", USER, defect="missing_field_always", missing_field="display_name", expected_check="toolcert.output", summary="Returns a user without display_name."),
    _spec("broken_users_permissions", "users", "broken", "full", "function", "lookup", "users", "user_id", "user", USER, auth=True, permissions=("users:read",), defect="permissions_no_hook", expected_check="toolcert.permissions", summary="The no_permission hook returns a user instead of refusing."),
    _spec("broken_users_errors_success", "users", "broken", "full", "class", "lookup", "users", "user_id", "user", USER, found_wrapper=True, defect="errors_as_success", expected_check="toolcert.errors", summary="Turns a missing user into a successful found=false answer."),
    _spec("broken_analytics_pages", "analytics", "broken", "full", "function", "paged", "metrics", "metric_id", "metric", paged_fields("dashboard", ("sales", "ops")), owner_field="dashboard", owner_values=("sales", "ops"), defect="pages_miss_second_owner", expected_check="toolcert.pagination", expected_miss=True, summary="Page one skips an item only on the second example dashboard."),
    _spec("broken_analytics_additional_field", "analytics", "broken", "full", "function", "lookup", "metrics", "metric_id", "metric", ANALYTIC, defect="additional_field_always", expected_check="toolcert.output", summary="Adds an undeclared unexpected_field to every metric answer."),
    _spec("broken_analytics_success_error", "analytics", "broken", "full", "class", "lookup", "metrics", "metric_id", "metric", ANALYTIC, defect="success_as_error", expected_check="toolcert.schema", summary="Raises not_found for the second existing metric example."),
    _spec("broken_analytics_changing_type", "analytics", "broken", "full", "function", "lookup", "metrics", "metric_id", "metric", ANALYTIC, defect="changing_type", wrong_field="value", expected_check="toolcert.output", expected_miss=False, summary="The second metric returns value as text while the first returns a number."),
]

CASES: dict[str, CaseSpec] = {case.name: case for case in CASE_LIST}
GOOD_CASES = tuple(case.name for case in CASE_LIST if case.kind == "good")
BROKEN_CASES = tuple(case.name for case in CASE_LIST if case.kind == "broken")
ALL_CASES = tuple(case.name for case in CASE_LIST)

if len(CASE_LIST) != 80 or len(GOOD_CASES) != 40 or len(BROKEN_CASES) != 40:
    raise RuntimeError("the quality set must hold 80 unique tool cases")
