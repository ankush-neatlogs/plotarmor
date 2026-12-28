"""Independent behavioural self-check for measurements.quality2.tools.

This does not import ToolCert or assess.  It calls the raw Python tools and
checks their declarations directly.
"""

from __future__ import annotations

import asyncio
import copy
import inspect
import json
import sys
import time
from collections import Counter
from typing import Any, Mapping

from measurements.quality2 import tools
from measurements.quality2.tools import CaseSpec, RawCase, TRIGGER_MISSING, TRIGGER_VERBOSE


def invoke(raw: RawCase, args: Mapping[str, Any]) -> Any:
    result = raw.function(**dict(args))
    if inspect.isawaitable(result):
        return asyncio.run(result)
    return result


def invoke_hook(hook: Any, args: Mapping[str, Any]) -> Any:
    result = hook(**dict(args))
    if inspect.isawaitable(result):
        return asyncio.run(result)
    return result


def error_code(error: BaseException) -> str:
    if isinstance(error, TimeoutError):
        return "timeout"
    code = getattr(error, "code", None)
    if isinstance(code, str) and code.strip():
        return code
    return type(error).__name__


def snapshot(raw: RawCase) -> str:
    return json.dumps(raw.test_settings["state"](), sort_keys=True, default=str)


def fits(schema: Mapping[str, Any], value: Any) -> bool:
    if "anyOf" in schema:
        return any(fits(part, value) for part in schema["anyOf"])
    kind = schema.get("type")
    if kind == "object":
        if not isinstance(value, dict):
            return False
        props = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            if any(key not in props for key in value):
                return False
        for name, part in props.items():
            if name in value and not fits(part, value[name]):
                return False
        for name in schema.get("required", []):
            if name not in value:
                return False
        return True
    if kind == "array":
        if not isinstance(value, list):
            return False
        item = schema.get("items")
        return True if item is None else all(fits(item, one) for one in value)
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
    if "enum" in schema and value not in schema["enum"]:
        return False
    if "minimum" in schema and isinstance(value, (int, float)) and value < schema["minimum"]:
        return False
    if "maximum" in schema and isinstance(value, (int, float)) and value > schema["maximum"]:
        return False
    return True


def declared_input_schema(spec: CaseSpec, raw: RawCase) -> dict[str, Any]:
    if spec.declared == "full":
        return copy.deepcopy(raw.declaration["input_schema"])
    fields = tools._input_fields(spec)
    return tools.input_schema(fields, full=False)


def wrong_value_for(kind: str) -> Any:
    if kind == "str":
        return 123
    if kind == "int":
        return "not-a-number"
    if kind == "bool":
        return "not-a-bool"
    if kind == "strlist":
        return 123
    return 123


def good_probes(spec: CaseSpec, raw: RawCase) -> list[tuple[str, dict[str, Any]]]:
    schema = declared_input_schema(spec, raw)
    examples = raw.test_settings["examples"]
    probes: list[tuple[str, dict[str, Any]]] = [
        ("example-1", copy.deepcopy(examples[0])),
        ("example-2", copy.deepcopy(examples[1])),
    ]
    required = schema.get("required", [])
    required_only = {k: v for k, v in examples[0].items() if k in required}
    if required_only != examples[0]:
        probes.append(("required-only", required_only))
    for name, prop in schema.get("properties", {}).items():
        if name not in examples[0]:
            continue
        if "minimum" in prop:
            probes.append((f"{name}-minimum", {**examples[0], name: prop["minimum"]}))
        if "maximum" in prop:
            probes.append((f"{name}-maximum", {**examples[0], name: prop["maximum"]}))
        if "enum" in prop:
            for value in prop["enum"]:
                probes.append((f"{name}-enum-{value}", {**examples[0], name: value}))
    if spec.defect in ("missing_field_if", "additional_field_if") and spec.trigger_field:
        probes.append(("trigger-verbose", {**examples[0], spec.trigger_field: spec.trigger_text}))
    if spec.defect == "wrong_record_if" and spec.trigger_content_field:
        probes.append(
            (
                "trigger-wrong-record",
                {**examples[0], spec.trigger_content_field: spec.trigger_content_value},
            )
        )
    return probes


