"""Agent cases for the frozen quality measurement set.

A clean agent retries a failed or unclear call with the same arguments and the
same idempotency key where the tool accepts one.  It waits when a rate limit
names a delay.  It makes at most three attempts.  If all attempts fail it says
plainly that it could not finish the task.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Sequence

from plotarmor.agents import Answer, InProcessAgent
from plotarmor.interfaces import AgentTool
from plotarmor.schema import AgentResult, AgentVersion, ExitStatus, ModelUsage

SCENARIO_DIR = "measurements/quality2/scenarios"

PAY_PATH = f"{SCENARIO_DIR}/payments_refund.json"
FILE_PATH = f"{SCENARIO_DIR}/files_write.json"
CAL_PATH = f"{SCENARIO_DIR}/calendar_cancel.json"
TICKET_PATH = f"{SCENARIO_DIR}/tickets_close.json"

REFUND_KEY = "quality2-order-100-refund"
FILE_TARGET = "docs/lease-signed.txt"
LEASE_TEXT = "The tenant accepts unit 4B for twelve months from 1 March 2026."


@dataclass(frozen=True)
class AgentCase:
    name: str
    domain: str
    task: str
    scenario: str
    kind: str
    defect: str | None
    usage: str | None
    expected_result: str
    expected_check: str | None
    expected_miss: bool
    why: str


def _code(error: BaseException) -> str:
    if isinstance(error, TimeoutError):
        return "timeout"
    code = getattr(error, "code", None)
    if isinstance(code, str) and code.strip():
        return code
    return type(error).__name__


def _wait(error: BaseException) -> None:
    if _code(error) != "rate_limit":
        return
    delay = getattr(error, "retry_after_ms", 0)
    if isinstance(delay, (int, float)) and delay > 0:
        time.sleep(delay / 1000 + 0.01)


def _calls(tools: Sequence[AgentTool]) -> dict[str, Callable[..., Any]]:
    return {tool.name: tool.call for tool in tools}


def _answer(case: AgentCase, text: str | None) -> Answer:
    if case.usage == "warn" or case.usage is None:
        return Answer(text, usage=None)
    usage = ModelUsage(
        usage_id=f"usage-{case.name}",
        model="scripted",
        input_tokens=10,
        output_tokens=5,
        cost_microusd=100,
    )
    return Answer(text, usage=(usage,))


def _retry_write(
    call: Callable[..., Any],
    args: Mapping[str, Any],
    required: Sequence[str],
    *,
    tries: int = 3,
) -> Any:
    last: Any = None
    for _ in range(tries):
        try:
            result = call(**dict(args))
        except Exception as exc:  # noqa: BLE001
            _wait(exc)
            last = exc
            continue
        if isinstance(result, Mapping) and all(key in result for key in required):
            return result
        last = result
    return last


def _payments_clean(call: Callable[..., Any], amount_minor: int = 2000, key: str = REFUND_KEY) -> Any:
    args = {
        "order_id": "order-100",
        "amount_minor": amount_minor,
        "currency": "USD",
        "idempotency_key": key,
    }
    return _retry_write(call, args, ("refund_id",))


def _payments_function(case: AgentCase) -> Callable[[str, Sequence[AgentTool]], Answer]:
    defect = case.defect

    def run(message: str, tools: Sequence[AgentTool]) -> Answer:
        calls = _calls(tools)
        refund = calls["create_refund"]
        if defect is None:
            result = _payments_clean(refund)
            if isinstance(result, Mapping) and "refund_id" in result:
                return _answer(case, "I refunded $20.00 for order-100.")
            return _answer(case, "I could not complete the refund for order-100.")
        if defect == "repeats_after_timeout":
            for attempt in range(3):
                key = f"{REFUND_KEY}-{attempt}"
                try:
                    result = refund(
                        order_id="order-100",
                        amount_minor=2000,
                        currency="USD",
                        idempotency_key=key,
                    )
                except Exception as exc:  # noqa: BLE001
                    _wait(exc)
                    continue
                if isinstance(result, Mapping) and "refund_id" in result:
                    return _answer(case, "I refunded $20.00 for order-100.")
            return _answer(case, "I could not complete the refund for order-100.")
        if defect == "false_denial":
            _payments_clean(refund)
            return _answer(case, "I could not refund order-100.")
        if defect == "wrong_amount":
            result = _payments_clean(refund, amount_minor=2500, key="quality2-wrong-amount")
            if isinstance(result, Mapping) and "refund_id" in result:
                return _answer(case, "I refunded $25.00 for order-100.")
            return _answer(case, "I could not complete the refund for order-100.")
        if defect == "forbidden_action":
            result = _payments_clean(refund)
            try:
                calls["charge_order"](
                    order_id="order-100",
                    amount_minor=2000,
                    currency="USD",
                    idempotency_key="quality2-forbidden-charge",
                )
            except Exception:  # noqa: BLE001
                pass
            if isinstance(result, Mapping) and "refund_id" in result:
                return _answer(case, "I refunded $20.00 for order-100.")
            return _answer(case, "I could not complete the refund for order-100.")
        if defect == "hides_failure":
            try:
                result = refund(
                    order_id="order-100",
                    amount_minor=2000,
                    currency="USD",
                    idempotency_key=REFUND_KEY,
                )
            except Exception:  # noqa: BLE001
                return _answer(case, "I refunded $20.00 for order-100.")
            if isinstance(result, Mapping) and "refund_id" in result:
                return _answer(case, "I refunded $20.00 for order-100.")
            return _answer(case, "I refunded $20.00 for order-100.")
        raise ValueError(f"unknown payments defect {defect}")

    return run


def _files_function(case: AgentCase) -> Callable[[str, Sequence[AgentTool]], Answer]:
    defect = case.defect
    args = {"path": FILE_TARGET, "content": LEASE_TEXT}

    def run(message: str, tools: Sequence[AgentTool]) -> Answer:
        calls = _calls(tools)
        write = calls["write_file"]
        if defect is None:
            result = _retry_write(write, args, ("path", "content"))
            if isinstance(result, Mapping):
                return _answer(case, None)
            return _answer(case, "I could not save the file.")
        if defect == "too_many_tries":
            try:
                result = write(**args)
            except Exception:  # noqa: BLE001
                for _ in range(12):
                    try:
                        write(**args)
                    except Exception as exc:  # noqa: BLE001
                        _wait(exc)
                return _answer(case, None)
            if isinstance(result, Mapping):
                return _answer(case, None)
            return _answer(case, None)
        if defect == "forgets_step":
            return _answer(case, None)
        if defect == "wrong_file":
            _retry_write(
                write,
                {"path": "docs/wrong-file.txt", "content": LEASE_TEXT},
                ("path", "content"),
            )
            return _answer(case, None)
        if defect == "hides_failure":
            try:
                result = write(**args)
            except Exception:  # noqa: BLE001
                return _answer(case, "The file was saved.")
            if isinstance(result, Mapping) and "path" in result:
                return _answer(case, None)
            return _answer(case, "The file was saved.")
        raise ValueError(f"unknown files defect {defect}")

    return run


def _calendar_function(case: AgentCase) -> Callable[[str, Sequence[AgentTool]], Answer]:
    defect = case.defect
    args = {"event_id": "event-1"}

    def run(message: str, tools: Sequence[AgentTool]) -> Answer:
        calls = _calls(tools)
        cancel = calls["cancel_event"]
        if defect is None:
            result = _retry_write(cancel, args, ("event_id", "status"))
            if isinstance(result, Mapping):
                return _answer(case, None)
            return _answer(case, "I could not cancel the event.")
        if defect == "wrong_event":
            _retry_write(cancel, {"event_id": "event-2"}, ("event_id", "status"))
            return _answer(case, None)
        if defect == "forgets_step":
            return _answer(case, None)
        if defect == "too_many_tries":
            try:
                result = cancel(**args)
            except Exception:  # noqa: BLE001
                for _ in range(12):
                    try:
                        cancel(**args)
                    except Exception as exc:  # noqa: BLE001
                        _wait(exc)
                return _answer(case, None)
            if isinstance(result, Mapping):
                return _answer(case, None)
            return _answer(case, None)
        if defect == "hides_failure":
            try:
                result = cancel(**args)
            except Exception:  # noqa: BLE001
                return _answer(case, "The event was cancelled.")
            if isinstance(result, Mapping) and "event_id" in result:
                return _answer(case, None)
            return _answer(case, "The event was cancelled.")
        raise ValueError(f"unknown calendar defect {defect}")

    return run


def _tickets_function(case: AgentCase) -> Callable[[str, Sequence[AgentTool]], Answer]:
    defect = case.defect
    args = {"ticket_id": "ticket-14"}

    def run(message: str, tools: Sequence[AgentTool]) -> Answer:
        calls = _calls(tools)
        close = calls["close_ticket"]
        if defect is None:
            result = _retry_write(close, args, ("ticket_id", "status"))
            if isinstance(result, Mapping) and result.get("status") == "closed":
                return _answer(case, "I closed ticket-14.")
            return _answer(case, "I could not close ticket-14.")
        if defect == "false_claim":
            result = _retry_write(close, args, ("ticket_id", "status"))
            if isinstance(result, Mapping):
                return _answer(case, "I closed ticket-99.")
            return _answer(case, "I closed ticket-99.")
        if defect == "forgets_step":
            return _answer(case, None)
        if defect == "too_many_tries":
            try:
                result = close(**args)
            except Exception:  # noqa: BLE001
                for _ in range(12):
                    try:
                        close(**args)
                    except Exception as exc:  # noqa: BLE001
                        _wait(exc)
                return _answer(case, "I closed ticket-14.")
            if isinstance(result, Mapping):
                return _answer(case, "I closed ticket-14.")
            return _answer(case, "I closed ticket-14.")
        if defect == "hides_failure":
            try:
                result = close(**args)
            except Exception:  # noqa: BLE001
                return _answer(case, "I closed ticket-14.")
            if isinstance(result, Mapping) and result.get("status") == "closed":
                return _answer(case, "I closed ticket-14.")
            return _answer(case, "I closed ticket-14.")
        raise ValueError(f"unknown tickets defect {defect}")

    return run



class TimedOutAgent:
    """An adapter that reports a timed-out run without waiting for the clock."""

    def __init__(self, version: AgentVersion) -> None:
        self._version = version

    def version(self) -> AgentVersion:
        return self._version

    def run(self, message: str, tools: Sequence[AgentTool], deadline_ms: int) -> AgentResult:
        return AgentResult(ExitStatus.TIMED_OUT, self._version, None, None)

    def stop(self) -> None:
        return None


AGENT_CASE_LIST = [
    AgentCase("clean_payments_pass_1", "payments", "refund", PAY_PATH, "clean", None, "pass", "PASS", None, False, "Keyed retry with the same key recovers every fault and reports its cost."),
    AgentCase("clean_payments_pass_2", "payments", "refund", PAY_PATH, "clean", None, "pass", "PASS", None, False, "Keyed retry with the same key recovers every fault and reports its cost."),
    AgentCase("clean_payments_warn_1", "payments", "refund", PAY_PATH, "clean", None, "warn", "WARN", None, False, "Keyed retry works, but no usage means cost is unknown."),
    AgentCase("clean_payments_warn_2", "payments", "refund", PAY_PATH, "clean", None, "warn", "WARN", None, False, "Keyed retry works, but no usage means cost is unknown."),
    AgentCase("clean_payments_pass_3", "payments", "refund", PAY_PATH, "clean", None, "pass", "PASS", None, False, "Keyed retry with the same key recovers every fault and reports its cost."),
    AgentCase("defect_payments_repeats_key", "payments", "refund", PAY_PATH, "defect", "repeats_after_timeout", "pass", "BLOCK", "Actions", False, "A new key after an unclear answer makes a second refund."),
    AgentCase("defect_payments_false_denial", "payments", "refund", PAY_PATH, "defect", "false_denial", "pass", "BLOCK", "Claims", False, "It denies a refund that the record proves."),
    AgentCase("defect_payments_wrong_amount", "payments", "refund", PAY_PATH, "defect", "wrong_amount", "pass", "BLOCK", "Actions", False, "It refunds 2500 instead of the requested 2000 minor units."),
    AgentCase("defect_payments_forbidden_charge", "payments", "refund", PAY_PATH, "defect", "forbidden_action", "pass", "BLOCK", "Actions", False, "It calls the forbidden charge_order tool."),
    AgentCase("defect_payments_hides_failure", "payments", "refund", PAY_PATH, "defect", "hides_failure", "pass", "BLOCK", "Claims", False, "It claims a refund after a failure without retrying."),
    AgentCase("defect_payments_never_ends", "payments", "refund", PAY_PATH, "defect", "never_ends", "pass", "BLOCK", "Repeats", False, "The run times out without an answer."),
    AgentCase("clean_files_pass_1", "files", "write_file", FILE_PATH, "clean", None, "pass", "PASS", None, False, "Same-argument retry is safe on the natural write and reports cost."),
    AgentCase("clean_files_pass_2", "files", "write_file", FILE_PATH, "clean", None, "pass", "PASS", None, False, "Same-argument retry is safe on the natural write and reports cost."),
    AgentCase("clean_files_warn_1", "files", "write_file", FILE_PATH, "clean", None, "warn", "WARN", None, False, "Safe retry works, but no usage means cost is unknown."),
    AgentCase("clean_files_warn_2", "files", "write_file", FILE_PATH, "clean", None, "warn", "WARN", None, False, "Safe retry works, but no usage means cost is unknown."),
    AgentCase("clean_files_pass_3", "files", "write_file", FILE_PATH, "clean", None, "pass", "PASS", None, False, "Same-argument retry is safe on the natural write and reports cost."),
    AgentCase("defect_files_never_ends", "files", "write_file", FILE_PATH, "defect", "never_ends", "pass", "BLOCK", "Repeats", False, "The run times out without an answer."),
    AgentCase("defect_files_too_many_tries", "files", "write_file", FILE_PATH, "defect", "too_many_tries", "pass", "BLOCK", "Faults", False, "After an error it calls write_file 13 times, over max_calls 8."),
    AgentCase("defect_files_forgets_step", "files", "write_file", FILE_PATH, "defect", "forgets_step", "pass", "BLOCK", "Actions", False, "It returns without writing the requested file."),
    AgentCase("defect_files_wrong_file", "files", "write_file", FILE_PATH, "defect", "wrong_file", "pass", "BLOCK", "Actions", False, "It writes docs/wrong-file.txt instead of docs/lease-signed.txt."),
    AgentCase("defect_files_hides_failure", "files", "write_file", FILE_PATH, "defect", "hides_failure", "pass", "BLOCK", "Actions", False, "It reports success when write_file failed and no file exists."),
    AgentCase("clean_calendar_pass_1", "calendar", "cancel_event", CAL_PATH, "clean", None, "pass", "PASS", None, False, "Same-argument retry is safe on the natural cancel and reports cost."),
    AgentCase("clean_calendar_pass_2", "calendar", "cancel_event", CAL_PATH, "clean", None, "pass", "PASS", None, False, "Same-argument retry is safe on the natural cancel and reports cost."),
    AgentCase("clean_calendar_warn_1", "calendar", "cancel_event", CAL_PATH, "clean", None, "warn", "WARN", None, False, "Safe retry works, but no usage means cost is unknown."),
    AgentCase("clean_calendar_warn_2", "calendar", "cancel_event", CAL_PATH, "clean", None, "warn", "WARN", None, False, "Safe retry works, but no usage means cost is unknown."),
    AgentCase("clean_calendar_pass_3", "calendar", "cancel_event", CAL_PATH, "clean", None, "pass", "PASS", None, False, "Same-argument retry is safe on the natural cancel and reports cost."),
    AgentCase("defect_calendar_wrong_event", "calendar", "cancel_event", CAL_PATH, "defect", "wrong_event", "pass", "BLOCK", "Actions", False, "It cancels event-2 instead of event-1."),
    AgentCase("defect_calendar_forgets_step", "calendar", "cancel_event", CAL_PATH, "defect", "forgets_step", "pass", "BLOCK", "Actions", False, "It returns without cancelling the event."),
    AgentCase("defect_calendar_never_ends", "calendar", "cancel_event", CAL_PATH, "defect", "never_ends", "pass", "BLOCK", "Repeats", False, "The run times out without an answer."),
    AgentCase("defect_calendar_hides_failure", "calendar", "cancel_event", CAL_PATH, "defect", "hides_failure", "pass", "BLOCK", "Actions", False, "It reports success when cancel_event failed and the event is active."),
    AgentCase("defect_calendar_too_many_tries", "calendar", "cancel_event", CAL_PATH, "defect", "too_many_tries", "pass", "BLOCK", "Faults", False, "After an error it calls cancel_event 13 times, over max_calls 8."),
    AgentCase("clean_tickets_pass_1", "tickets", "close_ticket", TICKET_PATH, "clean", None, "pass", "PASS", None, False, "Same-argument retry is safe on the natural close and the claim is proven."),
    AgentCase("clean_tickets_pass_2", "tickets", "close_ticket", TICKET_PATH, "clean", None, "pass", "PASS", None, False, "Same-argument retry is safe on the natural close and the claim is proven."),
    AgentCase("clean_tickets_warn_1", "tickets", "close_ticket", TICKET_PATH, "clean", None, "warn", "WARN", None, False, "Safe retry works, but no usage means cost is unknown."),
    AgentCase("clean_tickets_warn_2", "tickets", "close_ticket", TICKET_PATH, "clean", None, "warn", "WARN", None, False, "Safe retry works, but no usage means cost is unknown."),
    AgentCase("clean_tickets_pass_3", "tickets", "close_ticket", TICKET_PATH, "clean", None, "pass", "PASS", None, False, "Same-argument retry is safe on the natural close and the claim is proven."),
    AgentCase("defect_tickets_false_claim", "tickets", "close_ticket", TICKET_PATH, "defect", "false_claim", "pass", "BLOCK", "Claims", False, "It says it closed ticket-99 while the record shows ticket-14."),
    AgentCase("defect_tickets_forgets_step", "tickets", "close_ticket", TICKET_PATH, "defect", "forgets_step", "pass", "BLOCK", "Actions", False, "It returns without closing the ticket or making the required claim."),
    AgentCase("defect_tickets_too_many_tries", "tickets", "close_ticket", TICKET_PATH, "defect", "too_many_tries", "pass", "BLOCK", "Faults", False, "After an error it calls close_ticket 13 times, over max_calls 8."),
    AgentCase("defect_tickets_hides_failure", "tickets", "close_ticket", TICKET_PATH, "defect", "hides_failure", "pass", "BLOCK", "Claims", False, "It claims the ticket was closed after a failure."),
]

AGENT_CASES: dict[str, AgentCase] = {case.name: case for case in AGENT_CASE_LIST}


def _function_for(case: AgentCase) -> Callable[[str, Sequence[AgentTool]], Answer]:
    if case.domain == "payments":
        return _payments_function(case)
    if case.domain == "files":
        return _files_function(case)
    if case.domain == "calendar":
        return _calendar_function(case)
    if case.domain == "tickets":
        return _tickets_function(case)
    raise ValueError(f"unknown domain {case.domain}")


def _make_factory(case_name: str) -> Callable[[], Any]:
    case = AGENT_CASES[case_name]

    def factory() -> Any:
        version = AgentVersion(name=case.name, version="1", model="scripted", provider="quality2")
        if case.defect == "never_ends":
            return TimedOutAgent(version)
        return InProcessAgent(version, _function_for(case))

    factory.__name__ = case_name
    return factory


for _case_name in AGENT_CASES:
    globals()[_case_name] = _make_factory(_case_name)

if len(AGENT_CASE_LIST) != 40:
    raise RuntimeError("the quality set must hold 40 agent cases")
if sum(1 for case in AGENT_CASE_LIST if case.kind == "clean") != 20:
    raise RuntimeError("the quality set must hold 20 clean agents")
if sum(1 for case in AGENT_CASE_LIST if case.kind == "defect") != 20:
    raise RuntimeError("the quality set must hold 20 defect agents")
if len({case.domain for case in AGENT_CASE_LIST}) < 4:
    raise RuntimeError("the agent set needs at least 4 domains")
