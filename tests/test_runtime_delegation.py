"""SDK-010: a sub-agent has its own run, and carries on the same work."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import sys
import unittest
import warnings

from plotarmor.runtime import Handoff, current_run
from plotarmor.schema import AgentVersion, Mode, Request
from tests.runtime_support import RuntimeCase

REQUEST = Request("request-1", "ticket", "create_refund", {"order_id": "order-1"}, 1)


CHILD = """
import json, sys
from plotarmor.runtime import Armor, Handoff
armor = Armor("mail-agent", "2", events=sys.argv[1])
send = armor.tool(lambda to: "sent", name="send")
with armor.run(handoff=Handoff.from_dict(json.loads(sys.argv[2]))):
    send("a")
"""


class DelegationTest(RuntimeCase):
    def test_a_sub_agent_carries_on_the_work(self) -> None:
        mail = type(self.armor)("mail-agent", "2", events=self.store)
        send = mail.tool(lambda to: "sent", name="send")
        self.armor.tool(lambda order_id: "refunded", name="create_refund")

        @self.armor.tool
        async def ask_mail_agent(text: str) -> str:
            with mail.run() as child:
                self.assertIs(current_run(), child)
                return send(text)

        with self.armor.run(task_id="ticket-1", requests=[REQUEST]) as run:
            with run.calling("toolu_1"):
                self.assertEqual(asyncio.run(ask_mail_agent("hello")), "sent")
            self.assertIs(current_run(), run)
        delegation = self.bodies("delegation", run.id)[0]
        self.assertEqual(delegation.child_agent, "mail-agent")
        self.assertEqual(delegation.call_id, self.bodies("tool_call", run.id)[0].call_id)
        started = self.bodies("run_started", delegation.child_run_id)[0]
        child = started.context
        self.assertEqual((child.parent_run_id, child.root_run_id), (run.id, run.id))
        self.assertEqual((child.mode, child.plane), (run.context.mode, run.context.plane))
        self.assertEqual((child.work_id, child.requests), (run.context.work_id, (REQUEST,)))
        self.assertEqual(child.agent, AgentVersion("mail-agent", "2"))
        self.assertEqual({tool.name for tool in started.tools}, {"ask_mail_agent", "create_refund", "send"})
        self.assertEqual(self.kinds(child.run_id), ["run_started", "tool_call", "tool_result", "run_ended"])
        self.assertIsNone(self.bodies("tool_call", child.run_id)[0].model_call_id)

    def test_without_a_task_the_first_run_is_the_work(self) -> None:
        with self.armor.run() as run, self.armor.run() as child, self.armor.run() as grandchild:
            self.assertEqual({r.context.work_id for r in (run, child, grandchild)}, {f"run:{run.id}"})

    def test_parallel_sub_agents_and_a_grandchild(self) -> None:
        async def agent(depth: int) -> None:
            with self.armor.run():
                await asyncio.sleep(0)
                if depth:
                    await agent(depth - 1)

        async def parent() -> str:
            with self.armor.run() as run:
                await asyncio.gather(agent(0), agent(1))
            return run.id

        root = asyncio.run(parent())
        contexts = {body.context.run_id: body.context for body in self.bodies("run_started")}
        self.assertEqual(len(contexts), 4)
        self.assertEqual({c.root_run_id for c in contexts.values()}, {None, root})
        self.assertEqual(len(self.bodies("delegation", root)), 2)
        parents = [c.parent_run_id for c in contexts.values() if c.parent_run_id not in (None, root)]
        self.assertEqual(len(parents), 1)

    def test_a_sub_agent_in_another_process(self) -> None:
        armor = self.make(events=self.sqlite())
        with armor.run(task_id="ticket-1") as run:
            handoff = run.delegate("mail-agent")
            self.assertEqual(Handoff.from_dict(json.loads(json.dumps(handoff.to_dict()))), handoff)
            text = json.dumps(handoff.to_dict())
            subprocess.run([sys.executable, "-c", CHILD, str(self.path), text], check=True, timeout=60)
        child = armor.read(handoff.run_id)
        self.assertEqual(child[0].body.context.parent_run_id, run.id)
        self.assertEqual(child[0].body.context.work_id, "task:ticket-1")
        self.assertEqual(child[-1].body.kind, "run_ended")

    def test_work_never_crosses_to_another_tenant(self) -> None:
        other = self.make(organization="org-other")
        with self.armor.run(task_id="ticket-1", requests=[REQUEST]) as run:
            with self.assertRaisesRegex(ValueError, "another organization"):
                other.run(handoff=run.delegate("other"))
            with other.run() as separate:
                self.assertEqual(separate.context.task_id, None)
                self.assertEqual(separate.context.parent_run_id, None)
                self.assertEqual(separate.context.requests, None)

    def test_guard_mode_is_handed_on(self) -> None:
        handoff = Handoff("local", "default", "run-2", "run-1", "run-1", Mode.GUARD)
        with self.assertRaisesRegex(ValueError, "the sub-agent needs actions"):
            self.armor.run(handoff=handoff)

    @unittest.skipUnless(hasattr(os, "fork"), "needs fork")
    def test_a_forked_process_does_not_write_into_the_run_of_its_parent(self) -> None:
        armor = self.make(events=self.sqlite())
        echo = armor.tool(lambda n: n, name="echo")
        with armor.run(task_id="ticket-1") as run:
            echo(1)
            with warnings.catch_warnings(action="ignore", category=DeprecationWarning):
                pid = os.fork()  # Python warns, because this process has threads
            if pid == 0:  # the child must leave without running the rest of the tests
                logging.disable()
                try:
                    os._exit(0 if echo(2) == 2 else 1)
                finally:
                    os._exit(1)
            self.assertEqual(os.waitpid(pid, 0)[1], 0)
            echo(3)
        self.assertEqual(sum(event.body.kind == "tool_call" for event in armor.read(run.id)), 2)
        rows = armor.events._db.execute(
            "SELECT event FROM events WHERE run_id != ? AND seq = 1", (run.id,)
        ).fetchall()
        context = json.loads(rows[0][0])["body"]["context"]
        self.assertEqual((len(rows), context["parent_run_id"]), (1, run.id))
        self.assertEqual(context["task_id"], "ticket-1")