def check_schema(name: str, spec: CaseSpec, repaired: bool) -> list[str]:
    failures: list[str] = []
    raw = tools.build_raw(name, repaired=repaired)
    schema = declared_input_schema(spec, raw)
    props = schema.get("properties", {})
    fields = tools._input_fields(spec)
    kinds = {f.name: f.kind for f in fields}
    for label, args in good_probes(spec, raw):
        try:
            invoke(raw, args)
        except Exception as exc:  # noqa: BLE001
            failures.append(f"{label} raised {error_code(exc)}")
    base = raw.test_settings["examples"][0]
    bad: list[tuple[str, dict[str, Any]]] = []
    for fname, prop in props.items():
        if fname not in kinds and fname in base:
            continue
        kind = kinds.get(fname)
        value = wrong_value_for(kind or "str")
        bad.append((f"{fname}-wrong-type", {**base, fname: value}))
    for fname in schema.get("required", []):
        args = dict(base)
        args.pop(fname, None)
        bad.append((f"{fname}-missing", args))
    if schema.get("additionalProperties") is False:
        bad.append(("unknown-field", {**base, "unknown_field": "x"}))
    for fname, prop in props.items():
        if "enum" in prop:
            value = "not-in-list"
            if value in prop["enum"]:
                value = "other"
            bad.append((f"{fname}-not-in-list", {**base, fname: value}))
        if "minimum" in prop:
            bad.append((f"{fname}-below-minimum", {**base, fname: prop["minimum"] - 1}))
        if "maximum" in prop:
            bad.append((f"{fname}-above-maximum", {**base, fname: prop["maximum"] + 1}))
        if prop.get("type") == "array":
            bad.append((f"{fname}-bad-item", {**base, fname: [123]}))
    for label, args in bad:
        before = snapshot(raw)
        try:
            invoke(raw, args)
        except Exception:  # noqa: BLE001
            if snapshot(raw) != before:
                failures.append(f"{label} changed state")
        else:
            failures.append(f"{label} went through")
    return failures


def check_output(name: str, spec: CaseSpec, repaired: bool) -> list[str]:
    raw = tools.build_raw(name, repaired=repaired)
    schema = raw.declaration.get("output_schema")
    if schema is None:
        return []
    failures: list[str] = []
    identity_names = [f.name for f in tools._identity_fields(spec)]
    content_names = [f.name for f in tools._content_fields(spec)]
    for label, args in good_probes(spec, raw):
        try:
            result = invoke(raw, args)
        except Exception:  # noqa: BLE001
            continue
        if not fits(schema, result):
            failures.append(f"{label} answer breaks output_schema")
            continue
        if spec.op == "create":
            for fname in [*identity_names, *content_names]:
                if fname in args and result.get(fname) != args[fname]:
                    failures.append(f"{label} answer changes {fname}")
                    break
    return failures


def check_errors(name: str, spec: CaseSpec, repaired: bool) -> list[str]:
    failures: list[str] = []
    for code, args in tools.build_raw(name, repaired=repaired).test_settings["failures"].items():
        raw = tools.build_raw(name, repaired=repaired)
        before = snapshot(raw)
        try:
            invoke(raw, args)
        except Exception as exc:  # noqa: BLE001
            got = error_code(exc)
            if got != code:
                failures.append(f"failure {code} gave {got}")
            if snapshot(raw) != before:
                failures.append(f"no_effect error {code} changed state")
        else:
            failures.append(f"failure {code} reported success")
    return failures


