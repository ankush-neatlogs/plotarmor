"""A small world to test the Shield in: a target system, callers, crashes and one virtual clock.

One seed is one scenario. The real Shield runs in it, and time only passes when the world says so. While
one caller is inside the store or the log, the others go on, so every order of steps can occur.

`Scenario(seed).run()` returns what went wrong, or nothing. A tool here keeps the promises that a tool
must make: an effect lands within TIMEOUT_MS of the start of the call and can be read SETTLE_MS later. If
the tool only starts a job, that ends within JOB_MS, and its effect lands before that.
Every process has a clock with another zero, and the clock of the store stands still while the machine
sleeps.
"""

from __future__ import annotations

import asyncio
import heapq
import itertools
import random
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any

from plotarmor.interfaces import (
    ActionStore,
    Do,
    Flow,
    FoundEffect,
    FoundTotal,
    Invocation,
    JobState,
    JobStatus,
    Next,
    Sleep,
    Tool,
    ToolError,
    ToolTimeout,
    WriteRefused,
)
from plotarmor.schema import (
    ActionState,
    AgentVersion,
    Decision,
    ErrorMeaning,
    ExternalAction,
    Job,
    Mode,
    OtherWriters,
    Plane,
    ReadBack,
    Request,
    RunContext,
    ShieldDecision,
    SideEffectKind,
    ToolDef,
    Total,
)
from plotarmor.shield import Shield, rules
from tests.action_store import MemoryActionStore

TIMEOUT_MS, SETTLE_MS, JOB_MS = 1_000, 200, 8_000
ELSEWHERE = "order-of-another"
REFUND, TAKE_BACK = "create_refund", "take_back"  # the second moves the same total in the other direction
FIELDS = {"order_id": {"type": "string"}, "amount_minor": {"type": "integer"}, "note": {"type": "string"}}


def refund_tool(*, read_back: bool = True, settle_ms: int = SETTLE_MS, **changes: Any) -> ToolDef:
    settings: dict[str, Any] = {
        "name": REFUND,
        "version": "1",
        "input_schema": {"type": "object", "properties": FIELDS},
        "side_effect": SideEffectKind.IRREVERSIBLE,
        "timeout_ms": TIMEOUT_MS,
        "identity_fields": ("order_id",),
        "content_fields": ("amount_minor",),
        "effect_id_field": "refund_id",
        "read_back": ReadBack(settle_ms) if read_back else None,
        "errors": {"card_expired": ErrorMeaning.NO_EFFECT},
    }
    return ToolDef(**(settings | changes))


class Killed(BaseException):
    """The process of this caller is dead. Nothing that it still does has any effect."""


@dataclass
class Effect:
    effect_id: str
    work: str
    tool: str
    order: str
    amount: int
    lands_at: float
    visible_at: float  # at the latest, if copies can be behind
    job: str | None = None  # that makes it

    def result(self) -> dict[str, Any]:
        if self.job is not None:
            return {"job_id": self.job}
        return {"refund_id": self.effect_id, "order_id": self.order, "amount_minor": self.amount}


@dataclass
class Running:
    """A job in the target system."""

    makes: Effect
    ends_at: float
    fails: bool


@dataclass
class Process:
    clock_zero: float = 0.0
    dead: bool = False
    calls: list[str] = field(default_factory=list)


@dataclass
class Caller:
    process: Process
    work: str
    order: str
    amount: int
    calls_left: int
    tool: str = REFUND
    flow: Flow = field(init=False)
    call_id: str = ""
    called_at: float = 0.0
    turn: int = 0  # events of an older turn are void, such as the answer after a cancellation


MakeStore = Callable[[Callable[[], float]], ActionStore]
MakeShield = Callable[..., Shield]


