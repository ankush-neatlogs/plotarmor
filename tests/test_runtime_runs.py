"""SDK-003: what a run knows, and which run a call lands in."""

from __future__ import annotations

import asyncio
import contextvars
import logging
import sys
import threading
import warnings
from dataclasses import replace
from typing import Any

from plotarmor.adapters import anthropic, langgraph, openai_agents
from plotarmor.runtime import current_run, to_run
from plotarmor.schema import Request, Role
from tests.runtime_support import RuntimeCase

REQUEST = Request("request-1", "ticket", "create_refund", {"order_id": "order-1"}, 1)


class ContextTest(RuntimeCase):
    def test_an_answer_that_nobody_awaited_is_refused(self) -> None:
        """The agent has not run, and the program would end as if it had."""
        ran = []

        async def agent() -> str:
            ran.append(1)
            return "It is on its way."

        for name in ("final", "message"):
            with self.subTest(name), warnings.catch_warnings(), self.armor.run() as run:
                warnings.simplefilter("error")
                with self.assertRaisesRegex(TypeError, rf"the agent has not run .*: run\.{name}\(await \.\.\.\)"):
                    getattr(run, name)(agent())
            self.assertNotIn("message", self.kinds(run.id))

        async def whole() -> None:
            async with self.armor.run() as run:
                with self.assertRaisesRegex(TypeError, "still to be awaited"):
                    run.final(task := asyncio.ensure_future(agent()))
                run.final(await task)
                self.assertEqual(self.kinds(run.id)[-1], "message")

        asyncio.run(whole())
        self.assertEqual(ran, [1])

    def test_adapters_refuse_a_result_that_nobody_awaited(self) -> None:
        async def result() -> dict[str, Any]:
            return {"messages": []}

        for adapter in (langgraph, openai_agents, anthropic):
            with self.subTest(adapter.__name__), self.armor.run() as run:
                with self.assertRaisesRegex(TypeError, r"record\(run, await \.\.\.\)"):
                    adapter.record(run, result())

    def test_the_context_is_what_the_program_said(self) -> None:
        armor = self.make(
            organization="org-demo", project="support", plane="build", synthetic=True, certificate_id="cert-1"
        )
        armor.tool(lambda order_id: "refunded", name="create_refund")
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

    def test_a_request_is_stored_without_its_fields_if_nobody_has_wrapped_its_tool(self) -> None:
        """Nobody can know then which of them must never be stored. The program and the Shield keep them."""
        armor = self.make(organization="org-demo", project="nothing-wrapped")
        with self.assertLogs("plotarmor", logging.WARNING) as logged:
            with armor.run(requests=[REQUEST]) as run:
                pass
        self.assertIn("Wrap the tools before the run starts", logged.output[0])
        self.assertEqual(run.context.requests, (REQUEST,))
        self.assertEqual(self.bodies("run_started")[0].context.requests, (replace(REQUEST, fields={}),))

    def test_an_invalid_context_is_refused(self) -> None:
        for settings in ({"task_id": " "}, {"run_id": ""}, {"requests": [{"id": "request-1"}]}):
            with self.subTest(settings), self.assertRaises(ValueError):  # a ContractError is one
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

    def test_a_call_after_the_end_does_not_go_into_the_run(self) -> None:
        async def twice(n: int) -> int:
            return 2 * n

        echo = self.armor.tool(lambda n: n, name="echo")
        twice = self.armor.tool(twice)
        run = self.armor.run()
        early = run.bind(echo)
        with self.assertLogs("plotarmor", logging.WARNING) as logs:
            early(0)  # nor does one before the start
            with run:
                context, bound = contextvars.copy_context(), run.bind([echo, twice])
                self.assertIs(context.run(current_run), run)
            self.assertIsNone(context.run(current_run))
            self.assertEqual((context.run(echo, 1), bound[0](2), asyncio.run(bound[1](3))), (1, 2, 6))
            with context.run(self.armor.run) as other:
                self.assertIsNone(other.context.parent_run_id)
        self.assertIn("after its run had ended", logs.output[0])
        self.assertEqual(self.kinds(run.id), ["run_started", "run_ended"])
        self.assertEqual(len(self.bodies("tool_call")), 4)
        self.assertEqual(len({event.run_id for event in self.store.events}), 6)

    def test_a_call_that_ends_after_its_run_stays_with_it(self) -> None:
        """It began there. The run is then not complete, and to_run says so."""

        async def agent() -> str:
            go = asyncio.Event()
            wait = self.armor.tool(go.wait, name="wait")
            with self.armor.run() as run:
                task = asyncio.create_task(wait())
                await asyncio.sleep(0)
            go.set()
            await task
            with self.assertLogs("plotarmor", logging.WARNING):
                run.final("too late")
            return run.id

        run_id = asyncio.run(agent())
        self.assertEqual(
            self.kinds(run_id), ["run_started", "tool_call", "run_ended", "tool_result", "message"]
        )
        self.assertIsNone(to_run(self.armor.read(run_id)).effects)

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