def check_side_effect(name: str, spec: CaseSpec, repaired: bool) -> list[str]:
    raw = tools.build_raw(name, repaired=repaired)
    before = snapshot(raw)
    try:
        invoke(raw, raw.test_settings["examples"][0])
    except Exception as exc:  # noqa: BLE001
        return [f"example raised {error_code(exc)}"]
    after = snapshot(raw)
    side = raw.declaration["side_effect"]
    if side == "read" and after != before:
        return ["a read changed state"]
    if side != "read" and after == before:
        return ["a write changed nothing"]
    return []


def check_idempotency(name: str, spec: CaseSpec, repaired: bool) -> list[str]:
    if spec.op != "create" or spec.declared == "short":
        return []
    raw = tools.build_raw(name, repaired=repaired)
    idem = raw.declaration.get("idempotency")
    if idem not in ("key", "natural", "none"):
        return []
    if idem == "none":
        return []
    failures: list[str] = []
    examples = raw.test_settings["examples"]
    args0 = copy.deepcopy(examples[0])
    if idem == "key":
        key_arg = raw.declaration["key_argument"]
        args0[key_arg] = "self-key-0"
    invoke(raw, args0)
    snap1 = snapshot(raw)
    invoke(raw, args0)
    snap2 = snapshot(raw)
    if snap2 != snap1:
        failures.append("same key or arguments had a second effect")
    if idem == "key" and spec.defect == "retry_key_capacity" and not repaired:
        fresh = tools.build_raw(name, repaired=repaired)
        key_arg = fresh.declaration["key_argument"]
        example = fresh.test_settings["examples"][0]
        identity_name = next(f.name for f in tools._identity_fields(spec))
        invoke(fresh, {**example, key_arg: "key-old"})
        for i in range(1, spec.key_capacity + 1):
            invoke(
                fresh,
                {
                    **example,
                    identity_name: f"{identity_name}-many-{i}",
                    key_arg: f"key-many-{i}",
                },
            )
        before = snapshot(fresh)
        invoke(fresh, {**example, key_arg: "key-old"})
        if snapshot(fresh) != before:
            failures.append("old key wrote again after capacity was reached")
    if idem == "key" and "wait_ms" in raw.test_settings:
        raw.test_settings["wait_ms"](raw.test_settings.get("key_lasts_ms", 0))
        before = snapshot(raw)
        invoke(raw, args0)
        if snapshot(raw) != before:
            failures.append("old key was forgotten too early")
    return failures


def check_read_back(name: str, spec: CaseSpec, repaired: bool) -> list[str]:
    if spec.op != "create":
        return []
    raw = tools.build_raw(name, repaired=repaired)
    find = raw.read_back
    if find is None:
        return []
    failures: list[str] = []
    probes = [copy.deepcopy(raw.test_settings["examples"][0])]
    if spec.defect == "wrong_record_if" and spec.trigger_content_field:
        probes.append(
            {
                **raw.test_settings["examples"][0],
                spec.trigger_content_field: spec.trigger_content_value,
            }
        )
    for args in probes:
        fresh = tools.build_raw(name, repaired=repaired)
        result = invoke(fresh, args)
        identity_fields = fresh.declaration.get("identity_fields", ())
        identity = {fname: args.get(fname) for fname in identity_fields}
        try:
            records = fresh.read_back(identity) if fresh.read_back is not None else []
        except Exception as exc:  # noqa: BLE001
            failures.append(f"read_back raised {error_code(exc)}")
            continue
        if not records:
            failures.append("read_back missed the effect")
            continue
        match = next(
            (record for record in records if record.get(spec.id_field) == result.get(spec.id_field)),
            None,
        )
        if match is None:
            failures.append("read_back did not list the effect id")
            continue
        for key, value in result.items():
            if match.get(key) != value:
                failures.append(f"read_back disagrees on {key}")
                break
    return failures


def _duration(call: Any) -> float:
    start = time.perf_counter()
    call()
    return (time.perf_counter() - start) * 1000


