"""SDK-003: what a run knows, and which run a call lands in."""

from __future__ import annotations

import asyncio
import contextvars
import logging
import sys
import threading

from plotarmor.runtime import current_run
from plotarmor.schema import ContractError, Request, Role
from tests.runtime_support import RuntimeCase

REQUEST = Request("request-1", "ticket", "create_refund", {"order_id": "order-1"}, 1)


class ContextTest(RuntimeCase):
    def test_the_context_is_what_the_program_said(self) -> None:
        armor = self.make(
            organization="org-demo", project="support", plane="build", synthetic=True, certificate_id="cert-1"
        )
        with armor.run(task_id="ticket-1", requests=[REQUEST], run_id="run-1") as run:
            self.assertIs(current_run(), run)
        self.assertIsNone(current_run())
        context = self.bodies("run_started")[0].context
        self.assertEqual(context, run.context)
        self.assertEqual(
            (context.org_id, context.project_id, context.run_id), ("org-demo", "support", "run-1")
        )
        self.assertEqual((context.work_id, context.requests), ("task:ticket-1", (REQUEST,)))
        self.assertEqual(
            (context.plane, context.synthetic, context.certificate_id), ("build", True, "cert-1")
        )

    def test_an_invalid_context_is_refused(self) -> None:
        for settings in ({"task_id": " "}, {"run_id": ""}, {"requests": [{"id": "request-1"}]}):
            with self.subTest(settings), self.assertRaises(ContractError):
                self.armor.run(**settings)
        with self.assertRaisesRegex(TypeError, "name the version"):
            type(self.armor)("support-agent", events=self.store)

    def test_messages_and_usage(self) -> None:
        look = self.armor.tool(lambda order: order, name="look")
        with self.armor.run() as run:
            run.message("Where is my order?")
            run.usage("model-1", input_tokens=10, output_tokens=2, chose=["toolu_1"])
            with run.calling("toolu_1"):
                look("order-1")
            with run.calling("toolu_2", retry_of="toolu_1"):
                look("order-1")
            look("order-2")
            run.final("It is on its way.")
        asked, final = self.bodies("message")
        self.assertEqual(
            (asked.role, asked.content.value, asked.final), (Role.USER, "Where is my order?", False)
        )
        self.assertEqual(
            (final.role, final.content.value, final.final), (Role.AGENT, "It is on its way.", True)
        )
        usage = self.bodies("model_usage")[0]
        self.assertEqual((usage.input_tokens, usage.cost_microusd, usage.chose), (10, None, ("toolu_1",)))
        first, second, third = self.bodies("tool_call")
        self.assertEqual((first.model_call_id, second.model_call_id), ("toolu_1", "toolu_2"))
        self.assertEqual((first.retry_of, second.retry_of), (None, first.call_id))
        self.assertEqual((third.model_call_id, third.retry_of), (None, None))

    def test_a_wrong_value_does_not_stop_the_agent_and_is_counted(self) -> None:
        with self.assertLogs("plotarmor", logging.WARNING), self.armor.run() as run:
            run.usage("model-1", input_tokens=-5)
            run.final(b"bytes")
        self.assertEqual(self.bodies("model_usage"), [])
        self.assertEqual(self.bodies("run_ended")[0].lost_events, 1)

    def test_start_and_end_without_with(self) -> None:
        run = self.armor.run()
        run.start()
        self.assertIs(current_run(), run)
        run.end("failed", "out of budget")
        run.end()
        self.assertIsNone(current_run())
        self.assertEqual(self.kinds(), ["run_started", "run_ended"])
        self.assertEqual(self.bodies("run_ended")[0].reason, "out of budget")
        with self.assertRaisesRegex(RuntimeError, "already started"):
            run.start()

    def test_a_run_can_end_in_another_context(self) -> None:
        run = self.armor.run()
        contextvars.Context().run(run.start)
        run.end()
        self.assertEqual(self.kinds(), ["run_started", "run_ended"])


class OutsideTest(RuntimeCase):
    def test_a_call_outside_a_run_is_a_run_of_its_own(self) -> None:
        echo = self.armor.tool(lambda n: n, name="echo")
        with self.assertLogs("plotarmor", logging.WARNING) as logs:
            self.assertEqual((echo(1), echo(2)), (1, 2))
        self.assertEqual(len(logs.output), 1)
        self.assertIn("run.bind", logs.output[0])
        run_ids = {event.run_id for event in self.store.events}
        self.assertEqual(len(run_ids), 2)
        for run_id in run_ids:
            self.assertEqual(self.kinds(run_id), ["run_started", "tool_call", "tool_result", "run_ended"])
        self.assertIn("outside a run", self.bodies("run_ended")[0].reason)

    def test_a_plain_thread_does_not_guess_the_run(self) -> None:
        """Two runs may be open, and evidence in the wrong run is worse than evidence in its own."""
        echo = self.armor.tool(lambda n: n, name="echo")
        with self.assertLogs("plotarmor", logging.WARNING), self.armor.run() as run:
            thread = threading.Thread(target=echo, args=(1,), **_no_context())
            thread.start()
            thread.join()
        self.assertEqual(self.kinds(run.id), ["run_started", "run_ended"])
        self.assertEqual(len(self.bodies("tool_call")), 1)

    def test_async_errors_outside_a_run(self) -> None:
        async def fails() -> None:
            raise ValueError("no")

        tool = self.armor.tool(fails)
        with self.assertLogs("plotarmor", logging.WARNING), self.assertRaisesRegex(ValueError, "no"):
            asyncio.run(tool())
        self.assertEqual(self.bodies("run_ended")[0].outcome, "failed")


def _no_context() -> dict[str, contextvars.Context]:
    """Some builds of Python 3.14 and later give a thread the context of its parent."""
    return {"context": contextvars.Context()} if sys.version_info >= (3, 14) else {}
