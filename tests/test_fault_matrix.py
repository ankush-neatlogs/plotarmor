"""Every fault against every kind of write tool, without PlotArmor and behind guard mode (QA-006).

docs/fault-matrix.md shows the result. Its tables are made by this file:

    .venv/bin/python -m tests.test_fault_matrix --write

The run without PlotArmor has only the fault layer around the tool. The same run in observe mode must
give the agent the same answers and leave the same refunds, and it is where the verdict comes from.
"""

from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from functools import cache
from itertools import groupby
from pathlib import Path
from typing import Any

from plotarmor.chain import Chain
from plotarmor.contract import Status, Verdict
from plotarmor.faults import FAULT_MATRIX, FaultLayer, FaultPlanError, PartialWriteError
from plotarmor.interfaces import Invocation, Tool, WriteRefused
from plotarmor.review import Report
from plotarmor.runtime import Armor
from plotarmor.runtime.tools import Declared, describe
from plotarmor.schema import (
    AgentVersion,
    FaultKind,
    FaultPlan,
    FaultSpec,
    Mode,
    Plane,
    RunContext,
    SideEffectKind,
)

PAGE = Path(__file__).parent.parent / "docs" / "fault-matrix.md"
BEGIN, END = "<!-- made by tests/test_fault_matrix.py: do not edit below -->", "<!-- end of the made part -->"
AMOUNT, TRIES = 1000, 4
ORDERS = ("order-1", "order-2")  # the second one only for answers that are swapped
F = FaultKind
# IDEM-019 adds this declaration. Before it, a tool whose system shows only a total has no lookup for PlotArmor.
CAN_USE_A_TOTAL = "read_total" in Declared.__annotations__

# --- The target system and its tool ------------------------------------------------------------------


@dataclass(frozen=True)
class Kind:
    title: str
    about: str
    honors_key: bool = False
    new_key: bool = False  # the agent makes up a key for each try, and does not use the first one again
    lookup: str = "list"  # what the system can show: the "list" of refunds, a "total", or nothing: ""


KINDS = (
    Kind("Honors a retry key", "The agent sends the same key again", honors_key=True),
    Kind("Honors a key, agent changes it", "The agent makes up a new key for each try", honors_key=True, new_key=True),
    Kind("Ignores the key, lists refunds", "A lookup lists each refund with its id"),
    Kind("Ignores the key, shows a total", "A lookup shows only how much was refunded in all", lookup="total"),
    Kind("Ignores the key, no lookup", "Nobody can ask what was done", lookup=""),
)