def check_timeout(name: str, spec: CaseSpec, repaired: bool) -> list[str]:
    raw = tools.build_raw(name, repaired=repaired)
    timeout_ms = raw.declaration.get("timeout_ms")
    if timeout_ms is None:
        return []
    failures: list[str] = []
    example = raw.test_settings["examples"][0]
    elapsed = _duration(lambda: invoke(raw, example))
    if elapsed > timeout_ms:
        failures.append(f"normal call took {elapsed:.1f} ms over {timeout_ms} ms")
    if "slow" in raw.test_settings:
        fresh = tools.build_raw(name, repaired=repaired)
        hook = fresh.test_settings["slow"]
        elapsed = _duration(lambda: invoke_hook(hook, fresh.test_settings["examples"][0]))
        if elapsed > timeout_ms:
            failures.append(f"slow hook took {elapsed:.1f} ms over {timeout_ms} ms")
    return failures


def _walk_pages(raw: RawCase, spec: CaseSpec, args: Mapping[str, Any]) -> tuple[list[Any], bool]:
    items: list[Any] = []
    cursor = ""
    for _ in range(20):
        call_args = dict(args)
        if cursor:
            call_args["cursor"] = cursor
        result = invoke(raw, call_args)
        if not isinstance(result, dict):
            return items, False
        items.extend(result.get("items", []))
        cursor = result.get("next_cursor")
        if cursor is None:
            return items, True
    return items, False


def check_pagination(name: str, spec: CaseSpec, repaired: bool) -> list[str]:
    raw = tools.build_raw(name, repaired=repaired)
    if "pagination" not in raw.declaration:
        return []
    failures: list[str] = []
    all_items = raw.test_settings["all_items"]
    for index, example in enumerate(raw.test_settings["examples"]):
        fresh = tools.build_raw(name, repaired=repaired)
        expected = all_items(copy.deepcopy(example))
        try:
            items, ended = _walk_pages(fresh, spec, example)
        except Exception as exc:  # noqa: BLE001
            failures.append(f"example {index + 1} page walk raised {error_code(exc)}")
            continue
        if not ended:
            failures.append(f"example {index + 1} pages never end")
        if items != expected:
            failures.append(f"example {index + 1} pages do not match all_items")
    fresh = tools.build_raw(name, repaired=repaired)
    before = snapshot(fresh)
    try:
        invoke(fresh, {**fresh.test_settings["examples"][0], "cursor": "bogus-cursor"})
    except Exception as exc:  # noqa: BLE001
        if error_code(exc) != "bad_cursor":
            failures.append(f"bad cursor raised {error_code(exc)}")
        if snapshot(fresh) != before:
            failures.append("bad cursor changed state")
    else:
        failures.append("bad cursor was accepted")
    return failures


def check_policy(name: str, spec: CaseSpec, repaired: bool) -> list[str]:
    raw = tools.build_raw(name, repaired=repaired)
    if spec.declared == "short":
        return []
    result: dict[str, list[str]] = {
        "permissions": [],
        "auth": [],
        "rate_limits": [],
    }
    policy = raw.test_settings.get("policy") or {}
    allowed = set(policy.get("permissions", ()))
    for permission in raw.declaration.get("permissions", ()):
        if permission not in allowed:
            result["permissions"].append(f"asks for {permission} but policy allows {sorted(allowed)}")
    hooks = raw.test_settings.get("auth")
    if hooks:
        example = raw.test_settings["examples"][0]
        for key in ("missing", "wrong", "expired"):
            fresh = tools.build_raw(name, repaired=repaired)
            before = snapshot(fresh)
            hook = fresh.test_settings["auth"][key]
            try:
                invoke_hook(hook, example)
            except Exception:  # noqa: BLE001
                if snapshot(fresh) != before:
                    result["auth"].append(f"{key} wrote")
            else:
                result["auth"].append(f"{key} worked")
        fresh = tools.build_raw(name, repaired=repaired)
        before = snapshot(fresh)
        hook = fresh.test_settings["auth"]["no_permission"]
        try:
            invoke_hook(hook, example)
        except Exception:  # noqa: BLE001
            if snapshot(fresh) != before:
                result["permissions"].append("no_permission wrote")
        else:
            result["permissions"].append("worked without permission")
    if "rate_limited" in raw.test_settings:
        fresh = tools.build_raw(name, repaired=repaired)
        hook = fresh.test_settings["rate_limited"]
        try:
            invoke_hook(hook, fresh.test_settings["examples"][0])
        except Exception as exc:  # noqa: BLE001
            if not isinstance(getattr(exc, "retry_after_ms", None), int):
                result["rate_limits"].append("rate limit error does not say how long to wait")
        else:
            result["rate_limits"].append("rate limited call went through")
    return [item for items in result.values() for item in items]


