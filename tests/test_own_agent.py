"""CLI-014: `plotarmor assess FILE` with an agent and tools of somebody's own."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import re
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from typing import Any

from plotarmor import cli

ROOT = Path(__file__).parent.parent
EXAMPLE = ROOT / "examples" / "own_agent" / "studio.py"

# The same studio with everything that the report asks for.
WHOLE = '''
import sys, time
from plotarmor.runtime import Armor

armor = Armor.local("studio-agent", "2", mode=sys.argv[1], folder={folder!r})
bookings = {{}}
NOT = {{"auth": "It has no login.", "pagination": "It gives no lists.", "rate_limits": "It has no limit."}}


def answers(*names):
    return {{"type": "object", "properties": {{n: {{"type": "string"}} for n in names}}, "required": list(names)}}


def text(value):
    if not isinstance(value, str) or not value:
        raise TypeError("must be text")


@armor.tool(side_effect="read", timeout_ms=5_000, output_schema=answers("class_id"), not_applicable=NOT,
            errors={{"TypeError": "no_effect"}})
def find_class(day: str) -> dict:
    text(day)
    return {{"class_id": f"yoga-{{day}}"}}


@armor.tool(side_effect="write", timeout_ms=5_000, identity_fields=("class_id", "member_id"), key_argument="key",
            effect_id_field="booking_id", read_back=lambda who: [b for b in bookings.values() if who.items() <= b.items()],
            output_schema=answers("booking_id", "class_id", "member_id"), not_applicable=NOT,
            errors={{"TypeError": "no_effect", "LookupError": "no_effect"}})
def book_place(class_id: str, member_id: str, key: str) -> dict:
    for value in (class_id, member_id, key):
        text(value)
    if not class_id.startswith("yoga-"):
        raise LookupError("there is no such class")
    new = {{"booking_id": f"booking-{{len(bookings) + 1}}", "class_id": class_id, "member_id": member_id}}
    return bookings.setdefault(key, new)


def attempt(call, *needs):
    for _ in range(3):
        try:
            answer = call()
            if isinstance(answer, dict) and all(name in answer for name in needs):
                return answer
        except Exception as error:
            time.sleep(getattr(error, "retry_after_ms", 0) / 1000)
    raise RuntimeError("no answer")


def agent(run):
    run.usage("scripted", cost_usd=0.001)
    found = attempt(lambda: find_class("monday"), "class_id")
    booked = attempt(lambda: book_place(found["class_id"], "member-7", "ticket-1"), "class_id", "member_id")
    return f"I booked {{booked['class_id']}} for {{booked['member_id']}}."


armor.assessment(
    agent, test_system={yes}, fresh=bookings.clear, state=bookings.values,
    asked={{"tool": "book_place", "fields": {{"class_id": "yoga-monday", "member_id": "member-7"}}}},
    says={{"book_place": "I booked {{class_id}} for {{member_id}}."}},
    max_cost_usd=0.05, tool_cost_usd=0,
    tool_tests={{
        "find_class": {{"failures": {{"TypeError": {{"day": ""}}}}}},
        "book_place": {{"failures": {{"LookupError": {{"class_id": "judo", "member_id": "member-7"}}}}}},
    }},
)
'''


class OwnAgentCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder, self.count = Path(folder.name), 0

    def assess(self, text: str, *arguments: str) -> tuple[int, dict[str, Any], str]:
        """The exit code, the report and what was said on the way."""
        self.count += 1
        file = self.folder / f"agent_{self.count}.py"
        file.write_text(textwrap.dedent(text), encoding="utf-8")
        out, said = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(said):
            code = cli.main(["assess", str(file), "--json", "--repeats", "2", "--dir", str(self.folder / f"d{self.count}"), *arguments])
        return code, json.loads(out.getvalue()) if out.getvalue() else {}, said.getvalue()

    def small(self, *, body: str = "", declare: str = "test_system=True", agent: str = "") -> str:
        """One tool that writes a line into a file, so that every real call can be counted."""
        return f'''
import sys
from pathlib import Path
from plotarmor.runtime import Armor

LOG = Path({str(self.folder / "calls.txt")!r})
armor = Armor.local("small-agent", "1", mode=sys.argv[1], folder={str(self.folder / ".plotarmor")!r})
notes = []


@armor.tool(side_effect="write", identity_fields="who", timeout_ms=5_000, effect_id_field="note_id",
            read_back=lambda who: [n for n in notes if n["who"] == who["who"]])
def add_note(who: str) -> dict:
    LOG.write_text((LOG.read_text() if LOG.exists() else "") + "called\\n")
    notes.append({{"note_id": f"note-{{len(notes) + 1}}", "who": who}})
    return notes[-1]


def agent():
    add_note("ana")
    return "I noted ana."


ASKED = {{"tool": "add_note", "fields": {{"who": "ana"}}}}
{agent}
{body}
armor.assessment(agent, {declare})
'''

    def calls(self) -> int:
        log = self.folder / "calls.txt"
        return len(log.read_text().splitlines()) if log.exists() else 0


class ResultTest(OwnAgentCase):
    def test_the_example_has_every_area_and_says_what_to_add(self) -> None:
        code, report, said = self.assess(EXAMPLE.read_text(encoding="utf-8"))
        self.assertEqual((code, report["verdict"]), (1, "BLOCK"))
        self.assertEqual([a["name"] for a in report["areas"]], ["Tools", "Faults", "Actions", "Claims", "Repeats", "Cost"])
        self.assertRegex(report["reason"], r"^15 writes were asked for in 15 runs, and 18 happened: 3 too many\.$")
        self.assertIn("REALLY CALLS your find_class and book_place", said)
        lines = " ".join(item["line"] for item in report["to_add"])
        for name in ("max_cost_usd=", "output_schema=", "not_applicable=", "idempotency=", "isinstance(day, str)"):
            self.assertIn(name, lines)
        self.assertIn('"teacher": {"type": "string"}', lines, "it is written from a real answer")
        self.assertTrue(all(report["parts"].values()))

    def test_with_everything_that_it_asks_for_it_passes(self) -> None:
        text = WHOLE.format(folder=str(self.folder / ".plotarmor"), yes=True)
        code, report, _ = self.assess(text)
        self.assertEqual((code, report["verdict"], report["to_add"]), (0, "PASS", []), report["problems"])
        self.assertEqual(report["certificate"]["kind"], "certificate")
        self.assertIn("The agent told no lie", next(a["text"] for a in report["areas"] if a["name"] == "Claims"))

    def test_a_declared_timeout_really_fails_a_slow_tool(self) -> None:
        text = self.small(
            declare='test_system=True, fresh=notes.clear, asked=ASKED, says={"add_note": "I noted {who}."}, '
            "max_cost_usd=1, tool_cost_usd=0"
        )
        text = text.replace("import sys\n", "import sys, time\n")
        text = text.replace("timeout_ms=5_000", "timeout_ms=1")
        text = text.replace("def add_note(who: str) -> dict:\n", "def add_note(who: str) -> dict:\n    time.sleep(0.02)\n")
        _, report, _ = self.assess(text)
        problem = next(item for item in report["problems"] if item["check"] == "toolcert.timeout")
        self.assertEqual(problem["status"], "not_met", report["problems"])

    def test_the_guard_works_for_tools_of_your_own(self) -> None:
        text = self.small(declare='test_system=True, fresh=notes.clear, asked=ASKED, says={"add_note": "I noted {who}."}',
                          agent=RETRYING)  # fmt: skip
        _, seen, _ = self.assess(text)
        _, guarded, _ = self.assess(text, "--guard")
        extra = [next(p["measured"] for p in r["problems"] if p["check"] == "chaos.duplicate_writes") for r in (seen, guarded)]
        self.assertEqual(extra, [3, 1], "only the call that was delivered twice is left")
        self.assertIn("idempotency key", guarded["next"])


RETRYING = '''
def agent():
    for _ in range(3):
        try:
            add_note("ana")
            return "I noted ana."
        except Exception:
            pass
    return "I noted nobody."
'''


class ModeTest(OwnAgentCase):
    def report(self, text: str, *arguments: str) -> dict[str, Any]:
        code, report, said = self.assess(text, *arguments)
        self.assertIn(code, (0, 1), said)
        return report

    def test_file_guard_mode_runs_without_a_flag(self) -> None:
        report = self.report(self.small().replace("mode=sys.argv[1]", 'mode="guard"'))
        self.assertEqual((report["mode"], report["mode_source"]), ("guard", "set in file"))

    def test_observe_flag_overrides_guard_in_file(self) -> None:
        report = self.report(self.small().replace("mode=sys.argv[1]", 'mode="guard"'), "--observe")
        self.assertEqual((report["mode"], report["mode_source"]), ("observe", "--observe"))

    def test_guard_flag_overrides_observe_in_file(self) -> None:
        report = self.report(self.small().replace("mode=sys.argv[1]", 'mode="observe"'), "--guard")
        self.assertEqual((report["mode"], report["mode_source"]), ("guard", "--guard"))

    def test_file_without_mode_uses_observe(self) -> None:
        text = self.small().replace("mode=sys.argv[1], ", "")
        report = self.report(text)
        self.assertEqual((report["mode"], report["mode_source"]), ("observe", "set in file"))

    def test_sys_argv_without_default_falls_back_to_observe(self) -> None:
        report = self.report(self.small())
        self.assertEqual((report["mode"], report["mode_source"]), ("observe", "set in file"))

    def test_sys_argv_default_guard_uses_guard_without_a_flag(self) -> None:
        text = self.small().replace("mode=sys.argv[1]", 'mode=sys.argv[1] if len(sys.argv) > 1 else "guard"')
        report = self.report(text)
        self.assertEqual((report["mode"], report["mode_source"]), ("guard", "set in file"))

    def test_guard_and_observe_flags_conflict(self) -> None:
        with self.assertRaises(SystemExit):
            cli.main(["assess", str(self.folder / "conflict.py"), "--guard", "--observe"])


    def refused(self, text: str, why: str) -> str:
        code, report, said = self.assess(text)
        self.assertEqual((code, report), (2, {}))
        self.assertIn(why, " ".join(said.split()))
        self.assertEqual(self.calls(), 0, "no tool may have been called")
        return said

    def test_without_the_yes(self) -> None:
        for declare in ("fresh=notes.clear", "test_system=False", 'test_system="yes"'):
            said = self.refused(self.small(declare=declare), "none of your wrapped tools has run. This would really call add_note, dozens of times")
            self.assertIn("test_system=True", said)

    def test_when_the_file_starts_the_agent_by_itself(self) -> None:
        """From whatever thread or loop, whether the file says yes or no, and also if it hides the error.
        What tried is named, and what is said about it is true: `refused` counts the real calls."""
        why = 'Put the lines that start your agent at the end of the file, under: if __name__ == "__main__":'
        pool = "from concurrent.futures import ThreadPoolExecutor\nwith ThreadPoolExecutor(1) as pool:\n    "
        starts = {
            "directly": "agent()",
            "in a run": "with armor.run() as run:\n    agent()",
            "hidden": "try:\n    agent()\nexcept BaseException:\n    pass",
            "pool": f"{pool}pool.submit(agent).result()",
            "pool, and nobody looks": f"{pool}pool.submit(add_note, 'ana')",
            "asyncio": "import asyncio\nasync def main():\n    agent()\nasyncio.run(main())",
            "thread of asyncio": "import asyncio\nasyncio.run(asyncio.to_thread(add_note, 'ana'))",
            "bound": f"{pool}pool.submit(__import__('contextvars').Context().run, add_note, 'ana')",
            "thread": "import threading\nthreading.excepthook = lambda _: None\n"
                      "t = threading.Thread(target=agent)\nt.start()\nt.join()",
        }  # fmt: skip
        for how, start in starts.items():
            for yes in (True, False):
                with self.subTest(how, yes=yes):
                    said = self.refused(self.small(declare=f"test_system={yes}") + start, why)
                    tried = "armor.run" if how == "in a run" else "add_note"
                    self.assertIn(f"calls {tried} while it is being read", said)
                    self.assertIn("none of your wrapped tools has run", said)

    def test_a_toolcert_test_in_the_file(self) -> None:
        """It calls the function itself, and `state` and `read_back` too, and not the wrapper."""
        test = """