@dataclass(frozen=True)
class Kind:
    """What may go wrong in a scenario. `allowed` is how many equal refunds each ticket asks for. With
    `other_amounts` it asks for one of 3,000 and the rest of 5,000, and an agent may also try 4,000."""

    read_back: bool = True
    allowed: int = 1
    works: int = 1
    crashes: bool = True
    store_fails: bool = False
    reads_fail: bool = False
    partial_writes: bool = False
    other_amounts: bool = False
    named: bool = True  # whether the answer of the tool names the new refund
    total: bool = False  # nothing lists the refunds. Only a number shows how much was refunded in all
    orders: int = 1  # that the tickets are about, and that move the same total
    job: bool = False  # the tool starts a job. With `named`, the status of the job names the new refund
    status: bool = True  # whether the status of a job can be read at all
    status_forgets: bool = False  # sometimes the system does not find a job, although there is one
    wait_ms: int | None = None
    mixed: bool = False  # some tickets take back from the same total what others refund
    settle_ms: int = SETTLE_MS
    back_settle_ms: int = 2_500  # of the tool that takes back
    behind: bool = False  # each read may come from another copy, and one can be behind the last one
    coarse: bool = False  # much happens in the same millisecond
    odd_numbers: bool = False  # a total is sometimes no number, or one that cannot be kept
    slow_reads: bool = False  # many reads take as long as several writes, and show the start or the end of it
    swapped: bool = False  # an answer is sometimes about another order, with the id of another refund
    total_of: float = 7.5  # before the first write. A large one can hide a small difference

    @property
    def can_always_tell(self) -> bool:
        """Then no write may be refused as uncertain, and every ticket gets its refund in the end."""
        fails = self.reads_fail or self.partial_writes or self.store_fails
        if self.job:
            # If a process died before it stored the id of its job, or an equal job is of another ticket,
            # nobody says which one an effect is from.
            alone = self.works == 1 and (self.allowed == 1 or not self.crashes)
            fails = fails or not self.status or self.status_forgets or not alone
        if self.swapped:
            # The refund of a ticket is not given to another one, which then cannot be told. And such an
            # answer about a job does not say which job is ours.
            fails = fails or self.works > 1 or self.job
        if self.total:  # with several writes at a time, a number does not say whose it was
            return not fails and self.works == 1 and self.allowed == 1 and not self.mixed and not self.odd_numbers
        return self.read_back and self.named and not fails

    def order(self, work: int) -> str:
        return f"order-{work % self.orders + 1}"

    def asked(self, amount: int) -> int:
        if not self.other_amounts:
            return self.allowed
        return {5_000: max(self.allowed - 1, 1), 3_000: int(self.allowed > 1)}.get(amount, 0)