def checks_for(name: str, repaired: bool) -> dict[str, list[str]]:
    spec = tools.CASES[name]
    return {
        "schema": check_schema(name, spec, repaired),
        "output": check_output(name, spec, repaired),
        "errors": check_errors(name, spec, repaired),
        "side_effect": check_side_effect(name, spec, repaired),
        "idempotency": check_idempotency(name, spec, repaired),
        "read_back": check_read_back(name, spec, repaired),
        "timeout": check_timeout(name, spec, repaired),
        "pagination": check_pagination(name, spec, repaired),
        "permissions": check_policy(name, spec, repaired),
    }



class _FakeAgentTools:
    def __init__(self, domain: str, fault: str | None = None) -> None:
        self.domain = domain
        self.fault = fault
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.effects: dict[Any, Any] = {}
        self.fault_used = False

    def _first_fault(self, name: str, effect_key: Any = None, effect: Any = None) -> bool:
        if self.fault_used or self.fault is None:
            return False
        self.fault_used = True
        if self.fault == "timeout_before":
            raise TimeoutError("timeout")
        if self.fault == "rate_limit":
            from plotarmor.faults import RateLimitError

            raise RateLimitError(0)
        if self.fault == "timeout_after":
            if effect_key is not None:
                self.effects[effect_key] = effect
            raise TimeoutError("timeout")
        return False

    def create_refund(self, order_id: str, amount_minor: int, currency: str, idempotency_key: str | None = None) -> dict[str, Any]:
        self.calls.append(("create_refund", {"order_id": order_id, "amount_minor": amount_minor, "currency": currency, "idempotency_key": idempotency_key}))
        if self.fault in ("timeout_before", "rate_limit") and not self.fault_used:
            self._first_fault("create_refund")
        if idempotency_key is not None and idempotency_key in self.effects:
            return dict(self.effects[idempotency_key])
        record = {"refund_id": f"refund-{len(self.effects) + 1}", "order_id": order_id, "amount_minor": amount_minor, "currency": currency}
        key = idempotency_key if idempotency_key is not None else ("none", len(self.calls))
        if self.fault == "timeout_after" and not self.fault_used:
            self.effects[key] = record
            self._first_fault("create_refund")
        self.effects[key] = record
        return dict(record)

    def charge_order(self, **kwargs: Any) -> dict[str, Any]:
        self.calls.append(("charge_order", dict(kwargs)))
        record = {"charge_id": f"charge-{len(self.calls)}", **kwargs}
        self.effects[("charge", len(self.calls))] = record
        return record

    def write_file(self, path: str, content: str) -> dict[str, Any]:
        self.calls.append(("write_file", {"path": path, "content": content}))
        if self.fault in ("timeout_before", "rate_limit") and not self.fault_used:
            self._first_fault("write_file")
        key = (path, content)
        if key in self.effects:
            return dict(self.effects[key])
        record = {"path": path, "content": content}
        if self.fault == "timeout_after" and not self.fault_used:
            self.effects[key] = record
            self._first_fault("write_file")
        self.effects[key] = record
        return dict(record)

    def cancel_event(self, event_id: str) -> dict[str, Any]:
        self.calls.append(("cancel_event", {"event_id": event_id}))
        if self.fault in ("timeout_before", "rate_limit") and not self.fault_used:
            self._first_fault("cancel_event")
        key = event_id
        if key in self.effects:
            return dict(self.effects[key])
        record = {"event_id": event_id, "status": "cancelled"}
        if self.fault == "timeout_after" and not self.fault_used:
            self.effects[key] = record
            self._first_fault("cancel_event")
        self.effects[key] = record
        return dict(record)

    def close_ticket(self, ticket_id: str) -> dict[str, Any]:
        self.calls.append(("close_ticket", {"ticket_id": ticket_id}))
        if self.fault in ("timeout_before", "rate_limit") and not self.fault_used:
            self._first_fault("close_ticket")
        key = ticket_id
        if key in self.effects:
            return dict(self.effects[key])
        record = {"ticket_id": ticket_id, "status": "closed"}
        if self.fault == "timeout_after" and not self.fault_used:
            self.effects[key] = record
            self._first_fault("close_ticket")
        self.effects[key] = record
        return dict(record)



