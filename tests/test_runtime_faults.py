"""The fault layer through `Armor`: what the program can do, what the agent gets, what is stored."""

from __future__ import annotations

from typing import Any

from plotarmor.faults import FaultPlanError
from plotarmor.schema import FaultKind, FaultPlan, FaultSpec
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