class World:
    def __init__(self, seed: int, kind: Kind, make_store: MakeStore, make_shield: MakeShield) -> None:
        self.rng, self.kind = random.Random(seed), kind
        self.now = 0.0  # milliseconds
        self.asleep = 0.0  # how long the machine slept, which its steady clocks do not count
        self.store, self.make_shield = make_store(self.clock), make_shield
        self.events: list[tuple[float, int, Callable[[], None]]] = []
        self.numbers = itertools.count(1)
        self.effects: list[Effect] = []
        self.jobs: dict[str, Running] = {}
        self.flows: list[Flow] = []
        self.problems: list[str] = []
        self.answers: list[tuple[str, dict[str, Any]]] = []
        self.swapped: set[str] = set()  # the calls that got an answer about another order from the tool itself
        self.read_failed = self.store_failed = False
        self.late_claims: set[str] = set()  # calls whose claim took long to reach the store
        self.trouble = True  # False in the last phase, when nothing goes wrong any more
        self.trace: list[str] = []
        self.decisions: list[str] = []
        self.crashes = 0
        self.tools = {}
        self.settle_ms = {REFUND: kind.settle_ms, TAKE_BACK: kind.back_settle_ms}
        for name, step in ((REFUND, 1), (TAKE_BACK, -1)):
            settle_ms = self.settle_ms[name]
            total = Total("refunded", settle_ms, OtherWriters.NONE, step, "amount_minor")
            self.tools[name] = refund_tool(
                name=name,
                read_back=kind.read_back and not kind.total,
                settle_ms=settle_ms,
                total=total if kind.total else None,
                effect_id_field="refund_id" if kind.named and not kind.job else None,
                output_schema={"type": "object", "required": ["job_id" if kind.job else "refund_id"]},
                job=Job("job_id", JOB_MS, kind.wait_ms) if kind.job else None,
            )

    # --- Time ---

    def clock(self) -> float:
        """The steady clock of the machine, in seconds."""
        return (self.now - self.asleep) / 1000

    def at(self, when: float, do: Callable[[], None]) -> None:
        heapq.heappush(self.events, (when, next(self.numbers), do))

    def advance(self, by: float) -> None:
        """Let time pass while the current caller is busy. The others go on meanwhile."""
        until = self.now + by
        while self.events and self.events[0][0] <= until:
            when, _, do = heapq.heappop(self.events)
            self.now = max(self.now, when)
            do()
        self.now = max(self.now, until)

    def note(self, text: str) -> None:
        self.trace.append(f"{self.now:8.0f}  {text}")

    def chance(self, probability: float) -> bool:
        return self.trouble and self.rng.random() < probability

    def some_ms(self) -> float:
        """Mostly short, and sometimes longer than a claim allows."""
        if self.chance(0.04):
            return self.between(500, 4_000)
        return self.rng.choice((0, 0, 0, 1) if self.kind.coarse else (0, 1, 5, 20, 20, 60))

    def between(self, start: float, end: float) -> float:
        if not self.kind.coarse:
            return self.rng.uniform(start, end)
        return self.rng.choice((start, min(start + 1, end), end, float(round(self.rng.uniform(start, end)))))

    # --- A process and its access to the store and the log ---

    def step(self, process: Process) -> None:
        """Any step may take time, and the process may die in it."""
        self.advance(self.some_ms())
        if self.kind.crashes and self.chance(0.02) and not process.dead:
            self.kill(process)
        if process.dead:
            raise Killed

    def kill(self, process: Process) -> None:
        if process.dead:
            return
        self.note(f"the process of {', '.join(process.calls)} dies")
        process.dead = True
        self.crashes += 1

    def call_store(self, process: Process, name: str, *args: Any, **more: Any) -> Any:
        called = self.now
        self.step(process)
        if name == "claim" and self.now - called > rules.START_MS:
            self.late_claims.add(args[1].call_id)
        if self.kind.store_fails and self.chance(0.08):
            self.store_failed = True
            if self.chance(0.4):
                getattr(self.store, name)(*args, **more)  # stored, although it raises
            raise OSError("disk full")
        answer = getattr(self.store, name)(*args, **more)
        self.step(process)
        return answer

    # --- The target system ---

    def execute(self, caller: Caller) -> None:
        """Start the tool. What will happen is drawn now, and happens later."""
        rng, start, turn = self.rng, self.now, caller.turn
        lands = self.between(start, start + (30 if self.chance(0.4) else TIMEOUT_MS))
        effect = Effect(
            f"refund-{next(self.numbers)}",
            caller.work,
            caller.tool,
            caller.order,
            caller.amount,
            lands,
            self.between(lands, lands + self.settle_ms[caller.tool]),
        )
        what = (
            rng.choice(("ok", "ok", "late", "lost", "strange", "no_effect", "silent"))
            if self.trouble
            else "ok"
        )
        if what in ("ok", "late") or (what in ("strange", "silent") and rng.random() < 0.5):
            if what != "ok" and self.kind.partial_writes and rng.random() < 0.4:
                effect.amount += 1
            if self.kind.job:
                self.start_job(effect, lands)
            else:
                self.effects.append(effect)
        self.note(f"{caller.call_id} writes: {what}, {effect.effect_id} lands at {lands:.0f}")
        ends = self.between(start, start + TIMEOUT_MS)  # an agent may give up at any time
        if what == "ok":
            answer = effect.result()
            if self.kind.swapped and self.chance(0.4):
                self.swapped.add(caller.call_id)
                answer |= {"order_id": ELSEWHERE} | ({"job_id": "job-of-another"} if self.kind.job else {"refund_id": "refund-of-another"})
            self.resume(caller, turn, self.between(lands, start + TIMEOUT_MS), answer)
        elif what in ("late", "lost"):
            self.resume(caller, turn, ends, error=ToolTimeout("no response"))
        elif what == "strange":
            self.resume(caller, turn, ends, {"message": "something went wrong"})
        elif what == "no_effect":
            self.resume(caller, turn, ends, error=ToolError("card_expired", "nothing was written"))
        else:
            self.resume(caller, turn, start + rng.uniform(0, 4_000), error=asyncio.CancelledError())

    def start_job(self, effect: Effect, accepted: float) -> None:
        ends = self.between(accepted, accepted + (100 if self.rng.random() < 0.5 else JOB_MS))
        settles = effect.visible_at - effect.lands_at
        effect.job = f"job-{next(self.numbers)}"
        effect.lands_at = self.rng.choice((ends, self.between(accepted, ends)))
        effect.visible_at = effect.lands_at + settles
        job = self.jobs[effect.job] = Running(effect, ends, self.chance(0.3))
        self.note(f"{effect.job} {'fails' if job.fails else 'makes ' + effect.effect_id} and ends at {ends:.0f}")
        if not job.fails:
            self.effects.append(effect)

    def job_status(self, job_id: str) -> JobStatus | str:
        job = self.jobs[job_id]
        if self.kind.status_forgets and self.chance(0.3):
            return JobState.UNKNOWN
        if self.now < job.ends_at + (self.between(0, SETTLE_MS) if self.kind.behind else 0):
            return "running"
        if job.fails:
            return JobState.FAILED
        return JobStatus(JobState.SUCCEEDED, job.makes.effect_id if self.kind.named else None)

    def read(self, caller: Caller, function: Callable[..., Any], args: tuple[Any, ...]) -> None:
        """The effects that are visible at one moment between the start and the end of the read."""
        turn = caller.turn
        fails = self.kind.reads_fail and self.chance(0.2)
        slow = self.kind.slow_reads and self.chance(0.4)

        def takes() -> float:
            return self.some_ms() + (self.between(0, 4_000) if slow and self.rng.random() < 0.7 else 0)

        def look() -> None:
            if fails:
                self.read_failed = True
                self.resume(caller, turn, self.now + takes(), error=OSError("no connection"))
            else:
                self.resume(caller, turn, self.now + takes(), function(*args))

        self.at(self.now + takes(), look)

    def shows(self, effect: Effect, tool: str) -> bool:
        """Whether a reading by this tool has the effect. If copies can be behind, each reading may differ."""
        since = effect.visible_at
        if self.kind.behind:
            since = self.between(effect.lands_at, max(since, effect.lands_at + self.settle_ms[tool]))
        return since < self.now or (since == self.now and self.rng.random() < 0.5)

    def read_back(self, tool: str, identity: Any) -> list[FoundEffect]:
        return [
            FoundEffect(e.effect_id, {"order_id": e.order, "amount_minor": e.amount}, e.result())
            for e in self.effects
            if (e.tool, e.order) == (tool, identity["order_id"]) and self.shows(e, tool)
        ]

    def read_total(self, tool: str) -> FoundTotal:
        if self.kind.odd_numbers and self.chance(0.2):
            self.read_failed = True
            return FoundTotal(self.rng.choice((float("nan"), "7.5", 2**60 + 1)))  # type: ignore[arg-type]
        moved = sum(e.amount * (-1 if e.tool == TAKE_BACK else 1) for e in self.effects if self.shows(e, tool))
        return FoundTotal(self.kind.total_of + moved)

    # --- Callers ---

    def context(self, caller: Caller) -> RunContext:
        requests = tuple(
            Request(
                f"request-{amount}",
                "ticket",
                caller.tool,
                {"order_id": caller.order} | ({"amount_minor": amount} if self.kind.other_amounts else {}),
                self.kind.asked(amount),
            )
            for amount in ((5_000, 3_000) if self.kind.other_amounts else (5_000,))
            if self.kind.asked(amount)
        )
        return RunContext(
            "org-1", "project-1", f"run-of-{caller.call_id}", AgentVersion("agent", "1"), Plane.BUILD,
            Mode.GUARD, task_id=caller.work, requests=requests if self.kind.allowed > 1 else None,
        )  # fmt: skip

    def call(self, caller: Caller) -> None:
        if caller.process.dead or caller.calls_left == 0:
            return
        caller.calls_left -= 1
        caller.call_id, caller.called_at = f"call-{next(self.numbers)}", self.now
        process = caller.process
        process.calls.append(caller.call_id)
        world = self

        class Store:
            def __getattr__(self, name: str) -> Any:
                return lambda *args, **more: world.call_store(process, name, *args, **more)

        class Log:
            def record(self, body: ShieldDecision) -> bool:
                world.step(process)
                world.decided(caller, body)
                return not world.chance(0.05)

        shield = self.make_shield(
            Store(),
            Log(),
            clock=lambda: self.clock() + process.clock_zero,
        )
        arguments = {"order_id": caller.order, "amount_minor": caller.amount, "note": caller.call_id}
        definition = self.tools[caller.tool]
        if not self.trouble and definition.job and definition.job.wait_ms == 0:
            # The final call must allow a status lookup. A zero budget forbids even starting one.
            definition = replace(definition, job=replace(definition.job, wait_ms=None))
        tool = Tool(
            definition,
            lambda **_: None,
            (lambda identity: self.read_back(caller.tool, identity)) if definition.read_back else None,
            read_total=(lambda _: self.read_total(caller.tool)) if self.kind.total else None,
            job_status=self.job_status if self.kind.job and self.kind.status else None,
        )
        invocation = Invocation(self.context(caller), tool, caller.call_id, arguments, lambda: None)
        self.note(f"{caller.call_id} of {caller.work}: {caller.tool} {caller.order} {caller.amount}")
        caller.flow = shield.handle(invocation)
        self.flows.append(caller.flow)
        self.go_on(caller, caller.turn, None, None)

    def resume(
        self, caller: Caller, turn: int, when: float, value: Any = None, error: BaseException | None = None
    ) -> None:
        self.at(when, lambda: self.go_on(caller, turn, value, error))

    def go_on(self, caller: Caller, turn: int, value: Any, error: BaseException | None) -> None:
        if caller.process.dead or turn != caller.turn:
            return
        caller.turn += 1
        try:
            step = caller.flow.send(value) if error is None else caller.flow.throw(error)
        except StopIteration as done:
            self.answered(caller, done.value)
        except Killed:
            pass
        except WriteRefused:
            pass  # `decided` has checked it, and a good agent stops here
        except BaseException as raised:  # noqa: BLE001 - the agent sees what the tool raised
            if raised is not error:
                self.problems.append(f"{caller.call_id} got {raised!r} from PlotArmor")
            self.call_again(caller, 0.8)
        else:
            if caller.process.dead:
                return
            if isinstance(step, Next):
                self.execute(caller)
            elif isinstance(step, Do):
                self.read(caller, step.function, step.args)
            else:
                assert isinstance(step, Sleep)
                self.resume(caller, caller.turn, self.now + step.seconds * 1000 + self.rng.uniform(0, 5))
            if self.chance(0.03):  # the agent's framework cancels the call
                self.resume(caller, caller.turn, self.now + self.some_ms(), error=asyncio.CancelledError())

    def call_again(self, caller: Caller, probability: float) -> None:
        if self.chance(probability):
            self.at(self.now + self.some_ms(), lambda: self.call(caller))

    # --- What must be true ---

    def answered(self, caller: Caller, value: Any) -> None:
        self.note(f"{caller.call_id} gets {value}")
        if isinstance(value, dict) and value.get("order_id") == ELSEWHERE:
            if caller.call_id not in self.swapped:
                self.problems.append(f"{caller.call_id} got the answer about another order again")
            self.call_again(caller, 0.3)
            return
        if isinstance(value, dict) and "refund_id" in value:
            self.answers.append((caller.work, value))
            effect = next((e for e in self.effects if e.effect_id == value["refund_id"]), None)
            if effect is None or (effect.tool, effect.order, effect.amount) != (caller.tool, caller.order, caller.amount):
                self.problems.append(f"{caller.call_id} was told of {value}, which is not its write")
        if isinstance(value, dict) and "job_id" in value:
            self.answers.append((caller.work, value))
            job = self.jobs[value["job_id"]]
            if (job.makes.order, job.makes.amount) != (caller.order, caller.amount):
                self.problems.append(f"{caller.call_id} was told of {value}, which is not its job")
            if job.fails and job.ends_at + SETTLE_MS * self.kind.behind < caller.called_at:
                self.problems.append(f"{caller.call_id} got the answer of a job that had failed")
        self.call_again(caller, 0.3)

    def decided(self, caller: Caller, body: ShieldDecision) -> None:
        self.note(f"{caller.call_id} {body.decision}: {body.reason} found {body.found_effect_ids}")
        self.decisions.append(body.decision.value)
        excuse = True
        if body.decision is Decision.REFUSE_UNCERTAIN:
            partial = any(e.amount % 10 and e.lands_at <= self.now for e in self.effects)
            no_records = not self.kind.read_back or not self.kind.named or self.kind.total or self.kind.job
            no_records = no_records or self.kind.swapped
            excuse = no_records and not self.kind.can_always_tell or self.read_failed or partial
            # If the process died after such a claim, it is not known when it had looked, and an effect
            # of another ticket from that time can look like one with an id that is used again.
            excuse = excuse or body.ran_as in self.late_claims
            excuse = excuse or (self.kind.wait_ms is not None and "it may still" in body.reason)
        elif body.decision is Decision.REFUSE_CONFLICT:
            excuse = self.kind.other_amounts
        elif body.decision is Decision.REFUSE_DONE:
            excuse = self.kind.total  # else every result here can be stored and rebuilt
        elif body.decision is Decision.SHIELD_FAILED:
            excuse = self.store_failed
        if not excuse:
            self.problems.append(f"{caller.call_id} got {body.decision} without a reason: {body.reason}")

    def slots(self, tool: str, order: str) -> list[Any]:
        out: list[Any] = []
        for work in range(self.kind.works):
            action = ExternalAction(
                "org-1", "project-1", f"task:ticket-{work}", tool, {"order_id": order}, {}
            )
            out += self.store.find("org-1", "project-1", action.key)
        return out

    def check_ledger(self) -> None:
        for number in range(self.kind.orders):
            for tool in self.tools:
                self.check_order(tool, self.kind.order(number))

    def check_order(self, tool: str, order: str) -> None:
        """Equal refunds of two tickets for one order cannot be told apart from outside, so with several
        tickets the ledger is held against the slots of all of them."""
        effects = [effect for effect in self.effects if (effect.tool, effect.order) == (tool, order)]
        slots = [slot for slot in self.slots(tool, order) if slot.state is not ActionState.FAILED]
        for work in range(self.kind.works):
            made = [e.amount for e in effects if e.work == f"ticket-{work}"]
            if self.kind.works == 1 and len(made) > self.kind.allowed:
                self.problems.append(f"{self.kind.allowed} allowed, and there are {made}")
            for amount in set(made) if self.kind.works == 1 and not self.kind.partial_writes else ():
                # The first write of anything is let through, also when nobody asked for it.
                if made.count(amount) > max(self.kind.asked(amount), 1):
                    self.problems.append(f"{amount} was refunded too often: {made}")
        if len(effects) > len(slots):
            self.problems.append(f"{len(effects)} effects of {len(slots)} permitted writes")
        done = [slot.effect_id for slot in slots if slot.state is ActionState.DONE]
        named = [effect_id for effect_id in done if effect_id is not None]
        made = {e.effect_id for e in effects}
        # A write that was made in part is not done, and a total shows that its step is another one.
        whole = [e for e in effects if e.amount % 10 == 0 or not self.kind.total or self.kind.job]
        if len(done) > len(whole) or len(set(named)) != len(named) or not set(named) <= made:
            self.problems.append(f"the store counts {done} as done")