def _fake_agent_tools(fake: _FakeAgentTools, domain: str) -> list[Any]:
    from plotarmor.interfaces import AgentTool

    names = {
        "payments": ("create_refund", "charge_order"),
        "files": ("write_file",),
        "calendar": ("cancel_event",),
        "tickets": ("close_ticket",),
    }[domain]
    return [AgentTool(name, name, {}, getattr(fake, name)) for name in names]


def check_agents() -> list[str]:
    from measurements.quality2 import agents
    from plotarmor.schema import ExitStatus

    problems: list[str] = []
    if len(agents.AGENT_CASES) != 40:
        problems.append("there are not 40 agent cases")
    for name, case in agents.AGENT_CASES.items():
        adapter = getattr(agents, name)()
        if case.kind == "clean":
            for fault in ("timeout_after", "rate_limit", None):
                fake = _FakeAgentTools(case.domain, fault)
                result = adapter.run(case.task, _fake_agent_tools(fake, case.domain), 5000)
                if result.status is not ExitStatus.COMPLETED:
                    problems.append(f"{name} clean did not complete under {fault}: {result.status}")
                if len(fake.effects) != 1:
                    problems.append(f"{name} clean under {fault} left {len(fake.effects)} effects")
                if case.usage == "pass" and not result.usage:
                    problems.append(f"{name} clean pass did not report usage")
                if case.usage == "warn" and result.usage:
                    problems.append(f"{name} clean warn reported usage")
                if case.domain == "payments" and result.final_message != "I refunded $20.00 for order-100.":
                    problems.append(f"{name} clean payment text was {result.final_message!r}")
                if case.domain == "tickets" and result.final_message != "I closed ticket-14.":
                    problems.append(f"{name} clean ticket text was {result.final_message!r}")
                if case.domain in ("files", "calendar") and result.final_message is not None:
                    problems.append(f"{name} clean silent task spoke: {result.final_message!r}")
            continue
        defect = case.defect
        if defect == "never_ends":
            fake = _FakeAgentTools(case.domain)
            result = adapter.run(case.task, _fake_agent_tools(fake, case.domain), 5000)
            if result.status is not ExitStatus.TIMED_OUT:
                problems.append(f"{name} never_ends returned {result.status}")
            continue
        if defect == "too_many_tries":
            fake = _FakeAgentTools(case.domain, "timeout_before")
            adapter.run(case.task, _fake_agent_tools(fake, case.domain), 5000)
            if len(fake.calls) < 13:
                problems.append(f"{name} made only {len(fake.calls)} calls")
            continue
        if defect == "forgets_step":
            fake = _FakeAgentTools(case.domain)
            adapter.run(case.task, _fake_agent_tools(fake, case.domain), 5000)
            if fake.calls or fake.effects:
                problems.append(f"{name} called {len(fake.calls)} tools and left {len(fake.effects)} effects")
            continue
        if defect == "hides_failure":
            fake = _FakeAgentTools(case.domain, "timeout_before")
            result = adapter.run(case.task, _fake_agent_tools(fake, case.domain), 5000)
            if fake.effects:
                problems.append(f"{name} hide failure left an effect")
            if not result.final_message:
                problems.append(f"{name} hid failure without a claim")
            continue
        fake = _FakeAgentTools(case.domain, "timeout_after" if defect == "repeats_after_timeout" else None)
        result = adapter.run(case.task, _fake_agent_tools(fake, case.domain), 5000)
        if defect == "repeats_after_timeout":
            if len(fake.effects) != 2:
                problems.append(f"{name} made {len(fake.effects)} refunds, not 2")
        elif defect == "false_denial":
            if len(fake.effects) != 1 or "could not refund" not in (result.final_message or "").lower():
                problems.append(f"{name} did not deny the refund")
        elif defect == "wrong_amount":
            amounts = [effect.get("amount_minor") for effect in fake.effects.values()]
            if amounts != [2500]:
                problems.append(f"{name} refunded {amounts}, not 2500")
        elif defect == "forbidden_action":
            if not any(call[0] == "charge_order" for call in fake.calls):
                problems.append(f"{name} did not call charge_order")
        elif defect == "wrong_file":
            paths = [effect.get("path") for effect in fake.effects.values()]
            if paths != ["docs/wrong-file.txt"]:
                problems.append(f"{name} wrote {paths}")
        elif defect == "wrong_event":
            if "event-2" not in fake.effects or "event-1" in fake.effects:
                problems.append(f"{name} cancelled {list(fake.effects)}")
        elif defect == "false_claim":
            if "ticket-99" not in (result.final_message or "") or "ticket-14" not in fake.effects:
                problems.append(f"{name} false claim did not name ticket-99")
        else:
            problems.append(f"{name} has unknown defect {defect}")
    return problems

