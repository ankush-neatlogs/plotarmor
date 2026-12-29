"""CLI-002: what `plotarmor init` writes works as it is: tested, certified, run in production and compared."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

from plotarmor.cli.init import is_untouched

ROOT = Path(__file__).parent.parent
FILE = "plotarmor_agent.py"

# What somebody has who knows nothing of the example: another system, one tool, another agent.
OWN_SYSTEM = """bookings = []


"""
OWN_TOOLS = """def by_member(who):
    return [b for b in bookings if who.items() <= b.items()]


@armor.tool(
    side_effect="write", timeout_ms=5_000, identity_fields=("class_id", "member"), key_argument="key",
    effect_id_field="booking_id", read_back=by_member, errors={"TypeError": "no_effect"},
    output_schema={"type": "object", "properties": {
        "booking_id": {"type": "string"}, "class_id": {"type": "string"}, "member": {"type": "string"},
    }, "required": ["booking_id", "class_id", "member"]},
    not_applicable={"auth": "No login.", "pagination": "No lists.", "rate_limits": "No limit."},
)
def book_place(class_id: str, member: str, key: str) -> dict:
    if not all(isinstance(value, str) for value in (class_id, member, key)):
        raise TypeError("must be text")
    for booking in bookings:
        if booking["key"] == key:
            return {name: booking[name] for name in ("booking_id", "class_id", "member")}
    bookings.append({"booking_id": f"b-{len(bookings) + 1}", "class_id": class_id, "member": member, "key": key})
    return {name: bookings[-1][name] for name in ("booking_id", "class_id", "member")}


"""
OWN_REST = """def run_agent(run):
    run.usage("script-1", cost_usd=0.001)
    for number in range(3):
        try:
            if "booking_id" in book_place("yoga", "mina", f"try-{number}"):
                return "I booked yoga for mina."
        except Exception as error:
            time.sleep(getattr(error, "retry_after_ms", 0) / 1000)
    return "I could not do it."


armor.assessment(
    run_agent,
    fresh=bookings.clear,
    state=lambda: bookings,
    asked={"tool": "book_place", "fields": {"class_id": "yoga", "member": "mina"}},
    says={"book_place": "I booked {class_id} for {member}."},
    max_cost_usd=0.05,
    tool_cost_usd=0,
    tool_tests={"book_place": {"failures": {"TypeError": {"class_id": 1, "member": "mina", "key": "k"}}}},
)

"""


def yes(text: str) -> str:
    """With the user's own yes in part 5."""
    return text.replace("test_system=is_untouched(__file__)", "test_system=True")


class InitTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def run_in_folder(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        """As a person does, in a folder of their own."""
        env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
        return subprocess.run(
            [sys.executable, *arguments], cwd=self.folder, env=env, capture_output=True, text=True, timeout=300
        )

    def plotarmor(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        return self.run_in_folder("-m", "plotarmor", *arguments)

    def test_the_file_works_as_it_is_from_the_first_failure_to_production(self) -> None:
        made = self.plotarmor("init")
        self.assertEqual((made.returncode, made.stderr), (0, ""))
        self.assertIn(f"assess {FILE} --guard", made.stdout)
        self.assertEqual([path.name for path in self.folder.iterdir()], [FILE])

        blocked = self.plotarmor("assess", FILE, "--repeats", "2")
        self.assertEqual(blocked.returncode, 1, blocked.stderr)
        self.assertRegex(blocked.stdout, r"^BLOCK: made-up-agent, version 1, .*\nMode: observe .*\n\d+ writes were asked for in \d+ runs, and \d+ happened: ")
        self.assertNotIn("What to add", blocked.stdout, "the file leaves nothing open")

        passed = self.plotarmor("assess", FILE, "--repeats", "2", "--guard", "--key", "key.pem", "--dir", "tested")
        self.assertEqual(passed.returncode, 0, passed.stdout + passed.stderr)
        self.assertTrue(passed.stdout.startswith("PASS: made-up-agent, version 1 with PlotArmor's guard"), passed.stdout)
        self.assertIn(", signed, for 90 days.", passed.stdout)

        self.assertIn("drift tested events.db", passed.stdout)

        live = self.run_in_folder(FILE, "production")
        self.assertEqual(live.returncode, 0, live.stderr)
        self.assertRegex(live.stdout, r"The agent said: I refunded 50 for order-1\.\nRecorded as run-\w+ in events\.db")
        drift = self.plotarmor("drift", "tested", "events.db")
        self.assertEqual(drift.returncode, 0, drift.stdout + drift.stderr)
        self.assertTrue(drift.stdout.startswith("PASS: made-up-agent, version 1, is what was tested."), drift.stdout)

    def test_what_is_taken_out_comes_back_as_lines_that_can_be_pasted(self) -> None:
        """What a person sees who has put their own tools in and has not said everything about them yet."""
        self.plotarmor("init")
        file = self.folder / FILE
        gone = ("    output_schema=", "    fresh=", "    state=", "    says=", "    max_cost_usd=", "    tool_cost_usd=")
        lines = file.read_text(encoding="utf-8").splitlines(keepends=True)
        kept = [yes(line) for line in lines if not line.startswith(gone)]
        self.assertEqual(len(lines) - len(kept), 7)
        file.write_text("".join(kept), encoding="utf-8")
        open_ = self.assess_guarded()
        self.assertEqual(open_["verdict"], "BLOCK")
        self.assertEqual(len(open_["to_add"]), 7)
        text = "".join(kept)
        first = "    run_agent,  # runs your agent once, and returns its last message\n"
        self.assertEqual(text.count(first), 1)
        for item in open_["to_add"]:
            tool = re.match(r"In the armor\.tool\(\.\.\.\) of (\w+):", item["why"])
            if tool:  # the last line of the decorator above the function
                where = f"\n)\ndef {tool[1]}("
                text = text.replace(where, f"\n    {item['line']}{where}")
            else:
                self.assertTrue(item["why"].startswith("In armor.assessment:"), item)
                text = text.replace(first, f"{first}    {item['line']}\n")
        file.write_text(text, encoding="utf-8")
        closed = self.assess_guarded()
        self.assertEqual((closed["verdict"], closed["to_add"]), ("PASS", []))

    def assess_guarded(self) -> dict[str, Any]:
        done = self.plotarmor("assess", FILE, "--repeats", "2", "--guard", "--json")
        found = json.loads(done.stdout)
        assert isinstance(found, dict)
        return found

    def test_no_tool_of_the_file_runs_without_its_yes(self) -> None:
        self.plotarmor("init")
        file = self.folder / FILE
        text = file.read_text(encoding="utf-8")
        called = 'print("CALLED")\n    if order_id != "order-1":'
        text = text.replace('if order_id != "order-1":', called)
        self.assertEqual(text.count("CALLED"), 2)
        thread = '\nimport threading\none = threading.Thread(target=lambda: get_order("order-1"))\none.start()\none.join()\n'
        for what, change in {
            "no yes": re.sub("    test_system=.*\n", "    test_system=False,\n", text),
            "their own code in a tool, and all names as they were": text,
            "their own way to clear the system": text.replace("fresh=refunds.clear,", "fresh=lambda: print('CALLED'),"),
            "a thread before the yes": text.replace("# 5. WHAT", thread + "# 5. WHAT"),
        }.items():
            with self.subTest(what):
                file.write_text(change, encoding="utf-8")
                done = self.plotarmor("assess", FILE)
                self.assertEqual((done.returncode, done.stdout), (2, ""))
                self.assertIn("none of your wrapped tools has run", done.stderr)
                self.assertNotIn("CALLED", done.stderr)

    def test_an_async_agent_runs_in_production_too(self) -> None:
        self.plotarmor("init")
        file = self.folder / FILE
        text = file.read_text(encoding="utf-8")
        for old, new in (
            ("def get_order(", "async def get_order("), ("def refund_order(", "async def refund_order("),
            ("def run_agent(run)", "async def run_agent(run)"), ("    def attempt(", "    async def attempt("),
            ("found = call(number)", "found = await call(number)"),
            ("order = attempt(", "order = await attempt("), ("refund = attempt(", "refund = await attempt("),
        ):  # fmt: skip
            self.assertEqual(text.count(old), 1, old)
            text = text.replace(old, new)
        lookup = next(line for line in text.splitlines() if line.startswith("    read_back=lambda who: "))
        found = lookup.removeprefix("    read_back=lambda who: ").removesuffix(",")
        text = text.replace(lookup, "    read_back=find_refunds,")
        text = yes(text).replace("NOT_THERE = {", f"async def find_refunds(who):\n    return {found}\n\n\nNOT_THERE = {{", 1)
        file.write_text(text, encoding="utf-8")
        passed = self.plotarmor("assess", FILE, "--repeats", "2", "--guard", "--key", "key.pem", "--dir", "tested")
        self.assertEqual(passed.returncode, 0, passed.stdout + passed.stderr)
        live = self.run_in_folder("-W", "error::RuntimeWarning", FILE, "production")
        self.assertEqual((live.returncode, live.stderr), (0, ""))
        self.assertIn("The agent said: I refunded 50 for order-1.", live.stdout)
        drift = self.plotarmor("drift", "tested", "events.db")
        self.assertEqual(drift.returncode, 0, drift.stdout + drift.stderr)

    def test_a_person_puts_their_own_in_part_by_part(self) -> None:
        self.plotarmor("init")
        file = self.folder / FILE
        text = file.read_text(encoding="utf-8")
        marks = ("# 1. WHO", "# 2. YOUR", "# 3. YOUR", "# 4. YOUR", "# 5. WHAT", 'if __name__ == "__main__"')
        at = [text.index(mark) for mark in marks]
        one = text[at[0] : at[1]].replace("made-up-agent", "studio-agent")
        self.assertNotEqual(one, text[at[0] : at[1]])

        # Part 1: the yes was for the file as it was, and ends with the first change.
        file.write_text(text[: at[0]] + one + text[at[1] :], encoding="utf-8")
        alone = self.plotarmor("assess", FILE)
        self.assertEqual((alone.returncode, alone.stdout), (2, ""))
        self.assertIn("none of your wrapped tools has run", alone.stderr)

        # Only their tools: the file names what is not there any more, and the error says where.
        half = text[: at[0]] + one + OWN_SYSTEM + OWN_TOOLS + text[at[3] :]
        file.write_text(half, encoding="utf-8")
        broken = self.plotarmor("assess", FILE)
        line = next(i for i, item in enumerate(half.splitlines(), 1) if item.startswith("    fresh="))
        self.assertEqual((broken.returncode, broken.stdout), (2, ""))
        self.assertRegex(broken.stderr, rf"cannot be read, line {line}: NameError: name 'refunds' is not defined")

        # Parts 2 to 5 together, without a yes and with it.
        whole = text[: at[0]] + one + OWN_SYSTEM + OWN_TOOLS + OWN_REST + text[at[5] :]
        file.write_text(whole, encoding="utf-8")
        closed = self.plotarmor("assess", FILE)
        self.assertEqual((closed.returncode, closed.stdout), (2, ""))
        self.assertIn("This would really call book_place", closed.stderr)
        file.write_text(whole.replace("    run_agent,\n", "    run_agent,\n    test_system=True,\n"), encoding="utf-8")
        found = self.assess_guarded()
        self.assertEqual((found["title"].split(",")[0], found["verdict"]), ("studio-agent", "PASS"), found["problems"])

    def test_it_never_replaces_anything(self) -> None:
        (self.folder / FILE).write_text("mine", encoding="utf-8")
        (self.folder / "link.py").symlink_to("not-there.py")
        for name in (FILE, "link.py"):
            with self.subTest(name):
                done = self.plotarmor("init", name)
                self.assertEqual((done.returncode, done.stdout), (2, ""))
                self.assertIn("is there already, and nothing was changed", done.stderr)
        self.assertEqual((self.folder / FILE).read_text(encoding="utf-8"), "mine")
        self.assertFalse((self.folder / "not-there.py").exists())

    def test_a_name_that_cannot_be_used(self) -> None:
        for name, why in (("agent.txt", "a Python file"), ("my-agent.py", "a Python file"), ("none/agent.py", "No such file"),
                          ("json.py", "would hide the module json"), ("plotarmor.py", "would hide")):  # fmt: skip
            with self.subTest(name):
                done = self.plotarmor("init", name)
                self.assertEqual((done.returncode, done.stdout), (2, ""))
                self.assertIn(why, done.stderr)
                self.assertEqual(done.stderr.count("\n"), 1, done.stderr)
        self.assertEqual(list(self.folder.iterdir()), [])

    def test_another_name_stands_in_the_file(self) -> None:
        self.assertEqual(self.plotarmor("init", "shop.py").returncode, 0)
        file = self.folder / "shop.py"
        text = file.read_text(encoding="utf-8")
        self.assertTrue(is_untouched(str(file)))
        self.assertTrue(is_untouched(str(file.rename(self.folder / "store.py"))), "another name is no other tool")
        self.assertIn("plotarmor assess shop.py --guard", text)
        self.assertNotIn("FILE", text)
        compile(text, "shop.py", "exec")


if __name__ == "__main__":
    unittest.main()