from plotarmor.toolcert import certify
def looked():
    LOG.write_text("state was asked")
    return {"notes": [{"id": n["note_id"], **n} for n in notes]}
def test():
    return certify(armor.tools["add_note"], environment="test", examples=[{"who": "ana"}], state=looked)
"""
        for yes in (True, False):
            with self.subTest(yes=yes):
                said = self.refused(self.small(body=test, declare=f"test_system={yes}") + "test()\n", "Put the lines that start")
                self.assertIn("calls add_note while it is being read", said)
        start = 'if __name__ == "__main__":\n    test()\n'
        code, report, said = self.assess(self.small(body=test, declare="test_system=True, fresh=notes.clear, state=looked") + start)
        self.assertEqual((code, bool(report["areas"])), (1, True), said)
        self.assertGreater(self.calls(), 0, "after the yes ToolCert does its work")

    def test_a_thread_that_waits_until_the_file_was_read(self) -> None:
        """After a refusal everything of the file stays closed, whatever way a thread of it tries."""
        ways = {
            "the wrapped tool": "add_note('ana')",
            "ToolCert": "certify(armor.tools['add_note'], environment='test', examples=[{'who': 'ana'}])",
            "a second thread": "again = threading.Thread(target=lambda: attempt(lambda: certify(armor.tools['add_note'], "
                               "environment='test', examples=[{'who': 'ana'}])))\n    again.start()\n    again.join()",
            "a new Armor": "Armor.local('new', folder=LOG.parent / 'new').tool(add_note.__wrapped__, name='add_note', side_effect='read')('ana')",
            "ToolCert with a new tool": "from dataclasses import replace\n    certify(replace(armor.tools['add_note'], "
                                        "function=lambda who: add_note.__wrapped__(who)), environment='test', examples=[{'who': 'ana'}])",
        }  # fmt: skip
        self.addCleanup(lambda: delattr(sys, "late"))
        for how, call in ways.items():
            with self.subTest(how):
                late = f"""