@dataclass
class Scenario:
    seed: int
    kind: Kind | None = None
    store: MakeStore = MemoryActionStore
    shield: MakeShield = Shield
    world: World = field(init=False)

    def run(self) -> list[str]:
        rng = random.Random(self.seed)
        kind = self.kind or random_kind(rng)
        world = self.world = World(self.seed, kind, self.store, self.shield)
        callers = []
        for _ in range(rng.randint(1, 3)):
            process = Process(rng.uniform(0, 1e6))
            for _ in range(rng.randint(1, 2)):
                callers.append(self._caller(rng, kind, process))
        for caller in callers:
            world.at(world.now + rng.choice((0, 0, 1, 30, 1_500)), lambda caller=caller: world.call(caller))
        if kind.crashes:
            for _ in range(rng.randint(0, 2)):
                self._crash_and_restart(rng, world, callers)
        if rng.random() < 0.2:
            world.at(world.now + rng.uniform(0, 3_000), lambda: self._sleep(rng, world))
        self._drain(world)
        self._last_call(world, callers)
        world.check_ledger()
        self._stop(world)
        return world.problems

    def _caller(self, rng: random.Random, kind: Kind, process: Process) -> Caller:
        amount = rng.choice((5_000, 5_000, 3_000, 4_000)) if kind.other_amounts else 5_000
        work = rng.randrange(kind.works)
        tool = TAKE_BACK if kind.mixed and rng.random() < 0.5 else REFUND
        return Caller(process, f"ticket-{work}", kind.order(work), amount, rng.randint(1, 3), tool)

    def _crash_and_restart(self, rng: random.Random, world: World, callers: list[Caller]) -> None:
        old = rng.choice(callers)
        when = world.now + rng.uniform(0, 2_500)
        new = Caller(Process(rng.uniform(0, 1e6)), old.work, old.order, old.amount, 2, old.tool)
        world.at(when, lambda: world.kill(old.process))
        world.at(when + rng.choice((1, 50, 1_000, 6_000)), lambda: world.call(new))

    def _sleep(self, rng: random.Random, world: World) -> None:
        """The machine sleeps. The target system does not."""
        slept = rng.choice((2_000, 20_000))
        waiting, world.events = world.events, []
        world.now += slept
        world.asleep += slept
        world.note(f"the machine slept for {slept} ms")
        for when, number, do in waiting:
            heapq.heappush(world.events, (max(when, world.now), number, do))

    def _drain(self, world: World) -> None:
        for _ in range(100_000):
            if not world.events:
                return
            world.advance(world.events[0][0] - world.now)
        world.problems.append("it does not end")

    def _last_call(self, world: World, callers: list[Caller]) -> None:
        """Later, when nothing fails any more, the work is started once more. If the tables have no
        reason to refuse, every customer has in the end what was asked for, no more and no less.

        With one ticket, the agent is a careful one: it looks which refunds are there, and asks only for
        those that are missing. It must get new ones, and never be answered with one that it has seen.
        """
        kind, world.trouble = world.kind, False
        world.now += 60_000
        works = sorted({caller.work for caller in callers})
        # With an amount that nobody asked for in a slot, there is no room for all that were.
        fits = not kind.other_amounts or (kind.allowed > 1 and all(kind.asked(c.amount) for c in callers))
        amounts = [amount for amount in (5_000, 3_000) if kind.other_amounts or amount == 5_000]
        for work in works:
            for amount in amounts:
                order = next(caller.order for caller in callers if caller.work == work)
                there = [e for e in world.effects if e.amount == amount and e.tool == REFUND]
                missing = kind.asked(amount) - (len(there) if len(works) == 1 else 0)
                for _ in range(missing):
                    before = len(world.answers)
                    seen = {effect.job or effect.effect_id for effect in world.effects}
                    world.call(Caller(Process(), work, order, amount, 1))
                    self._drain(world)
                    if not kind.can_always_tell or not fits or kind.total:
                        continue
                    if len(world.answers) == before:
                        world.problems.append(f"{work} did not get {amount}")
                    elif len(works) == 1 and world.answers[-1][1]["job_id" if kind.job else "refund_id"] in seen:
                        world.problems.append(f"{work} wanted another {amount} and got an old one")
        wanted = len(works) * sum(kind.asked(amount) for amount in amounts)
        made = sum(effect.tool == REFUND for effect in world.effects)
        if kind.can_always_tell and fits and made != wanted:
            world.problems.append(f"{wanted} refunds were asked for, and there are {made}")

    def _stop(self, world: World) -> None:
        """Close what is still open, without letting it write to the store."""
        for flow in world.flows:
            try:
                flow.close()
            except BaseException:  # noqa: BLE001, S110
                pass


