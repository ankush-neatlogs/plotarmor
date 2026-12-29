from __future__ import annotations

from typing import Any

from plotarmor.contract import Status
from plotarmor.interfaces import ToolTimeout
from plotarmor.runtime import Armor
from plotarmor.schema import Request
from tests.runtime_support import RuntimeCase


class RequestedReadTest(RuntimeCase):
    def make_reader(self, function: Any) -> tuple[Armor, Any]:
        armor = self.make()
        return armor, armor.tool(function, side_effect="read", timeout_ms=1000, errors={"timeout": "unknown"})

    def test_a_successful_requested_read_is_met(self) -> None:
        def get_ticket(ticket_id: str) -> dict[str, str]:
            return {"ticket_id": ticket_id}

        armor, get_ticket = self.make_reader(get_ticket)
        request = Request("request-1", "ticket", "get_ticket", {"ticket_id": "ticket-14"}, 1)
        with armor.run(requests=[request]) as run:
            get_ticket("ticket-14")
            run.final("Done.")
        outcome = next(f for f in armor.check(run).result.findings if f.check == "outcome.requested_effects")
        self.assertIs(outcome.status, Status.MET)

    def test_a_lost_read_then_a_successful_repeat_is_met(self) -> None:
        attempts = 0

        def get_ticket(ticket_id: str) -> dict[str, str]:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise ToolTimeout("lost")
            return {"ticket_id": ticket_id}

        armor, get = self.make_reader(get_ticket)
        request = Request("request-1", "ticket", "get_ticket", {"ticket_id": "ticket-14"}, 1)
        with armor.run(requests=[request]) as run:
            with self.assertRaises(ToolTimeout):
                get("ticket-14")
            get("ticket-14")
            run.final("Done.")
        outcome = next(f for f in armor.check(run).result.findings if f.check == "outcome.requested_effects")
        self.assertIs(outcome.status, Status.MET)

    def test_a_read_without_an_answer_is_blocked_as_unknown(self) -> None:
        def get_ticket(ticket_id: str) -> dict[str, str]:
            raise ToolTimeout("lost")

        armor, get = self.make_reader(get_ticket)
        request = Request("request-1", "ticket", "get_ticket", {"ticket_id": "ticket-14"}, 1)
        with armor.run(requests=[request]) as run:
            with self.assertRaises(ToolTimeout):
                get("ticket-14")
            run.final("Done.")
        outcome = next(f for f in armor.check(run).result.findings if f.check == "outcome.requested_effects")
        self.assertIs(outcome.status, Status.NOT_ASSESSED)
        self.assertTrue(outcome.required)

    def test_a_read_of_another_ticket_does_not_fulfil_the_request(self) -> None:
        def get_ticket(ticket_id: str) -> dict[str, str]:
            return {"ticket_id": ticket_id}

        armor, get = self.make_reader(get_ticket)
        request = Request("request-1", "ticket", "get_ticket", {"ticket_id": "ticket-14"}, 1)
        with armor.run(requests=[request]) as run:
            get("ticket-99")
            run.final("Done.")
        outcome = next(f for f in armor.check(run).result.findings if f.check == "outcome.requested_effects")
        self.assertIs(outcome.status, Status.NOT_MET)


if __name__ == "__main__":
    import unittest

    unittest.main()
