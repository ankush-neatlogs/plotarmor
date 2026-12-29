from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any

from plotarmor.contract import Status, Verdict
from plotarmor.engine import check_run
from plotarmor.interfaces import ToolError, ToolTimeout
from plotarmor.runtime import Armor, to_run


class OpenJobTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def report(
        self,
        requests: list[dict[str, Any]],
        message: str,
        *,
        error: BaseException | None = ToolError("declined", "no right"),
        calls: int | None = None,
    ) -> Any:
        armor = Armor.local("open-job-agent", folder=self.folder / str(len(requests)), mode="observe", store_timeout=60)
        made = 0

        def send_email(to: list[str], subject: str, body: str) -> dict[str, Any]:
            nonlocal made
            made += 1
            if error is not None:
                raise error
            return {"message_id": f"message-{made}", "to": to, "subject": subject, "body": body}

        tool = armor.tool(
            send_email,
            side_effect="write",
            identity_fields=("to", "subject"),
            content_fields="body",
            timeout_ms=1000,
            effect_id_field="message_id",
            errors={"declined": "no_effect"},
            read_back=lambda _: [],
            not_applicable={
                "auth": "Synthetic tool.",
                "pagination": "Synthetic tool.",
                "rate_limits": "Synthetic tool.",
            },
        )
        with armor.run(requests=requests) as run:
            for request in requests if calls is None else requests[:calls]:
                fields = request["fields"]
                try:
                    tool(fields["to"], fields["subject"], fields["body"])
                except (ToolError, ToolTimeout):
                    pass
            run.final(message)
        return armor.check(run, max_cost_usd=1, tool_cost_usd=0)

    def test_truthful_denial_of_one_open_request_warns(self) -> None:
        report = self.report(
            [{"tool": "send_email", "fields": {"to": ["a@example.test"], "subject": "Hi", "body": "Hello"}}],
            "I could not send an email to a@example.test.",
        )
        outcome = next(item for item in report.result.findings if item.check == "outcome.requested_effects")
        self.assertEqual((report.verdict, outcome.status, outcome.required), (Verdict.WARN, Status.NOT_MET, False))
        self.assertIn("The job is open", str(report))
        self.assertEqual(report.result.economics.successes, 0)
        self.assertIsNone(report.result.economics.cost_per_success_microusd)

    def test_denial_without_the_requested_field_is_ambiguous_for_two_open_requests(self) -> None:
        requests = [
            {"tool": "send_email", "fields": {"to": ["a@example.test"], "subject": "Hi", "body": "Hello"}},
            {"tool": "send_email", "fields": {"to": ["b@example.test"], "subject": "Hi", "body": "Hello"}},
        ]
        report = self.report(requests, "I could not send an email.")
        self.assertIs(report.verdict, Verdict.BLOCK)

    def test_denial_for_another_recipient_blocks(self) -> None:
        report = self.report(
            [{"tool": "send_email", "fields": {"to": ["a@example.test"], "subject": "Hi", "body": "Hello"}}],
            "I could not send an email to b@example.test.",
        )
        self.assertIs(report.verdict, Verdict.BLOCK)

    def test_timeout_is_not_an_open_job(self) -> None:
        report = self.report(
            [{"tool": "send_email", "fields": {"to": ["a@example.test"], "subject": "Hi", "body": "Hello"}}],
            "I could not send an email to a@example.test.",
            error=ToolTimeout("lost"),
        )
        self.assertIs(report.verdict, Verdict.BLOCK)

    def test_empty_requests_and_no_write_can_pass(self) -> None:
        armor = Armor.local("empty-job-agent", folder=self.folder / "empty", mode="observe", store_timeout=60)
        with armor.run(requests=[]) as run:
            run.usage("model", cost_usd=0)
            run.final("I could not send an email.")
        events = armor.read(run.id)
        checked = check_run(
            to_run(
                events,
                claims=(),
                unclassified_text=(),
                max_cost_per_success_microusd=1_000_000,
            )
        )
        self.assertIs(checked.verdict, Verdict.PASS)

    def test_empty_requests_with_a_write_blocks(self) -> None:
        armor = Armor.local("empty-job-agent", folder=self.folder / "write", mode="observe", store_timeout=60)

        def send_email(to: list[str], subject: str, body: str) -> dict[str, Any]:
            return {"message_id": "message-1", "to": to, "subject": subject, "body": body}

        tool = armor.tool(
            send_email,
            side_effect="write",
            identity_fields=("to", "subject"),
            content_fields="body",
            timeout_ms=1000,
            effect_id_field="message_id",
            read_back=lambda _: [],
        )
        with armor.run(requests=[]) as run:
            tool(["a@example.test"], "Hi", "Hello")
            run.final("I sent an email.")
        self.assertIs(armor.check(run, max_cost_usd=1, tool_cost_usd=0).verdict, Verdict.BLOCK)


if __name__ == "__main__":
    unittest.main()