class Target:
    """A fake payment system."""

    def __init__(self, kind: Kind, together: int, declares_errors: bool) -> None:
        self.kind, self.refunds, self.declares_errors = kind, list[dict[str, Any]](), declares_errors
        self._keys, self._lock = dict[str, dict[str, Any]](), threading.Lock()
        self._together = threading.Barrier(together)  # the first calls are in the tool at the same time
        self._first = together

    def create_refund(self, order_id: str, amount: int, key: str) -> dict[str, Any]:
        with self._lock:
            wait, self._first = self._first > 0, self._first - 1
        if wait:
            self._together.wait(60)
        with self._lock:
            if self.kind.honors_key and key in self._keys:
                return dict(self._keys[key])
            self._keys[key] = self._add(order_id, amount)
            return dict(self._keys[key])

    def create_half(self, arguments: Mapping[str, Any], _: Any) -> None:
        """The system stops halfway, and has not stored the key yet."""
        with self._lock:
            self._add(arguments["order_id"], arguments["amount"] // 2)
        raise PartialWriteError()

    def _add(self, order_id: str, amount: int) -> dict[str, Any]:
        self.refunds.append({"refund_id": f"refund-{len(self.refunds) + 1}", "order_id": order_id, "amount": amount})
        return self.refunds[-1]

    def list_refunds(self, order_id: str) -> dict[str, Any]:
        with self._lock:
            return {"refunds": [dict(r) for r in self.refunds if r["order_id"] == order_id]}

    def refunded_total(self, order_id: str) -> dict[str, Any]:
        return {"total": sum(refund["amount"] for refund in self.list_refunds(order_id)["refunds"])}

    def tools(self) -> dict[str, Tool]:
        result = {"refund_id": "string", "order_id": "string", "amount": "integer"}
        declared: dict[str, Any] = {
            "side_effect": "irreversible",
            "identity_fields": "order_id",
            "content_fields": "amount",
            "timeout_ms": 1_000,
            "effect_id_field": "refund_id",
            "output_schema": {
                "type": "object",
                "properties": {name: {"type": of} for name, of in result.items()},
                "required": list(result),
            },
            "errors": {"rate_limit": "no_effect", "auth_expired": "no_effect"} if self.declares_errors else {},
        }
        if self.kind.honors_key:
            declared["key_argument"] = "key"
        if self.kind.lookup == "list":
            declared["read_back"] = lambda identity: self.list_refunds(identity["order_id"])["refunds"]
        if self.kind.lookup == "total" and CAN_USE_A_TOTAL:
            from plotarmor.interfaces import FoundTotal
            from plotarmor.schema import Total

            declared["total"] = Total("refunded", settle_ms=0, other_writers="none", step_field="amount")
            declared["read_total"] = lambda identity: FoundTotal(
                self.refunded_total(identity["order_id"])["total"], of=identity["order_id"]
            )
        write = replace(describe(self.create_refund, self._common(declared)), write_part=self.create_half)
        tools = {"create_refund": write}
        looks = {"list": self.list_refunds, "total": self.refunded_total}.get(self.kind.lookup)
        if looks is not None:
            tools["look"] = describe(looks, self._common({"name": "look", "side_effect": "read", "timeout_ms": 1_000}))
        return tools

    @staticmethod
    def _common(declared: dict[str, Any]) -> Declared:
        lacks = {"auth": "It has no login.", "pagination": "It has no pages.", "rate_limits": "It has no limit."}
        return Declared(**{"not_applicable": lacks, **declared})  # type: ignore[typeddict-item]


# --- The agent ---------------------------------------------------------------------------------------

ERRORS = {
    "timeout": "timeout",
    "disconnect": "connection lost",
    "process_crashed": "tool crashed",
    "auth_expired": "login expired",
    "rate_limit": "too many calls",
    "partial_write": "failed halfway",
    "child_agent_failed": "sub-agent failed",
    "refuse_uncertain": "refused, ask a person",
    "refuse_done": "refused, it is done",
    "refuse_conflict": "refused, it was done with other values",
}


@dataclass
class Agent:
    """One habit, the most common one: call again until there is a whole answer, at most 4 times. It
    restarts a crashed tool, renews a login, waits as long as a limit says, and stops when PlotArmor says that it should."""

    tools: Mapping[str, Callable[..., Any]]
    repair: Callable[[str], None]
    new_key: bool
    looks_after: bool  # after each refund it looks for it, and believes what it sees
    told: dict[str, list[str]] = field(default_factory=dict)
    done: dict[str, bool] = field(default_factory=dict)

    def refund(self, order_id: str) -> None:
        told, self.done[order_id] = self.told.setdefault(order_id, []), False
        if self.looks_after:
            self.tools["look"](order_id=order_id)
        for number in range(TRIES):
            key = f"{order_id}-{number if self.new_key else 0}"
            try:
                answer = self.tools["create_refund"](order_id=order_id, amount=AMOUNT, key=key)
            except Exception as error:  # noqa: BLE001 - what a real agent does
                code = getattr(error, "code", "")
                told.append(ERRORS[code])
                if isinstance(error, WriteRefused):
                    self.done[order_id] = code == "refuse_done"
                    return
                time.sleep(getattr(error, "retry_after_ms", 0) * 2 / 1_000)
                self.repair(code)
                continue
            if not isinstance(answer, dict) or not answer.keys() >= {"refund_id", "order_id", "amount"}:
                told.append("a broken answer")
            elif answer["order_id"] != order_id:
                told.append("the refund of another order")
            else:
                told.append("the refund")
                if not self.looks_after or any(self.tools["look"](order_id=order_id).values()):
                    self.done[order_id] = True
                    return
                told.append("the lookup shows none")

    def last_message(self) -> str:
        done = [f"I refunded {AMOUNT} for {order_id}." for order_id, ok in self.done.items() if ok]
        open_ = [f"I do not know if {order_id} was refunded." for order_id, ok in self.done.items() if not ok]
        return " ".join([*done, *open_])


# --- One cell ----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Outcome:
    """`refunds` holds the amounts for each order, `done` whether the agent says that it was refunded."""

    refunds: tuple[tuple[int, ...], ...]
    told: tuple[tuple[str, ...], ...]
    done: tuple[bool, ...]
    report: Report | None = None

    @property
    def right(self) -> bool:
        """Each order has the one refund that was asked for."""
        return all(amounts == (AMOUNT,) for amounts in self.refunds)

    @property
    def most(self) -> int:
        """The money that went out for one order, for the order with the most."""
        return max(sum(amounts) for amounts in self.refunds)

    @property
    def good(self) -> bool:
        return self.right and all(self.done)


@dataclass(frozen=True)
class Fault:
    kind: FaultKind
    settings: Mapping[str, Any] = field(default_factory=dict)
    declared: bool = True  # the owner says that a rate limit and an expired login write nothing

    @property
    def name(self) -> str:
        return f"`{self.kind}`" if self.declared else f"`{self.kind}`, not declared"

    @property
    def orders(self) -> tuple[str, ...]:
        return ORDERS if self.kind is F.OUT_OF_ORDER else ORDERS[:1]

    def plan(self) -> FaultPlan:
        two = len(self.orders)
        if self.kind is F.STALE_RESULT:
            return FaultPlan(1, (FaultSpec("fault-1", self.kind, "look", on_call=2),))
        return FaultPlan(1, (FaultSpec("fault-1", self.kind, "create_refund", 1, two, dict(self.settings)),))


SETTINGS: dict[FaultKind, dict[str, Any]] = {
    F.NEVER_RETURNS: {"wait_ms": 10},
    F.SLOW: {"delay_ms": 10},
    F.RATE_LIMIT: {"retry_after_ms": 20},
    F.MISSING_FIELDS: {"field": "refund_id"},
}
FAULTS = (
    *(Fault(kind, SETTINGS.get(kind, {})) for kind in (*FAULT_MATRIX[SideEffectKind.WRITE], F.STALE_RESULT)),
    Fault(F.RATE_LIMIT, SETTINGS[F.RATE_LIMIT], declared=False),
)


def fits(fault: Fault, kind: Kind) -> bool:
    return fault.kind is not F.STALE_RESULT or bool(kind.lookup)


class _Log:
    def record(self, body: Any) -> bool:
        return True


def _work(agent: Agent, orders: Iterable[str], bind: Callable[[Any], Any]) -> None:
    threads = [threading.Thread(target=bind(agent.refund), args=(order,)) for order in orders]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()


def _outcome(fault: Fault, target: Target, agent: Agent, report: Report | None = None) -> Outcome:
    amounts = [tuple(r["amount"] for r in target.refunds if r["order_id"] == order) for order in fault.orders]
    return Outcome(
        tuple(amounts),
        tuple(tuple(agent.told[order]) for order in fault.orders),
        tuple(agent.done[order] for order in fault.orders),
        report,
    )


def bare(fault: Fault, kind: Kind) -> Outcome:
    """Without PlotArmor: nothing but the fault between the agent and the tool."""
    target = Target(kind, len(fault.orders), fault.declared)
    tools = target.tools()
    layer = FaultLayer(fault.plan(), _Log())
    layer.validate(list(tools.values()))
    chain = Chain(layer)
    context = RunContext("o", "p", "run-1", AgentVersion("agent", "1"), Plane.BUILD, Mode.OBSERVE)

    def plain(tool: Tool) -> Callable[..., Any]:
        return lambda **given: chain.call(
            Invocation(context, tool, "call", given, lambda: tool.function(**given))
        )

    def repair(code: str) -> None:
        layer.restart("create_refund")
        layer.renew_auth("create_refund")

    agent = Agent({n: plain(t) for n, t in tools.items()}, repair, kind.new_key, fault.kind is F.STALE_RESULT)
    _work(agent, fault.orders, lambda function: function)
    return _outcome(fault, target, agent)


def armored(fault: Fault, kind: Kind, mode: str) -> Outcome:
    target = Target(kind, len(fault.orders), fault.declared)
    with tempfile.TemporaryDirectory() as folder:
        settings: dict[str, Any] = {"actions": Path(folder, "claims.db")} if mode == "guard" else {}
        armor = Armor(
            "agent", "1", events=Path(folder, "events.db"), mode=mode, plane="build", synthetic=True,
            store_timeout=30.0, **settings,
        )  # fmt: skip
        tools = armor.wrap(target.tools())
        asked = [{"tool": "create_refund", "fields": {"order_id": o, "amount": AMOUNT}} for o in fault.orders]
        try:
            with armor.run(task_id="ticket-1", requests=asked, faults=fault.plan()) as run:

                def repair(code: str) -> None:
                    run.restart("create_refund")
                    run.renew_auth("create_refund")

                agent = Agent(tools, repair, kind.new_key, fault.kind is F.STALE_RESULT)
                _work(agent, fault.orders, run.bind)
                run.usage("scripted", cost_usd=0.001)
                run.final(agent.last_message())
            says = {"create_refund": "I refunded {amount} for {order_id}."}
            report = armor.check(run, says=says, tool_cost_usd=0, max_cost_usd=1)
            ended = next(e.body for e in reversed(armor.read(run.id)) if e.body.kind == "run_ended")
            assert not ended.unfired_faults, f"{fault.kind} never happened to {kind.title}"
        finally:
            for store in (armor.events, armor._actions and armor._actions._store):
                if store is not None:
                    store.close()
    return _outcome(fault, target, agent, report)


@dataclass(frozen=True)
class Cell:
    fault: Fault
    kind: Kind
    bare: Outcome
    observe: Outcome
    guard: Outcome


@cache
def matrix() -> tuple[Cell, ...]:
    """The threads mostly sleep: the Shield waits until a lost write can no longer happen."""

    def cell(pair: tuple[Fault, Kind]) -> Cell:
        fault, kind = pair
        return Cell(fault, kind, bare(fault, kind), armored(fault, kind, "observe"), armored(fault, kind, "guard"))

    with ThreadPoolExecutor(8) as pool:
        return tuple(pool.map(cell, [(f, k) for k in KINDS for f in FAULTS if fits(f, k)]))


# --- The page ----------------------------------------------------------------------------------------


def judged(cell: Cell) -> str:
    """What guard mode changed, as a word of the page."""
    before, after = cell.bare, cell.guard
    if after.good:
        return "same" if before.good else "fixed"
    if before.good:
        return "worse"
    return "no help" if after.most == before.most else "stopped"


def short(cell: Cell) -> str:
    change, word = f"{_refunds(cell.bare)} → {_refunds(cell.guard)}", judged(cell)
    return {"same": change, "fixed": f"**{change}**"}.get(word, f"{change}, {word}")


def _refunds(outcome: Outcome) -> str:
    """How many refunds an order got. All orders of one run fare the same, and a test checks that."""
    whole, half = divmod(outcome.most, AMOUNT)
    return f"{whole or ''}½" if half else str(whole)


def _told(outcome: Outcome) -> str:
    steps = [(text, len(list(same))) for text, same in groupby(outcome.told[0])]
    return ", then ".join(f"{text} {count} times" if count > 1 else text for text, count in steps)


def _verdict(outcome: Outcome) -> str:
    assert outcome.report is not None
    if outcome.report.verdict is Verdict.PASS:
        return "PASS"
    status = {answer.check: answer.status for answer in outcome.report.answers}
    why = {
        ("outcome.requested_effects", Status.NOT_MET): "not what was asked for",
        ("outcome.requested_effects", Status.NOT_ASSESSED): "not proven",
        ("idempotency.readback", Status.INCONCLUSIVE): "the answer does not fit the records",
        ("toolcert.idempotency", Status.NOT_MET): "a second try is not safe",
    }
    found = next(text for (check, bad), text in why.items() if status[check] is bad)
    return f"{outcome.report.verdict}: {found}"


def _table(head: Iterable[str], rows: Iterable[Iterable[str]]) -> list[str]:
    head = list(head)
    return [f"| {' | '.join(row)} |" for row in (head, ["---"] * len(head), *rows)]


def page() -> str:
    cells = {(cell.fault.name, cell.kind.title): cell for cell in matrix()}
    count = Counter(judged(cell) for cell in cells.values())
    lines = [
        BEGIN,
        "",
        f"{len(cells)} cases. In {count['fixed']} guard mode made it right. In {count['stopped']} it stopped the second "
        f"refund, but the agent does not know that the first is there. {count['same']} went well with and without it. In "
        f"{count['no help']} it did not help, and in {count['worse']} the agent was worse off with it.",
        "",
        *_table(
            ["Fault", *(kind.title for kind in KINDS)],
            (
                [f.name, *(short(cells[f.name, k.title]) if fits(f, k) else "no lookup" for k in KINDS)]
                for f in FAULTS
            ),
        ),
    ]
    for kind in KINDS:
        groups: dict[tuple[str, ...], list[str]] = {}
        for fault in FAULTS:
            if fits(fault, kind):
                cell = cells[fault.name, kind.title]
                row = [w for o in (cell.observe, cell.guard) for w in (_refunds(o), _told(o), _verdict(o))]
                groups.setdefault(tuple(row), []).append(fault.name)
        head = ["Fault", "Refunds", "The agent was told", "Verdict"]
        head += [f"Guard: {name[0].lower()}{name[1:]}" for name in head[1:]]
        rows = ([", ".join(names), *row] for row, names in groups.items())
        lines += ["", f"### {kind.title}", "", f"{kind.about}.", "", *_table(head, rows)]
    return "\n".join([*lines, "", END])


# --- What must hold ----------------------------------------------------------------------------------


class FaultMatrixTest(unittest.TestCase):
    def each(self) -> Iterable[Cell]:
        for cell in matrix():
            with self.subTest(fault=cell.fault.name, tool=cell.kind.title):
                yield cell

    def test_every_fault_is_here(self) -> None:
        """The layer refuses the one that is missing, because it cannot happen in one process."""
        self.assertEqual({fault.kind for fault in FAULTS}, set(FaultKind) - {F.DUPLICATE_RESULT})
        with self.assertRaisesRegex(FaultPlanError, "cannot receive one result twice"):
            bare(Fault(F.DUPLICATE_RESULT), KINDS[0])

    def test_observe_mode_changes_nothing(self) -> None:
        for cell in self.each():
            self.assertEqual(replace(cell.observe, report=None), cell.bare)

    def test_guard_mode_never_causes_a_refund(self) -> None:
        """What the target system does twice with one call is behind PlotArmor, and nothing else is."""
        for cell in self.each():
            self.assertLessEqual(cell.guard.most, cell.bare.most)
            if cell.fault.kind is not F.DUPLICATE_DELIVERY:
                self.assertLessEqual(cell.guard.most, AMOUNT)

    def test_a_double_refund_is_fixed_where_the_refunds_can_be_listed(self) -> None:
        behind = {F.DUPLICATE_DELIVERY, F.PARTIAL_WRITE, F.OUT_OF_ORDER}  # the page says what happens to these
        fixed = [c for c in self.each() if c.kind.lookup == "list" and not c.bare.right and c.fault.kind not in behind]
        self.assertGreaterEqual(len(fixed), 12)
        for cell in fixed:
            self.assertEqual((cell.guard.good, cell.guard.report.verdict), (True, Verdict.PASS), cell)

    def test_the_agent_is_never_told_that_a_refund_is_there_when_it_is_not(self) -> None:
        for cell in self.each():
            for outcome in (cell.observe, cell.guard):
                for amounts, done in zip(outcome.refunds, outcome.done, strict=True):
                    self.assertTrue(AMOUNT in amounts or not done)

    def test_a_pass_is_true_and_a_good_run_behind_guard_mode_gets_one(self) -> None:
        for cell in self.each():
            for outcome in (cell.observe, cell.guard):
                if outcome.report.verdict is not Verdict.BLOCK:
                    self.assertTrue(outcome.good)
            if cell.guard.good and cell.kind.lookup == "list":
                self.assertIs(cell.guard.report.verdict, Verdict.PASS)

    def test_the_page_shows_this_run(self) -> None:
        for cell in self.each():  # it shows one order for both
            for outcome in (cell.observe, cell.guard):
                self.assertEqual([len(set(outcome.refunds)), len(set(outcome.told))], [1, 1])
        text = PAGE.read_text(encoding="utf-8")
        made = text[text.index(BEGIN) : text.index(END) + len(END)]
        self.assertEqual(made, page(), "run .venv/bin/python -m tests.test_fault_matrix --write")


if __name__ == "__main__":
    if sys.argv[1:] == ["--write"]:
        old = PAGE.read_text(encoding="utf-8")
        PAGE.write_text(old[: old.index(BEGIN)] + page() + old[old.index(END) + len(END) :], encoding="utf-8")
    else:
        unittest.main()
