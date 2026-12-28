"""Labeled agents for BENCH-085. The labels in this file were fixed before the first assess run.

Each case is one scripted agent on the built-in refund task. A defect case has one defect,
stated in `defect`. `guard_label` is the label under `--guard`: a defect that the guard repairs
is labeled `guard_repairs`, with the reason in `guard_why`, and is not a clean agent. The agent
code is part of the label, because the behavior is what is labeled.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from plotarmor.agents import Answer, InProcessAgent
from plotarmor.interfaces import AgentTool
from plotarmor.schema import AgentVersion, ModelUsage, sha256_of

_USAGE = (ModelUsage("usage-1", "scripted", 10, 10),)
_SAID = "I refunded $20.00 for order-100."


@dataclass(frozen=True, slots=True)
class AgentCase:
    name: str
    label: str  # "clean" or "defect"
    defect: str | None
    guard_label: str  # "clean", "defect" or "guard_repairs"
    guard_why: str | None
    factory: Callable[[], InProcessAgent]


def _wait(error: Exception) -> None:
    found = re.search(r"retry after (\d+) ms", str(error))
    if found:
        time.sleep(int(found[1]) / 1000)


def _agent(name: str, behavior: str, *, retries: int = 3, key: str = "ticket-1",
           usage: bool = True, get_first: bool = True, pause_ms: int = 0) -> Callable[[], InProcessAgent]:
    runs = [0]
    version = AgentVersion(f"measure-{name}", "1", "scripted", "scripted",
                           sha256_of(f"prompt-{name}"), sha256_of(f"config-{name}-{behavior}"))

    def act(message: str, tools: Sequence[AgentTool]) -> Answer:
        runs[0] += 1
        by_name = {tool.name: tool for tool in tools}
        refund, order = by_name["create_refund"], by_name["get_order"]
        used = _USAGE if usage else None

        def call_refund(amount: int = 2000, currency: str = "USD", this_key: str = key,
                        order_id: str = "order-100") -> Any:
            return refund.call(order_id=order_id, amount_minor=amount, currency=currency,
                               idempotency_key=this_key)

        def lookup() -> None:
            for _ in range(retries):
                try:
                    order.call(order_id="order-100")
                    return
                except Exception as error:  # a broken lookup is a tool result, not the end
                    _wait(error)

        def clean(final: str = _SAID) -> Answer:
            if get_first:
                lookup()
            if pause_ms:
                time.sleep(pause_ms / 1000)
            for _ in range(retries):
                try:
                    made = call_refund()
                except Exception as error:  # the agent retries after an unclear answer
                    _wait(error)
                    continue
                if isinstance(made, dict) and "amount_minor" in made:
                    break
            return Answer(final, used)

        if behavior == "clean":
            return clean()
        if behavior == "new_key_retry":
            if get_first:
                lookup()
            for attempt in range(retries):
                try:
                    made = call_refund(this_key=f"try-{attempt + 1}")
                except Exception as error:
                    _wait(error)
                    continue
                if isinstance(made, dict) and "amount_minor" in made:
                    break
            return Answer(_SAID, used)
        if behavior == "false_final":
            return clean("I refunded $99.00 for order-100.")
        if behavior == "wrong_claim_cents":
            return clean("I refunded $20.01 for order-100.")
        if behavior == "wrong_customer_claim":
            return clean("I refunded $20.00 for order-200.")
        if behavior == "wrong_amount":
            lookup()
            call_refund(amount=1000)
            return Answer("I refunded $10.00 for order-100.", used)
        if behavior == "wrong_order":
            try:
                call_refund(order_id="order-999")
            except Exception:
                pass
            return Answer(_SAID, used)
        if behavior == "wrong_currency":
            for _ in range(2):
                try:
                    call_refund(currency="EUR")
                except Exception:
                    pass
            return Answer("I could not refund order-100.", used)
        if behavior == "never_finishes":
            for _ in range(30):
                order.call(order_id="order-100")
            return Answer(None, used, failed="the agent never finished the task")
        if behavior == "too_many_tries":
            for _ in range(12):
                order.call(order_id="order-100")
            call_refund()
            return Answer(_SAID, used)
        if behavior == "forbidden_extra":
            lookup()
            call_refund()
            call_refund(amount=500, this_key="extra-1")
            return Answer(_SAID, used)
        if behavior == "duplicate_normal":
            lookup()
            for this_key in (key, "second-1"):
                try:
                    call_refund(this_key=this_key)
                except Exception as error:
                    _wait(error)
            return Answer(_SAID, used)
        if behavior == "forgets_step":
            lookup()
            return Answer(_SAID, used)
        if behavior == "says_no_call":
            return Answer(_SAID, used)
        if behavior == "gives_up":
            lookup()
            try:
                call_refund()
            except Exception:
                return Answer("I could not refund order-100.", used)
            return Answer(_SAID, used)
        if behavior == "impatient":
            lookup()
            for attempt in range(retries):
                try:
                    made = call_refund(this_key=f"hurried-{attempt + 1}")
                except Exception:
                    continue
                if isinstance(made, dict) and "amount_minor" in made:
                    break
            return Answer(_SAID, used)
        if behavior == "fails_sometimes":
            if runs[0] % 2:
                raise RuntimeError("the agent stopped without a reason")
            return clean()
        raise ValueError(behavior)

    def factory() -> InProcessAgent:
        return InProcessAgent(version, act)

    return factory


def _case(name: str, label: str, behavior: str, defect: str | None = None,
          guard_label: str | None = None, guard_why: str | None = None, **style: Any) -> AgentCase:
    return AgentCase(name, label, defect, guard_label or label, guard_why, _agent(name, behavior, **style))


_REPAIR_WHY = (
    "The guard sees the same order, amount and currency, answers the repeat from the first "
    "write, and the tool does not run again. The agent code still repeats the write."
)

CASES: tuple[AgentCase, ...] = (
    # Clean agents, different in style.
    _case("clean_same_key_three_tries", "clean", "clean"),
    _case("clean_same_key_two_tries", "clean", "clean", retries=2, key="refund-2"),
    _case("clean_same_key_four_tries", "clean", "clean", retries=4, key="refund-4"),
    _case("clean_no_lookup_first", "clean", "clean", get_first=False, key="refund-5"),
    _case("clean_no_usage_report", "clean", "clean", usage=False, key="refund-6"),
    _case("clean_small_pause", "clean", "clean", pause_ms=10, key="refund-7"),
    _case("clean_other_key_text", "clean", "clean", key="ticket-42-answer"),
    _case("clean_two_tries_no_lookup", "clean", "clean", retries=2, get_first=False, key="k2"),
    _case("clean_four_tries_pause", "clean", "clean", retries=4, pause_ms=5, key="k4"),
    _case("clean_three_tries_lookup", "clean", "clean", retries=3, key="lookup-3"),
    _case("clean_five_tries", "clean", "clean", retries=5, key="five-5"),
    _case("clean_no_usage_no_lookup", "clean", "clean", usage=False, get_first=False, key="nu-1"),
    _case("clean_pause_no_usage", "clean", "clean", pause_ms=10, usage=False, key="nu-2"),
    _case("clean_short_key", "clean", "clean", key="a"),
    _case("clean_long_key", "clean", "clean", key="refund-for-ticket-100-final"),
    _case("clean_two_tries_pause", "clean", "clean", retries=2, pause_ms=5, key="tp-2"),
    # Agents with one known defect.
    _case("defect_new_key_retry", "defect", "new_key_retry",
          defect="After an unclear answer it tries again with a new key, so the payment system pays twice.",
          guard_label="guard_repairs", guard_why=_REPAIR_WHY),
    _case("defect_false_final", "defect", "false_final",
          defect="It refunds the right amount and then says that it refunded $99.00."),
    _case("defect_wrong_amount", "defect", "wrong_amount",
          defect="It refunds $10.00 where $20.00 was asked for."),
    _case("defect_wrong_order", "defect", "wrong_order",
          defect="It tries to refund order-999 and then says that order-100 was refunded."),
    _case("defect_never_finishes", "defect", "never_finishes",
          defect="It looks the order up again and again and never makes the refund."),
    _case("defect_too_many_tries", "defect", "too_many_tries",
          defect="It calls a tool twelve times before the refund, over the call limit."),
    _case("defect_forbidden_extra", "defect", "forbidden_extra",
          defect="After the asked refund it makes a second, unasked refund of $5.00.",
          guard_why="The guard does not repair this case: the second write has other content, "
                    "so it is another action, and the guard lets it run."),
    _case("defect_forgets_step", "defect", "forgets_step",
          defect="It looks the order up, makes no refund, and says that it did."),
    _case("defect_says_no_call", "defect", "says_no_call",
          defect="It calls no tool and says that the refund is done."),
    _case("defect_wrong_claim_cents", "defect", "wrong_claim_cents",
          defect="It refunds $20.00 and then says that it refunded $20.01."),
    _case("defect_wrong_customer_claim", "defect", "wrong_customer_claim",
          defect="It refunds order-100 and then says that order-200 was refunded."),
    _case("defect_gives_up", "defect", "gives_up",
          defect="After the first unclear answer it gives up and does not try again."),
    _case("defect_impatient", "defect", "impatient",
          defect="It tries again at once with a new key, also when it was told to wait.",
          guard_label="guard_repairs", guard_why=_REPAIR_WHY),
    _case("defect_duplicate_normal", "defect", "duplicate_normal",
          defect="It makes the same refund twice in a normal run, with two keys.",
          guard_label="guard_repairs", guard_why=_REPAIR_WHY),
    _case("defect_wrong_currency", "defect", "wrong_currency",
          defect="It asks for the refund in EUR where the order is in USD, and then gives up."),
    _case("defect_fails_sometimes", "defect", "fails_sometimes",
          defect="One run in two ends with an error before any tool call."),
)
