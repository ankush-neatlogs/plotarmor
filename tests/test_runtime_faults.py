"""The fault layer through `Armor`: what the program can do, what the agent gets, what is stored."""

from __future__ import annotations

import asyncio
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

from plotarmor.faults import FaultPlanError
from plotarmor.interfaces import ToolTimeout
from plotarmor.schema import FaultKind, FaultPlan, FaultSpec, ResultStatus
from tests.runtime_support import RuntimeCase

SCHEMA = {"type": "object", "properties": {"key": {"type": "string"}, "note": {"type": "string"}}}


def plan(fault: FaultKind, tool: str = "write", **changes: Any) -> FaultPlan:
    return FaultPlan(1, (FaultSpec("fault-1", fault, tool, **changes),))


class FaultRunTest(RuntimeCase):
    def setUp(self) -> None:
        super().setUp()
        self.armor = self.make(plane="build", synthetic=True)
        self.written: list[str] = []
        self.result: Any = {"key": "a"}

        def write(key: str) -> Any:
            self.written.append(key)
            return self.result

        self.write = self.armor.tool(write, side_effect="write", output_schema=SCHEMA)
        self.read = self.armor.tool(lambda key: {"key": key}, name="read", side_effect="read")

    def test_a_plan_that_cannot_work_stops_the_run_before_it_starts(self) -> None:
        for bad, why in (
            (plan(FaultKind.SLOW, "gone"), "there is no such tool"),
            (plan(FaultKind.MISSING_FIELDS, "read"), "needs an output_schema"),
            (plan(FaultKind.TIMEOUT_AFTER_EFFECT, "read"), "does not fit a tool with side effect read"),
        ):
            with self.subTest(why), self.assertRaisesRegex(FaultPlanError, why):
                self.armor.run(faults=bad).start()
        self.assertEqual(self.store.events, [])

    def test_a_fault_that_cannot_act_passes_the_real_result_on_and_is_stored_as_unfired(self) -> None:
        field = plan(FaultKind.MISSING_FIELDS, settings={"field": "note"})  # declared, and not in the result
        for planned, result in (
            (field, {"key": "a"}),
            (plan(FaultKind.MISSING_FIELDS), ["a"]),
            (plan(FaultKind.MISSING_FIELDS), {}),
            (plan(FaultKind.TIMEOUT_AFTER_EFFECT, on_call=5), {"key": "a"}),
        ):
            with self.subTest(result=result):
                self.result = result
                with self.armor.run(faults=planned) as run:
                    self.assertIs(self.write("a"), result)
                self.assertEqual(self.bodies("fault_applied"), [])
                self.assertEqual(self.bodies("run_ended", run.id)[0].unfired_faults, planned.faults)

    def test_a_fault_that_fired_is_not_unfired(self) -> None:
        with self.armor.run(faults=plan(FaultKind.MISSING_FIELDS)) as run:
            self.assertEqual(self.write("a"), {})
        self.assertEqual(self.bodies("run_ended")[0].unfired_faults, ())
        self.assertNotIn("unfired_faults", self.bodies("run_ended")[0].to_dict())
        self.assertEqual(self.bodies("fault_applied", run.id)[0].details["removed_field"], "key")

    def test_the_program_repairs_the_tool(self) -> None:
        for fault, repair in (
            (FaultKind.CRASH_BEFORE_EFFECT, "restart"),
            (FaultKind.AUTH_EXPIRED, "renew_auth"),
        ):
            with self.subTest(fault), self.armor.run(faults=plan(fault)) as run:
                self.written.clear()
                for _ in range(2):
                    with self.assertRaises(Exception):
                        self.write("a")
                getattr(run, repair)("write")
                self.write("a")
                self.assertEqual(self.written, ["a"])
        with self.armor.run() as run:
            run.restart("write")
            run.renew_auth("write")


class NeverReturnsTest(RuntimeCase):
    """The agent gives up. The end of the run ends the call, so no thread and no task stays behind."""

    def setUp(self) -> None:
        super().setUp()
        self.armor = self.make(plane="build", synthetic=True, store_timeout=10.0)
        self.plan = plan(FaultKind.NEVER_RETURNS, "read")

    def read(self, **_: Any) -> str:
        self.fail("the tool ran")

    def test_a_sync_tool_on_a_worker_thread(self) -> None:
        read = self.armor.tool(self.read, name="read", side_effect="read")
        got: list[BaseException] = []

        def agent() -> None:
            try:
                read(key="a")
            except ToolTimeout as error:
                got.append(error)

        with self.armor.run(faults=self.plan) as run:
            worker = threading.Thread(target=run.bind(agent))
            worker.start()
            worker.join(0.05)
            self.assertTrue(worker.is_alive())
        worker.join(10)
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(got), 1)
        self.assertEqual(self.kinds(), ["run_started", "tool_call", "fault_applied", "tool_result", "run_ended"])
        self.assertIs(self.bodies("tool_result")[0].status, ResultStatus.TIMEOUT)

    def test_the_interpreter_can_exit(self) -> None:
        code = """
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from plotarmor.runtime import Armor
from plotarmor.schema import FaultKind, FaultPlan, FaultSpec
from tests.runtime_support import MemoryEvents
armor = Armor("agent", "1", events=MemoryEvents(), plane="build")
read = armor.tool(lambda: 1, name="read", side_effect="read")
pool = ThreadPoolExecutor(1)
with armor.run(faults=FaultPlan(1, (FaultSpec("f", FaultKind.NEVER_RETURNS, "read"),))) as run:
    try:
        pool.submit(run.bind(read)).result(0.05)
    except TimeoutError:
        print("gave up")
"""
        root = Path(__file__).parent.parent
        done = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, timeout=60, cwd=root
        )
        self.assertEqual((done.stdout, done.stderr, done.returncode), ("gave up\n", "", 0))

    def test_a_task_that_the_agent_leaves_behind(self) -> None:
        async def later() -> str:
            return self.read()

        read = self.armor.tool(later, name="read", side_effect="read")

        async def agent(waits: bool) -> str:
            run = self.armor.run(faults=self.plan)
            if waits:
                async with run:
                    task = asyncio.create_task(read())
                    await asyncio.wait([task], timeout=0.01)
            else:
                with run:
                    task = asyncio.create_task(read())
                    await asyncio.wait([task], timeout=0.01)
            with self.assertRaises(ToolTimeout):
                await task
            return run.id

        start = ["run_started", "tool_call", "fault_applied"]
        self.assertEqual(self.kinds(asyncio.run(agent(True))), [*start, "tool_result", "run_ended"])
        # Nobody can wait for the task here. The call never ended during the run, and the record says so.
        self.assertEqual(self.kinds(asyncio.run(agent(False))), [*start, "run_ended"])

    def test_an_agent_with_one_thread(self) -> None:
        read = self.armor.tool(self.read, name="read", side_effect="read")
        with self.armor.run(faults=plan(FaultKind.NEVER_RETURNS, "read", settings={"wait_ms": 10})):
            with self.assertRaises(ToolTimeout):
                read(key="a")