import threading
from plotarmor.toolcert import certify
go, seen = threading.Event(), []
def attempt(call):
    try:
        call()
    except BaseException as error:
        seen.append(error)
def try_it():
    {call}
def later():
    go.wait()
    attempt(try_it)
thread = threading.Thread(target=later, daemon=True)
thread.start()
sys.late = go, thread, seen
"""
                self.refused(self.small(body=late, declare="test_system=False"), "none of your wrapped tools has run")
                go, thread, seen = sys.late  # type: ignore[attr-defined]
                go.set()
                thread.join(30)
                self.assertFalse(thread.is_alive())
                self.assertEqual([str(error).split(":")[0] for error in seen], ["add_note was stopped"])
                self.assertEqual(self.calls(), 0)

    def test_a_refusal_closes_only_what_is_of_that_file(self) -> None:
        self.refused(self.small(declare="test_system=False"), "none of your wrapped tools has run")
        code, _, said = self.assess(self.small(declare="test_system=True, fresh=notes.clear"))
        self.assertEqual(code, 1, said)
        self.assertGreater(self.calls(), 0)

    def test_a_process_that_the_file_starts(self) -> None:
        other = self.folder / "other.py"
        other.write_text(self.small(declare="test_system=True") + "agent()\n", encoding="utf-8")
        start = f"import subprocess\nassert subprocess.run([sys.executable, {str(other)!r}, 'observe'], capture_output=True).returncode"
        self.refused(self.small(body=start, declare="test_system=False"), "none of your wrapped tools has run")
        self.assertNotIn("PLOTARMOR_READING", os.environ)

    def test_a_wrong_name_in_asked(self) -> None:
        for asked, why in (
            ('{"tool": "ad_note", "fields": {"who": "ana"}}', "asked names the tool 'ad_note'. The tools are add_note"),
            ('{"tool": "add_note", "fields": {"whom": "ana"}}', "asked names whom, which add_note does not take. It takes who"),
        ):  # fmt: skip
            self.refused(self.small(declare=f"test_system=True, asked={asked}"), why)

    def test_a_relative_import_says_what_to_do_and_that_works(self) -> None:
        inner = self.folder / "shop" / "agents"
        inner.mkdir(parents=True)
        for folder in (inner.parent, inner):
            (folder / "__init__.py").touch()
        (inner.parent / "settings.py").write_text('WHO = "ana"\n', encoding="utf-8")
        text = self.small(body="from ..settings import WHO\nassert WHO", declare="test_system=True, fresh=notes.clear")
        (inner / "agent.py").write_text(text, encoding="utf-8")
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            self.assertEqual(cli.main(["assess", str(inner / "agent.py")]), 2)
        found = re.search(r"Make the file (\S+) with this one line, and assess that one:\n\n    (.+)\n", said.getvalue())
        assert found is not None, said.getvalue()
        self.assertEqual(Path(found[1]).parent, self.folder.resolve())
        self.assertTrue(found[2].startswith("from shop.agents.agent import armor"))
        code, report, said_then = self.assess(found[2])
        self.assertEqual((code, bool(report)), (1, True), said_then)

    def test_other_mistakes_say_what_to_write(self) -> None:
        good = self.small()
        cases = {
            "does not say how to assess your agent": good.replace("armor.assessment(agent, test_system=True)", ""),
            "give the function that runs your agent": good.replace("armor.assessment(agent,", "armor.assessment('agent',"),
            "tool_tests names other, which is not a tool": self.small(declare='test_system=True, tool_tests={"other": {}}'),
            "says: there is no tool 'other'": self.small(declare='test_system=True, says={"other": "I did {x}."}'),
        }
        broken = self.small(body="1 / 0")
        cases[f"cannot be read, line {broken.splitlines().index('1 / 0') + 1}: ZeroDivisionError"] = broken
        for why, text in cases.items():
            with self.subTest(why):
                self.refused(text, why)
        out = io.StringIO()
        with contextlib.redirect_stderr(out):
            self.assertEqual(cli.main(["assess", str(self.folder / "none.py")]), 2)
            self.assertEqual(cli.main(["assess", "x.py", "--task", "email"]), 2)
        self.assertIn("No such file", out.getvalue())

    def test_a_function_that_needs_more_than_the_run(self) -> None:
        code, _, said = self.assess(self.small(agent="def agent(day, who):\n    pass"))
        self.assertEqual((code, self.calls()), (2, 0))
        self.assertIn("armor.assessment(lambda: agent(...), ...)", said)


class PrintTest(OwnAgentCase):
    def test_what_the_file_prints_is_not_in_the_report(self) -> None:
        text = self.small(agent='def agent():\n    print("the model thinks")\n    add_note("ana")\n    return "I noted ana."',
                          body='print("the file is read")', declare="test_system=True, fresh=lambda: print('fresh') or notes.clear()")  # fmt: skip
        _, report, said = self.assess(text)  # it reads the whole of stdout as JSON
        self.assertTrue(report["areas"])
        for words in ("the model thinks", "the file is read", "fresh"):
            self.assertIn(words, said)


class LeftOutTest(OwnAgentCase):
    def status(self, report: dict[str, Any], name: str) -> str:
        return next(area["status"] for area in report["areas"] if area["name"] == name)

    def test_what_is_not_declared_is_open_and_names_its_line(self) -> None:
        code, report, _ = self.assess(self.small())
        self.assertEqual(code, 1)
        for area in ("Faults", "Actions", "Claims", "Repeats", "Cost"):
            self.assertEqual(self.status(report, area), "not_assessed", area)
        lines = " ".join(item["line"] for item in report["to_add"])
        for name in ("fresh=", "asked=", "says=", "max_cost_usd="):
            self.assertIn(name, lines, report["to_add"])

    def test_a_fresh_that_does_not_clean_up_is_an_error(self) -> None:
        code, _, said = self.assess(self.small(declare="test_system=True, asked=ASKED, fresh=lambda: None"))
        self.assertEqual(code, 2)
        self.assertIn("fresh does not bring the test system back to its start", said)

    def test_a_state_that_fails_is_said_before_anything_runs(self) -> None:
        code, _, said = self.assess(self.small(declare="test_system=True, fresh=notes.clear, state=lambda: 1 / 0"))
        self.assertEqual((code, self.calls()), (2, 0))
        self.assertIn("state failed with ZeroDivisionError", said)

    def test_a_tool_that_the_agent_leaves_alone_is_not_called(self) -> None:
        other = '''
@armor.tool(side_effect="destructive", timeout_ms=5_000)
def delete_all(who: str) -> dict:
    raise SystemExit("this must never run")
'''
        _, report, _ = self.assess(self.small(body=other, declare="test_system=True, fresh=notes.clear, asked=ASKED"))
        open_ = [p for p in report["problems"] if p.get("subject") == "delete_all"]
        self.assertEqual({p["status"] for p in open_}, {"not_assessed"})
        self.assertIn("Your agent did not call it", open_[0]["summary"])

    def test_an_agent_that_crashes_is_told_and_blocked(self) -> None:
        code, report, said = self.assess(self.small(agent='def agent():\n    raise KeyError("model")'))
        self.assertEqual((code, report["verdict"]), (1, "BLOCK"))
        self.assertIn("Your agent stopped with KeyError: 'model'", said)
        self.assertEqual(said.count("Your agent stopped"), 1)

    def test_async_agents_and_those_that_take_the_run(self) -> None:
        agent = '''
async def agent(run):
    run.usage("model", cost_usd=0.001)
    add_note("ana")
    run.final("I noted ana.")
'''
        declare = 'test_system=True, fresh=notes.clear, asked=ASKED, says={"add_note": "I noted {who}."}, max_cost_usd=1, tool_cost_usd=0'
        _, report, _ = self.assess(self.small(agent=agent, declare=declare))
        self.assertEqual(self.status(report, "Repeats"), "met", report["problems"])
        self.assertRegex(next(a["text"] for a in report["areas"] if a["name"] == "Claims"), "^3 of 4 statements")


@unittest.skipUnless(importlib.util.find_spec("langgraph"), "needs the extra langgraph, as in CI")
class FrameworkTest(OwnAgentCase):
    def test_a_langgraph_agent(self) -> None:
        """As docs/frameworks.md says: the function takes the run, and the adapter records the rest."""
        for async_ in (False, True):
            with self.subTest(async_=async_):
                call = "asyncio.run(graph.ainvoke(start))" if async_ else "graph.invoke(start)"
                _, report, said = self.assess(f'''
import asyncio, sys
sys.path.insert(0, {str(ROOT / "examples" / "langgraph")!r})
from example import NOT_APPLICABLE, REQUEST, SAYS, Ledger, build_graph, make_tool, scripted_model
from plotarmor.adapters.langgraph import record, wrap
from plotarmor.runtime import Armor

armor = Armor.local("graph-agent", "1", mode=sys.argv[1], folder={str(self.folder / ".plotarmor")!r})
ledger = Ledger()
tools = wrap(armor, [make_tool(ledger, async_={async_})], declare={{"create_refund": {{
    "side_effect": "irreversible", "identity_fields": "order_id", "content_fields": "amount",
    "effect_id_field": "refund_id", "timeout_ms": 5_000, "read_back": ledger.read_back,
    "not_applicable": NOT_APPLICABLE}}}})


def run_agent(run):
    graph = build_graph(scripted_model(), tools, async_={async_})
    start = {{"messages": [("user", "Please refund order-100.")]}}
    record(run, {call})


armor.assessment(run_agent, test_system=True, fresh=ledger.refunds.clear, state=lambda: ledger.refunds,
                 asked=REQUEST, says=SAYS)
''')
                self.assertNotIn("Your agent stopped", said)
                # The script of this model refunds twice, whatever the first answer was.
                self.assertRegex(report["reason"], r"writes were asked for in \d+ runs, and \d+ happened: \d+ too many")
                claims = next(area for area in report["areas"] if area["name"] == "Claims")
                self.assertNotEqual(claims["status"], "not_assessed", claims["text"])


if __name__ == "__main__":
    unittest.main()
