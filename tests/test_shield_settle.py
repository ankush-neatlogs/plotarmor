"""A person settles a write that nothing else can tell about, in Python and with the command."""

from __future__ import annotations

import io
import json
import logging
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest import mock

from plotarmor import cli
from plotarmor.interfaces import ToolTimeout, WriteRefused
from plotarmor.schema import ActionState, ConfirmedBy, Decision, Request
from plotarmor.shield import CannotSettle, SqliteActionStore, settle, sqlite
from tests.test_shield import REFUND, World

SAYS: dict[str, Any] = {"person": "Ana", "reason": "I looked in the dashboard"}


class SettleTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name, "claims.db")
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.world = World()
        patched = mock.patch.object(sqlite, "_steady_ms", lambda: int(self.world.now * 1000))
        patched.start()
        self.addCleanup(patched.stop)
        self.world.store = SqliteActionStore(self.path)
        self.addCleanup(self.world.store.close)
        self.world.tool = replace(REFUND, read_back=None)

    def doubt(self, call_id: str = "call-1", later: float = 100) -> Any:
        """A write whose answer was lost, some time later."""
        with mock.patch.object(self.world, "execute", side_effect=ToolTimeout("no response")):
            with self.assertRaises(ToolTimeout):
                self.world.call(call_id)
        self.world.now += later
        return self.world.slots()[-1]

    def settle(self, slot: Any, happened: bool, **changes: Any) -> Any:
        place = (slot.org_id, slot.project_id, slot.action_key, slot.slot)
        return settle(self.world.store, *place, happened=happened, **(SAYS | changes))

    def refused(self, call_id: str) -> WriteRefused:
        with self.assertRaises(WriteRefused) as caught:
            self.world.call(call_id)
        return caught.exception

    def test_it_did_not_happen_so_the_next_call_makes_it(self) -> None:
        slot = self.doubt()
        self.assertEqual(self.refused("call-2").code, Decision.REFUSE_UNCERTAIN)
        settled = self.settle(slot, happened=False)
        self.assertIs(settled.state, ActionState.FAILED)
        self.assertEqual(self.world.call("call-3")["refund_id"], "refund-1")
        # Who decided it is still on record after the write.
        (said,) = self.world.slots()[0].settlements
        self.assertEqual((said.person, said.reason, said.happened), ("Ana", "I looked in the dashboard", False))

    def test_it_happened_so_the_agent_is_told_that_it_is_done(self) -> None:
        settled = self.settle(self.doubt(), happened=True, effect_id="re_1")
        self.assertEqual((settled.state, settled.confirmed_by), (ActionState.DONE, ConfirmedBy.PERSON))
        refused = self.refused("call-2")
        self.assertEqual(refused.code, Decision.REFUSE_DONE)
        self.assertIn("is already done: re_1 with amount_minor 5000", str(refused))
        self.assertEqual(self.world.calls, 0)

    def test_only_a_write_in_doubt_can_be_settled(self) -> None:
        def running() -> None:
            self.settle(self.doubt(later=0.5), happened=False)

        def done() -> None:
            self.world.call()
            self.settle(self.world.slots()[0], happened=False)

        def twice() -> None:
            slot = self.doubt()
            self.settle(slot, happened=False)
            self.settle(slot, happened=True)

        def another_tenant() -> None:
            self.settle(replace(self.doubt(), org_id="org-2"), happened=True)

        def used_effect() -> None:
            self.world.requests = (Request("r", "ticket", "create_refund", {"order_id": "order-1"}, 2),)
            first, second = self.doubt(), self.doubt("call-2")
            self.settle(first, happened=True, effect_id="re_1")
            self.settle(second, happened=True, effect_id="re_1")

        def nobody() -> None:
            self.settle(self.doubt(), happened=True, person=" ")

        def effect_of_nothing() -> None:
            self.settle(self.doubt(), happened=False, effect_id="re_1")

        cases = {
            "may still be running": running,
            "is done": done,
            "is failed": twice,
            "There is no such write": another_tenant,
            "re_1 belongs to another write": used_effect,
            "person": nobody,
            "has no effect": effect_of_nothing,
        }
        for message, case in cases.items():
            with self.subTest(message):
                self.setUp()
                with self.assertRaisesRegex(CannotSettle, message):
                    case()

    def test_a_write_that_died_with_its_process_can_be_settled(self) -> None:
        with mock.patch.object(self.world, "execute", side_effect=GeneratorExit):
            finish = mock.patch.object(self.world.store, "finish", side_effect=OSError)
            with finish, self.assertRaises(GeneratorExit):
                self.world.call()
        self.assertIs(self.world.slots()[0].state, ActionState.CLAIMED)
        self.world.now += 100
        self.settle(self.world.slots()[0], happened=False)
        self.world.call("call-2")
        self.assertEqual(len(self.world.ledger), 1)

    # --- The command ---

    def command(self, *args: str, path: Path | None = None) -> tuple[int, str, str]:
        with redirect_stdout(io.StringIO()) as out, redirect_stderr(io.StringIO()) as err:
            code = cli.main(["settle", str(path or self.path), *args])
        return code, out.getvalue(), err.getvalue()

    def test_the_command_lists_and_settles(self) -> None:
        self.assertEqual(self.command(), (0, "No write is in doubt.\n", ""))
        slot = self.doubt()
        name = f"{slot.action_key[:12]}/1"
        self.assertIn(f"The write is {name}", str(self.refused("call-2")))
        code, out, _ = self.command()
        self.assertEqual(code, 0)
        self.assertIn(f"{name}  create_refund  org-1/project-1  call-1 in run-of-call-1  1 min 40 s ago", out)
        self.assertNotIn("order-1", out)

        by = ("--by", "Ana", "--reason", "not in the dashboard")
        self.assertEqual(self.command(name, "--did-not-happen", *by)[0], 0)
        self.assertEqual(self.command()[1], "No write is in doubt.\n")
        self.world.call("call-3")
        self.assertEqual(len(self.world.ledger), 1)
        said = json.loads(json.dumps(self.world.slots()[0].to_dict()))["settlements"][0]
        self.assertEqual((said["person"], said["happened"]), ("Ana", False))

    def test_the_command_says_what_is_wrong(self) -> None:
        name = f"{self.doubt().action_key[:12]}/1"
        by = ("--by", "Ana", "--reason", "seen")
        for args, message in (
            (("ffffffffffff/1", "--happened", *by), "no write in doubt is called ffffffffffff/1"),
            (("x", "--happened", *by), "no write in doubt is called x"),
            ((name, "--happened"), "--by and --reason"),
            ((name, *by), "--happened or --did-not-happen"),
            (("--happened", *by), "name the write"),
        ):
            with self.subTest(message):
                code, out, err = self.command(*args)
                self.assertEqual((code, out), (2, ""))
                self.assertIn(message, err)
        missing = self.path.with_name("nothing.db")
        code, _, err = self.command(path=missing)
        self.assertEqual((code, missing.exists()), (2, False))
        self.assertIn("there is no file", err)


if __name__ == "__main__":
    unittest.main()