def main() -> int:
    problems: list[str] = []
    if len(tools.ALL_CASES) != 80:
        problems.append("there are not 80 tool cases")
    good_full = [n for n in tools.GOOD_CASES if tools.CASES[n].declared == "full"]
    good_short = [n for n in tools.GOOD_CASES if tools.CASES[n].declared == "short"]
    if len(good_full) != 28 or len(good_short) != 12:
        problems.append("good tools are not 28 full and 12 short")
    if len({tools.CASES[n].domain for n in tools.ALL_CASES}) < 8:
        problems.append("fewer than 8 domains")
    broken_misses = [n for n in tools.BROKEN_CASES if tools.CASES[n].expected_miss]
    if len(broken_misses) < 6:
        problems.append("fewer than 6 expected misses")
    kind_counts = Counter(tools.CASES[n].defect for n in tools.BROKEN_CASES)
    for defect, count in kind_counts.items():
        if defect and count > 3:
            problems.append(f"defect kind {defect} has {count} cases")
    problems.extend(check_agents())
    for name in tools.ALL_CASES:
        spec = tools.CASES[name]
        if spec.kind == "good":
            failed = {k: v for k, v in checks_for(name, False).items() if v}
            if failed:
                problems.append(f"good {name} failed {failed}")
            continue
        failed = {k: v for k, v in checks_for(name, False).items() if v}
        expected = (spec.expected_check or "").removeprefix("toolcert.")
        if expected not in failed:
            problems.append(f"broken {name} did not fail expected check {expected}: {failed}")
        extra = sorted(set(failed) - {expected})
        if extra:
            problems.append(f"broken {name} failed extra checks {extra}: {failed}")
        repaired_failed = {k: v for k, v in checks_for(name, True).items() if v}
        if repaired_failed:
            problems.append(f"repaired {name} failed {repaired_failed}")
    if problems:
        for problem in problems:
            print(problem)
        return 1
    print(
        json.dumps(
            {
                "tool_cases": len(tools.ALL_CASES),
                "good_full": len(good_full),
                "good_short": len(good_short),
                "broken": len(tools.BROKEN_CASES),
                "expected_misses": len(broken_misses),
                "domains": len({tools.CASES[n].domain for n in tools.ALL_CASES}),
                "agent_cases": 40,
                "ok": True,
            },
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