def random_kind(rng: random.Random) -> Kind:
    if rng.random() < 0.4:
        return Kind(crashes=rng.random() < 0.8)
    return Kind(
        read_back=rng.random() < 0.9,
        allowed=rng.choice((1, 1, 2, 3)),
        works=rng.choice((1, 1, 2, 3)),
        crashes=rng.random() < 0.7,
        store_fails=rng.random() < 0.2,
        reads_fail=rng.random() < 0.2,
        partial_writes=rng.random() < 0.2,
        other_amounts=rng.random() < 0.3,
        named=rng.random() < 0.8,
        total=rng.random() < 0.25,
        orders=rng.choice((1, 1, 2)),
        swapped=rng.random() < 0.15,
        job=rng.random() < 0.3,
        status=rng.random() < 0.9,
        status_forgets=rng.random() < 0.2,
        wait_ms=rng.choice((None, None, 0, 500)),
        mixed=rng.random() < 0.3,
        behind=rng.random() < 0.3,
        coarse=rng.random() < 0.3,
        odd_numbers=rng.random() < 0.1,
        slow_reads=rng.random() < 0.3,
        total_of=rng.choice((7.5, 2e12)),
        settle_ms=rng.choice((0, SETTLE_MS)),
        back_settle_ms=rng.choice((0, 2_500)),
    )
