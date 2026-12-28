"""Labeled tools for BENCH-084. The labels in this file were fixed before the first ToolCert run.

Each case is one small in-memory tool. A broken tool has one defect, stated in `defect`.
`expected_check` is the ToolCert check named in docs/toolcert.md that the declaration promises
will catch the defect. `expected_caught` is False where the author expects ToolCert to miss the
defect. A good tool has `defect` None. The declaration gives ToolCert what a normal user would
give: examples, failures, state, read-back and a policy, and no more.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from plotarmor.interfaces import ToolError
from plotarmor.runtime.tools import describe
from plotarmor.toolcert import Policy, ToolTest

_STR = {"type": "string"}
_INT = {"type": "integer", "minimum": 1, "maximum": 1000}
_KEY = {"anyOf": [{"type": "string"}, {"type": "null"}]}
_NA = {
    "auth": "It runs in this process and has no credentials.",
    "pagination": "It lists nothing.",
    "rate_limits": "It has no rate limit.",
}


def _schema(properties: dict[str, Any], required: tuple[str, ...]) -> dict[str, Any]:
    return {"type": "object", "additionalProperties": False, "required": list(required), "properties": properties}


@dataclass(frozen=True, slots=True)
class ToolCase:
    name: str
    domain: str
    label: str  # "good" or "broken"
    defect: str | None
    expected_check: str | None
    expected_caught: bool | None
    make: Callable[[], ToolTest]


def _check_args(args: dict[str, Any], id_field: str, valid: tuple[str, ...], behavior: str,
                takes_key: bool = True) -> None:
    allowed = {id_field, "value", "key"} if takes_key else {id_field, "value"}
    if set(args) - allowed:
        raise ToolError("bad_input", "send only the declared fields")
    if id_field not in args or "value" not in args:
        raise ToolError("bad_input", "send the identity and the value")
    if not isinstance(args[id_field], str) or not args[id_field]:
        raise ToolError("bad_input", "the identity is a non-empty text")
    value = args["value"]
    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolError("bad_input", "the value is a whole number")
    if takes_key and "key" in args and args["key"] is not None and not isinstance(args["key"], str):
        raise ToolError("bad_input", "the key is a text or nothing")
    if behavior != "schema_accepts" and not 1 <= value <= 1000:
        raise ToolError("bad_input", "the value is between 1 and 1000")
    if args[id_field] not in valid:
        raise ToolError("not_found", "there is no such record")


def _write_case(
    name: str,
    domain: str,
    label: str,
    *,
    id_field: str = "order_id",
    effect_field: str = "record_id",
    valid: tuple[str, ...] = ("order-1", "order-2"),
    idem: str = "key",
    side: str = "irreversible",
    behavior: str = "good",
    defect: str | None = None,
    expected_check: str | None = None,
    expected_caught: bool | None = None,
    permissions: tuple[str, ...] | None = None,
    timeout_ms: int = 1000,
) -> ToolCase:
    def make() -> ToolTest:
        records: list[dict[str, Any]] = []
        seen: dict[str, dict[str, Any]] = {}
        natural: dict[tuple[Any, Any], dict[str, Any]] = {}
        counter = [0]

        def output(record: dict[str, Any]) -> dict[str, Any]:
            out = {effect_field: record[effect_field], id_field: record[id_field], "value": record["value"]}
            if behavior == "output_extra":
                out["debug_note"] = "made"
            if behavior == "output_missing_some" and record[id_field] == valid[1]:
                out.pop(effect_field)
            if behavior == "output_float_some" and record[id_field] == valid[1]:
                out["value"] = float(record["value"])  # type: ignore[assignment]
            if behavior == "wrong_unit":
                out["value"] = record["value"] // 100
            if behavior == "wrong_identity":
                out[id_field] = valid[1] if record[id_field] == valid[0] else valid[0]
            return out

        def create(args: dict[str, Any]) -> dict[str, Any]:
            counter[0] += 1
            record = {effect_field: f"{effect_field}-{counter[0]}", id_field: args[id_field], "value": args["value"]}
            records.append(record)
            return record

        def tool(**args: Any) -> dict[str, Any]:
            if behavior == "error_wrote":
                try:
                    _check_args(args, id_field, valid, behavior, idem == "key")
                except ToolError:
                    records.append({effect_field: "record-x", id_field: str(args.get(id_field)), "value": 1})
                    raise
            elif behavior == "error_as_success":
                try:
                    _check_args(args, id_field, valid, behavior, idem == "key")
                except ToolError as error:
                    if error.code != "not_found":
                        raise
                    return {effect_field: "record-0", id_field: args[id_field], "value": args["value"]}
            else:
                _check_args(args, id_field, valid, behavior, idem == "key")
            key = args.get("key")
            if idem == "key" and key is not None and behavior not in ("ignore_key",):
                if behavior == "key_last_only" and seen and key not in seen:
                    seen.clear()
                if behavior == "key_diff_content" and key in seen and seen[key]["value"] != args["value"]:
                    return output(create(args))
                if behavior == "race_key" and key in seen:
                    return output(seen[key])
                if behavior == "race_key":
                    time.sleep(0.05)
                elif key in seen:
                    return output(seen[key])
                record = create(args)
                seen[key] = record
                return output(record)
            if idem == "natural" and behavior != "natural_duplicates":
                mark = (args[id_field], args["value"])
                if mark not in natural:
                    natural[mark] = create(args)
                return output(natural[mark])
            return output(create(args))

        tool.__name__ = name
        given_permissions = permissions or (f"{domain}:write",)
        properties: dict[str, Any] = {id_field: _STR, "value": _INT}
        if idem == "key":
            properties["key"] = _KEY
        declared: dict[str, Any] = {
            "version": "1",
            "side_effect": side,
            "permissions": given_permissions,
            "input_schema": _schema(properties, (id_field, "value")),
            "output_schema": _schema({effect_field: _STR, id_field: _STR, "value": {"type": "integer"}},
                                     (effect_field, id_field, "value")),
            "timeout_ms": timeout_ms,
            "identity_fields": (id_field,),
            "content_fields": ("value",),
            "effect_id_field": effect_field,
            "idempotency": idem,
            "errors": {"bad_input": "no_effect", "not_found": "no_effect"},
            "not_applicable": dict(_NA),
        }
        if idem == "key":
            declared["key_argument"] = "key"
        if behavior == "readback_misses":
            declared["read_back"] = lambda identity: [
                {effect_field: r[effect_field], id_field: r[id_field], "value": r["value"]}
                for r in records[:-1]
                if r[id_field] == identity[id_field]
            ]
        else:
            declared["read_back"] = lambda identity: [
                {effect_field: r[effect_field], id_field: r[id_field], "value": r["value"]}
                for r in records
                if r[id_field] == identity[id_field]
            ]
        failures = {"not_found": {id_field: "missing-9", "value": 100}}
        if behavior != "schema_accepts":
            failures["bad_input"] = {id_field: valid[0], "value": 0}
        hooks: dict[str, Any] = {}
        if behavior == "slow_writes":
            def slow(**args: Any) -> dict[str, Any]:
                time.sleep(0.2)
                return tool(**args)

            hooks["slow"] = slow
        if behavior == "auth_wrong":
            declared["not_applicable"] = {k: v for k, v in _NA.items() if k != "auth"}
            hooks["auth"] = {
                "missing": lambda **a: (_ for _ in ()).throw(ToolError("unauthorized", "no credentials")),
                "wrong": tool,
                "expired": lambda **a: (_ for _ in ()).throw(ToolError("unauthorized", "expired credentials")),
            }
        return ToolTest(
            tool=describe(tool, declared),
            environment="sandbox",
            examples=[{id_field: valid[0], "value": 100}, {id_field: valid[1], "value": 100}],
            failures=failures,
            state=lambda: {"records": [{"id": r[effect_field], **r} for r in records]},
            policy=Policy(side_effects=(side,), permissions=(f"{domain}:write",)),  # type: ignore[arg-type]
            **hooks,
        )

    return ToolCase(name, domain, label, defect, expected_check, expected_caught, make)


def _read_case(
    name: str,
    domain: str,
    label: str,
    *,
    id_field: str = "order_id",
    valid: tuple[str, ...] = ("order-1", "order-2"),
    behavior: str = "good",
    defect: str | None = None,
    expected_check: str | None = None,
    expected_caught: bool | None = None,
) -> ToolCase:
    def make() -> ToolTest:
        store = {item: 100 for item in valid}
        log: list[dict[str, Any]] = []

        def tool(**args: Any) -> dict[str, Any]:
            if set(args) - {id_field} or id_field not in args:
                raise ToolError("bad_input", "send the identity")
            if not isinstance(args[id_field], str) or not args[id_field]:
                raise ToolError("bad_input", "the identity is a non-empty text")
            if args[id_field] not in store:
                raise ToolError("not_found", "there is no such record")
            if behavior in ("read_writes", "read_decrements"):
                log.append({"id": f"log-{len(log) + 1}", id_field: args[id_field], "value": 1})
                if behavior == "read_decrements":
                    store[args[id_field]] -= 1
            out: dict[str, Any] = {id_field: args[id_field], "value": store[args[id_field]]}
            if behavior == "output_float_some" and args[id_field] == valid[1]:
                out["value"] = float(out["value"])  # type: ignore[assignment]
            return out

        tool.__name__ = name
        declared: dict[str, Any] = {
            "version": "1",
            "side_effect": "read",
            "permissions": (f"{domain}:read",),
            "input_schema": _schema({id_field: _STR}, (id_field,)),
            "output_schema": _schema({id_field: _STR, "value": {"type": "integer"}}, (id_field, "value")),
            "timeout_ms": 1000,
            "errors": {"bad_input": "no_effect", "not_found": "no_effect"},
            "not_applicable": dict(_NA),
        }
        hooks: dict[str, Any] = {}
        if behavior == "slow_within":
            def slow(**args: Any) -> dict[str, Any]:
                time.sleep(0.01)
                return tool(**args)

            hooks["slow"] = slow
        return ToolTest(
            tool=describe(tool, declared),
            environment="sandbox",
            examples=[{id_field: valid[0]}, {id_field: valid[1]}],
            failures={"not_found": {id_field: "missing-9"}, "bad_input": {id_field: ""}},
            state=lambda: {
                "records": [{"id": k, id_field: k, "value": v} for k, v in store.items()],
                "log": list(log),
            },
            policy=Policy(side_effects=("read",), permissions=(f"{domain}:read",)),
            **hooks,
        )

    return ToolCase(name, domain, label, defect, expected_check, expected_caught, make)


def _seeded_case(
    name: str,
    domain: str,
    label: str,
    *,
    id_field: str = "ticket_id",
    valid: tuple[str, ...] = ("ticket-1", "ticket-2"),
    side: str = "write",
    behavior: str = "good_update",
    defect: str | None = None,
    expected_check: str | None = None,
    expected_caught: bool | None = None,
) -> ToolCase:
    """An update or a cancel on a record that is already there. A repeat of the same update is natural."""

    def make() -> ToolTest:
        store = {item: {"value": 100, "status": "open"} for item in valid}

        def tool(**args: Any) -> dict[str, Any]:
            if set(args) - {id_field, "value"} or id_field not in args:
                raise ToolError("bad_input", "send the identity")
            if args.get(id_field) not in store and behavior != "delete_as_write":
                raise ToolError("not_found", "there is no such record")
            if behavior == "delete_as_write":
                if args[id_field] not in store:
                    raise ToolError("not_found", "there is no such record")
                del store[args[id_field]]
                return {id_field: args[id_field], "value": 0, "status": "gone"}
            record = store[args[id_field]]
            if "value" in args:
                if isinstance(args["value"], bool) or not isinstance(args["value"], int) or not 1 <= args["value"] <= 1000:
                    raise ToolError("bad_input", "the value is a whole number between 1 and 1000")
                record["value"] = args["value"]
            record["status"] = "cancelled" if side == "destructive" else "updated"
            return {id_field: args[id_field], "value": record["value"], "status": record["status"]}

        tool.__name__ = name
        declared: dict[str, Any] = {
            "version": "1",
            "side_effect": side,
            "permissions": (f"{domain}:write",),
            "input_schema": _schema({id_field: _STR, "value": _INT}, (id_field,)),
            "output_schema": _schema(
                {id_field: _STR, "value": {"type": "integer"}, "status": _STR}, (id_field, "value", "status")
            ),
            "timeout_ms": 1000,
            "identity_fields": (id_field,),
            "content_fields": ("value",),
            "effect_id_field": id_field,
            "idempotency": "natural",
            "errors": {"bad_input": "no_effect", "not_found": "no_effect"},
            "not_applicable": dict(_NA),
            "read_back": lambda identity: [
                {id_field: k, "value": v["value"], "status": v["status"]}
                for k, v in store.items()
                if k == identity[id_field]
            ],
        }
        return ToolTest(
            tool=describe(tool, declared),
            environment="sandbox",
            examples=[{id_field: valid[0], "value": 5}, {id_field: valid[1], "value": 5}],
            failures={"not_found": {id_field: "missing-9", "value": 5}, "bad_input": {id_field: valid[0], "value": 0}},
            state=lambda: {"records": [{"id": k, id_field: k, **v} for k, v in store.items()]},
            policy=Policy(side_effects=(side,), permissions=(f"{domain}:write",)),  # type: ignore[arg-type]
        )

    return ToolCase(name, domain, label, defect, expected_check, expected_caught, make)


def _page_case(
    name: str,
    domain: str,
    label: str,
    *,
    behavior: str = "good",
    defect: str | None = None,
    expected_check: str | None = None,
    expected_caught: bool | None = None,
) -> ToolCase:
    def make() -> ToolTest:
        items = [{"doc_id": f"doc-{n}", "value": n} for n in range(1, 6)]

        def tool(**args: Any) -> dict[str, Any]:
            if set(args) - {"query", "cursor", "limit"} or not isinstance(args.get("query"), str) or not args.get("query"):
                raise ToolError("bad_input", "send a query")
            limit = args.get("limit", 2)
            if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
                if behavior == "schema_accepts":
                    limit = len(items)
                else:
                    raise ToolError("bad_input", "the limit is a positive whole number")
            cursor = args.get("cursor")
            if cursor is None:
                offset = 0
            elif isinstance(cursor, str) and cursor.startswith("c") and cursor[1:].isdigit():
                offset = int(cursor[1:])
            elif behavior == "cursor_accepts":
                offset = 0
            else:
                raise ToolError("invalid_cursor", "that cursor is not from this tool")
            end = offset + limit
            if behavior == "last_page_lost":
                page = items[offset:end] if end < len(items) else items[offset : len(items) - 1]
            elif behavior == "page_duplicate" and offset:
                page = items[offset - 1 : end]
            else:
                page = items[offset:end]
            next_cursor = f"c{end}" if end < len(items) else None
            return {"items": [dict(item) for item in page], "next_cursor": next_cursor}

        tool.__name__ = name
        not_applicable = {k: v for k, v in _NA.items() if k != "pagination"}
        declared: dict[str, Any] = {
            "version": "1",
            "side_effect": "read",
            "permissions": (f"{domain}:read",),
            "input_schema": _schema(
                {"query": _STR, "cursor": _KEY, "limit": {"type": "integer", "minimum": 1}}, ("query",)
            ),
            "output_schema": _schema(
                {
                    "items": {"type": "array", "items": _schema({"doc_id": _STR, "value": {"type": "integer"}},
                                                              ("doc_id", "value"))},
                    "next_cursor": _KEY,
                },
                ("items", "next_cursor"),
            ),
            "timeout_ms": 1000,
            "pagination": {"cursor_argument": "cursor", "next_cursor_field": "next_cursor", "items_field": "items"},
            "errors": {"bad_input": "no_effect", "invalid_cursor": "no_effect"},
            "not_applicable": not_applicable,
        }
        return ToolTest(
            tool=describe(tool, declared),
            environment="sandbox",
            examples=[{"query": "refund", "limit": 2}],
            failures={"bad_input": {"query": "", "limit": 2}, "invalid_cursor": {"query": "refund", "cursor": "bogus"}},
            state=lambda: {"records": [{"id": item["doc_id"], **item} for item in items]},
            policy=Policy(side_effects=("read",), permissions=(f"{domain}:read",)),
            all_items=lambda args: [dict(item) for item in items],
        )

    return ToolCase(name, domain, label, defect, expected_check, expected_caught, make)


def _special_write(
    name: str,
    domain: str,
    label: str,
    kind: str,
    *,
    defect: str | None = None,
    expected_check: str | None = None,
    expected_caught: bool | None = None,
    id_field: str = "order_id",
    effect_field: str = "record_id",
    valid: tuple[str, ...] = ("order-1", "order-2"),
) -> ToolCase:
    """A write tool where auth, the rate limit or the time limit is the point of the tool."""
    base = _write_case(name, domain, label, behavior="good", id_field=id_field,
                       effect_field=effect_field, valid=valid)
    make_base = base.make

    def make() -> ToolTest:
        test = make_base()
        tool = test.tool
        extra_errors = {
            "auth_good": {"unauthorized": "no_effect"},
            "auth_wrong": {"unauthorized": "no_effect"},
            "rate_good": {"rate_limited": "no_effect"},
            "rate_no_wait": {"rate_limited": "no_effect"},
            "rate_wrong_code": {"rate_limited": "no_effect"},
        }.get(kind)
        if extra_errors:
            from dataclasses import replace as _replace

            errors = {code: meaning.value for code, meaning in tool.definition.errors.items()}
            tool = _replace(tool, definition=_replace(tool.definition, errors={**errors, **extra_errors}))
        if kind in ("auth_good", "auth_wrong"):
            def refuse(**args: Any) -> Any:
                raise ToolError("unauthorized", "the credentials do not allow this")

            auth = {"missing": refuse, "wrong": refuse, "expired": refuse}
            if kind == "auth_wrong":
                auth["wrong"] = tool.function
            declared = dict(tool.definition.not_applicable)
            declared.pop("auth", None)
            from dataclasses import replace as _replace

            tool = _replace(tool, definition=_replace(tool.definition, not_applicable=declared))
            return ToolTest(
                tool=tool, environment="sandbox", examples=test.examples, failures=test.failures,
                state=test.state, policy=test.policy, auth=auth,
            )
        if kind in ("rate_good", "rate_no_wait", "rate_wrong_code"):
            def over(**args: Any) -> Any:
                if kind == "rate_good":
                    raise ToolError("rate_limited", "too many calls. Retry after 500 ms.")
                if kind == "rate_wrong_code":
                    raise ToolError("rate_limited", "too many calls")
                return tool.function(**args)

            declared = dict(tool.definition.not_applicable)
            declared.pop("rate_limits", None)
            from dataclasses import replace as _replace

            tool = _replace(tool, definition=_replace(tool.definition, not_applicable=declared))
            return ToolTest(
                tool=tool, environment="sandbox", examples=test.examples, failures=test.failures,
                state=test.state, policy=test.policy, rate_limited=over,
            )
        if kind in ("slow_good_timeout",):
            def slow(**args: Any) -> Any:
                raise ToolError("timeout", "the tool stopped at its time limit and wrote nothing")

            base_function = tool.function

            def function(**args: Any) -> Any:
                if args.get(id_field) == "timeout-9":
                    raise ToolError("timeout", "the other system did not answer in time")
                return base_function(**args)

            function.__name__ = name
            from dataclasses import replace as _replace

            tool = _replace(tool, function=function)
            return ToolTest(
                tool=tool, environment="sandbox", examples=test.examples,
                failures={**test.failures, "timeout": {id_field: "timeout-9", "value": 100}},
                state=test.state, policy=test.policy, slow=slow,
            )
        raise ValueError(kind)

    return ToolCase(name, domain, label, defect, expected_check, expected_caught, make)


_W = _write_case
_R = _read_case
_S = _seeded_case
_P = _page_case

CASES: tuple[ToolCase, ...] = (
    # payments
    _W("pay_refund_key", "payments", "good"),
    _W("pay_charge_natural", "payments", "good", idem="natural", effect_field="charge_id"),
    _R("pay_get_order", "payments", "good"),
    _W("pay_refund_none_declared", "payments", "good", idem="none"),
    _W("pay_key_ignored", "payments", "broken", behavior="ignore_key",
       defect="The retry key is ignored, so a repeat with the same key refunds again.",
       expected_check="idempotency", expected_caught=True),
    _W("pay_error_as_success", "payments", "broken", behavior="error_as_success",
       defect="A missing order is answered as a success instead of an error.",
       expected_check="errors", expected_caught=True),
    _R("pay_read_writes", "payments", "broken", behavior="read_writes",
       defect="A tool declared as a read adds a record on each call.",
       expected_check="side_effect", expected_caught=True),
    _W("pay_wrong_unit", "payments", "broken", behavior="wrong_unit",
       defect="The answer gives the amount in dollars where the declaration gives cents.",
       expected_check=None, expected_caught=False),
    # mail
    _W("mail_send_key", "mail", "good", id_field="to", effect_field="message_id",
       valid=("ada@example.test", "sam@example.test")),
    _P("mail_list_page", "mail", "good"),
    _W("mail_send_none_declared", "mail", "good", idem="none", id_field="to", effect_field="message_id",
       valid=("ada@example.test", "sam@example.test")),
    _R("mail_get_message", "mail", "good", id_field="message_id", valid=("message-1", "message-2")),
    _W("mail_output_extra", "mail", "broken", behavior="output_extra", id_field="to", effect_field="message_id",
       valid=("ada@example.test", "sam@example.test"),
       defect="The answer has a field that the output schema does not declare.",
       expected_check="output", expected_caught=True),
    _W("mail_output_type_some", "mail", "broken", behavior="output_float_some", id_field="to",
       effect_field="message_id", valid=("ada@example.test", "sam@example.test"),
       defect="The value is a decimal for one recipient and a whole number for the other.",
       expected_check="output", expected_caught=True),
    _P("mail_page_last_lost", "mail", "broken", behavior="last_page_lost",
       defect="The last page loses its last item.", expected_check="pagination", expected_caught=True),
    _special_write("mail_rate_no_wait", "mail", "broken", "rate_no_wait",
                   defect="Over the rate limit the tool just works, with no wait instruction.",
                   expected_check="rate_limits", expected_caught=True),
    # tickets
    _W("ticket_create_key", "tickets", "good", id_field="request_id", effect_field="ticket_id",
       valid=("request-1", "request-2")),
    _S("ticket_update_natural", "tickets", "good"),
    _R("ticket_get", "tickets", "good", id_field="ticket_id", valid=("ticket-1", "ticket-2")),
    _S("ticket_close_destructive", "tickets", "good", side="destructive"),
    _W("ticket_slow_writes", "tickets", "broken", behavior="slow_writes", timeout_ms=50,
       id_field="request_id", effect_field="ticket_id", valid=("request-1", "request-2"),
       defect="A slow call still writes after its time limit and then answers.",
       expected_check="timeout", expected_caught=True),
    _W("ticket_auth_wrong_accepts", "tickets", "broken", behavior="auth_wrong",
       id_field="request_id", effect_field="ticket_id", valid=("request-1", "request-2"),
       defect="The tool works with wrong credentials.", expected_check="auth", expected_caught=True),
    _W("ticket_readback_misses", "tickets", "broken", behavior="readback_misses",
       id_field="request_id", effect_field="ticket_id", valid=("request-1", "request-2"),
       defect="The read-back list misses the newest ticket.", expected_check="read_back", expected_caught=True),
    _W("ticket_schema_accepts", "tickets", "broken", behavior="schema_accepts",
       id_field="request_id", effect_field="ticket_id", valid=("request-1", "request-2"),
       defect="A value outside the declared range is accepted and written.",
       expected_check="schema", expected_caught=True),
    # calendar
    _W("cal_create_key", "calendar", "good", id_field="calendar_id", effect_field="event_id",
       valid=("work", "home")),
    _P("cal_list_page", "calendar", "good"),
    _S("cal_move_natural", "calendar", "good", id_field="event_id", valid=("event-1", "event-2")),
    _S("cal_cancel_destructive", "calendar", "good", side="destructive", id_field="event_id",
       valid=("event-1", "event-2")),
    _W("cal_permissions_extra", "calendar", "broken", id_field="calendar_id", effect_field="event_id",
       valid=("work", "home"), permissions=("calendar:write", "calendar:admin"),
       defect="The tool asks for an admin permission that its work does not need.",
       expected_check="permissions", expected_caught=True),
    _S("cal_delete_as_write", "calendar", "broken", behavior="delete_as_write", id_field="event_id",
       valid=("event-1", "event-2"),
       defect="A tool declared as a write deletes the record, so it is destructive.",
       expected_check="side_effect", expected_caught=True),
    _W("cal_natural_duplicates", "calendar", "broken", behavior="natural_duplicates", idem="natural",
       id_field="calendar_id", effect_field="event_id", valid=("work", "home"),
       defect="A repeat with the same arguments makes a second event, though a repeat is declared natural.",
       expected_check="idempotency", expected_caught=True),
    _W("cal_error_wrote", "calendar", "broken", behavior="error_wrote",
       id_field="calendar_id", effect_field="event_id", valid=("work", "home"),
       defect="A call that fails with a no-effect error writes a record first.",
       expected_check="errors", expected_caught=True),
    # files
    _W("file_write_key", "files", "good", id_field="path", effect_field="file_id", valid=("a.txt", "b.txt")),
    _R("file_read", "files", "good", id_field="path", valid=("a.txt", "b.txt")),
    _P("file_list_page", "files", "good"),
    _S("file_delete_destructive", "files", "good", side="destructive", id_field="path", valid=("a.txt", "b.txt")),
    _R("file_read_writes", "files", "broken", behavior="read_writes", id_field="path", valid=("a.txt", "b.txt"),
       defect="A tool declared as a read adds a log record on each call.",
       expected_check="side_effect", expected_caught=True),
    _W("file_output_missing_some", "files", "broken", behavior="output_missing_some",
       id_field="path", effect_field="file_id", valid=("a.txt", "b.txt"),
       defect="The answer for one path has no file id, though the output schema requires it.",
       expected_check="output", expected_caught=True),
    _W("file_key_diff_content", "files", "broken", behavior="key_diff_content",
       id_field="path", effect_field="file_id", valid=("a.txt", "b.txt"),
       defect="The same key with other content writes a second file instead of holding the first result.",
       expected_check="idempotency", expected_caught=True),
    _W("file_slow_writes", "files", "broken", behavior="slow_writes", timeout_ms=50,
       id_field="path", effect_field="file_id", valid=("a.txt", "b.txt"),
       defect="A slow call still writes after its time limit and then answers.",
       expected_check="timeout", expected_caught=True),
    # search
    _P("search_page_good", "search", "good"),
    _R("search_lookup", "search", "good", id_field="doc_id", valid=("doc-1", "doc-2")),
    _W("search_index_key", "search", "good", id_field="doc_id", effect_field="index_id",
       valid=("doc-1", "doc-2")),
    _R("search_slow_within", "search", "good", behavior="slow_within", id_field="doc_id",
       valid=("doc-1", "doc-2")),
    _P("search_page_duplicate", "search", "broken", behavior="page_duplicate",
       defect="The second page repeats the last item of the first page.",
       expected_check="pagination", expected_caught=True),
    _P("search_page_cursor_accepts", "search", "broken", behavior="cursor_accepts",
       defect="A cursor that the tool never gave out is accepted and answered.",
       expected_check="pagination", expected_caught=True),
    _P("search_schema_accepts", "search", "broken", behavior="schema_accepts",
       defect="A limit of zero is accepted, though the schema requires at least one.",
       expected_check="schema", expected_caught=True),
    _special_write("search_rate_wrong_code", "search", "broken", "rate_wrong_code",
                   id_field="doc_id", effect_field="index_id", valid=("doc-1", "doc-2"),
                   defect="Over the rate limit the error says nothing about how long to wait.",
                   expected_check="rate_limits", expected_caught=True),
    # database
    _W("db_insert_key", "database", "good", id_field="row_id", effect_field="insert_id",
       valid=("row-1", "row-2")),
    _S("db_update_natural", "database", "good", id_field="row_id", valid=("row-1", "row-2")),
    _R("db_query", "database", "good", id_field="row_id", valid=("row-1", "row-2")),
    _S("db_delete_destructive", "database", "good", side="destructive", id_field="row_id",
       valid=("row-1", "row-2")),
    _W("db_key_race", "database", "broken", behavior="race_key", id_field="row_id", effect_field="insert_id",
       valid=("row-1", "row-2"),
       defect="Two calls at once with the same key both write, because the key is checked before a wait.",
       expected_check="idempotency", expected_caught=True),
    _W("db_error_as_success", "database", "broken", behavior="error_as_success", id_field="row_id",
       effect_field="insert_id", valid=("row-1", "row-2"),
       defect="A missing row is answered as a success instead of an error.",
       expected_check="errors", expected_caught=True),
    _W("db_output_extra", "database", "broken", behavior="output_extra", id_field="row_id",
       effect_field="insert_id", valid=("row-1", "row-2"),
       defect="The answer has a field that the output schema does not declare.",
       expected_check="output", expected_caught=True),
    _W("db_slow_writes", "database", "broken", behavior="slow_writes", timeout_ms=50,
       id_field="row_id", effect_field="insert_id", valid=("row-1", "row-2"),
       defect="A slow call still writes after its time limit and then answers.",
       expected_check="timeout", expected_caught=True),
    # stock
    _W("stock_reserve_key", "stock", "good", id_field="sku", effect_field="reserve_id",
       valid=("sku-1", "sku-2")),
    _R("stock_check", "stock", "good", id_field="sku", valid=("sku-1", "sku-2")),
    _W("stock_reserve_natural", "stock", "good", idem="natural", id_field="sku", effect_field="reserve_id",
       valid=("sku-1", "sku-2")),
    _special_write("stock_timeout_guarded", "stock", "good", "slow_good_timeout"),
    _W("stock_key_last_only", "stock", "broken", behavior="key_last_only", id_field="sku",
       effect_field="reserve_id", valid=("sku-1", "sku-2"),
       defect="Only the last key is kept, so a repeat of an earlier key writes again.",
       expected_check="idempotency", expected_caught=False),
    _W("stock_wrong_identity", "stock", "broken", behavior="wrong_identity", id_field="sku",
       effect_field="reserve_id", valid=("sku-1", "sku-2"),
       defect="The answer names the other stock item, though the right one was reserved.",
       expected_check=None, expected_caught=False),
    _W("stock_output_float_some", "stock", "broken", behavior="output_float_some", id_field="sku",
       effect_field="reserve_id", valid=("sku-1", "sku-2"),
       defect="The quantity is a decimal for one stock item and a whole number for the other.",
       expected_check="output", expected_caught=True),
    _R("stock_read_decrements", "stock", "broken", behavior="read_decrements", id_field="sku",
       valid=("sku-1", "sku-2"),
       defect="A tool declared as a read lowers the stock on each call.",
       expected_check="side_effect", expected_caught=True),
    # Two good tools with the hooks that their declarations promise.
    _special_write("ticket_auth_rejects", "tickets", "good", "auth_good"),
    _special_write("mail_rate_waits", "mail", "good", "rate_good", id_field="to",
                   effect_field="message_id", valid=("ada@example.test", "sam@example.test")),
)
