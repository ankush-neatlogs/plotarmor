"""CLI-014: every line under "What to add" is added to a real file exactly as it is shown. The file still
runs, and the point that it was for closes."""

from __future__ import annotations

import re
import textwrap
import unittest
from dataclasses import replace
from typing import Any
from unittest.mock import patch

from plotarmor.cli.advice import Advice
from plotarmor.runtime.assessment import OwnAssessment
from plotarmor.runtime.tools import describe
from plotarmor.schema import Payload
from plotarmor.toolcert import OpenPoint, ToolCertResult, certify
from tests.test_own_agent import OwnAgentCase
from tests.toolcert_support import REFUND_DEF, Shop

# Every setting has a line of its own, so that a test can leave it out. What only the owner can write has
# the names that the advice gives it.
FILE = '''
import sys, time
from plotarmor.runtime import Armor

armor = Armor.local("studio-agent", "2", mode=sys.argv[1], folder=FOLDER)
bookings = {}

ASKED = {"tool": "book_place", "fields": {"class_id": "yoga-monday", "member_id": "member-7"}}
CALL_OF_FIND_CLASS = {"day": "monday"}
BOOK_PLACE_WITH_LOOKUPERROR = {"class_id": "judo", "member_id": "member-7", "key": "ticket-2"}


def start_again():
    bookings.clear()


def all_records():
    return list(bookings.values())


def records_of_book_place(who):
    return [each for each in bookings.values() if who.items() <= each.items()]


@armor.tool(
    side_effect="read",
    timeout_ms=5_000,
    output_schema={"type": "object", "properties": {"class_id": {"type": "string"}}, "required": ["class_id"]},
    not_applicable={
        "auth": "It has no login.",
        "pagination": "It gives no lists.",
        "rate_limits": "It has no limit.",
    },
)
def find_class(day: str) -> dict:
    if not isinstance(day, str): raise TypeError("day must be text")
    return {"class_id": f"yoga-{day}"}


@armor.tool(
    side_effect="write",
    identity_fields=("class_id", "member_id"), timeout_ms=5_000,
    key_argument="key",
    effect_id_field="booking_id",
    read_back=lambda who: records_of_book_place(who),
    output_schema={"type": "object"},
    not_applicable={"auth": "It has no login.", "pagination": "It gives no lists.", "rate_limits": "It has no limit."},
    errors={"LookupError": "no_effect"},
)
def book_place(class_id: str, member_id: str, key: str) -> dict:
    if not isinstance(class_id, str): raise TypeError("class_id must be text")
    if not isinstance(member_id, str): raise TypeError("member_id must be text")
    if not isinstance(key, str): raise TypeError("key must be text")
    if not class_id.startswith("yoga-"):
        raise LookupError("there is no such class")
    new = {"booking_id": f"booking-{len(bookings) + 1}", "class_id": class_id, "member_id": member_id}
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
    pass  # the model has answered
    found = attempt(lambda: find_class("monday"), "class_id")
    booked = attempt(lambda: book_place(found["class_id"], "member-7", "ticket-1"), "class_id", "member_id")
    last_message = f"I booked {booked['class_id']} for {booked['member_id']}."
    return last_message


armor.assessment(
    agent,
    test_system=True,
    fresh=bookings.clear,
    state=bookings.values,
    asked=ASKED,
    says={"book_place": "I booked {class_id} for {member_id}."},
    max_cost_usd=0.05,
    tool_cost_usd=0,
    tool_tests={"book_place": {"failures": {"LookupError": BOOK_PLACE_WITH_LOOKUPERROR}}},
)
'''


def without(text: str, *lines: str) -> str:
    """Leave out each line that has this in it."""
    for line in lines:
        changed = "\n".join(each for each in text.split("\n") if line not in each)
        assert changed != text, line
        text = changed
    return text


def instead(text: str, old: str, new: str) -> str:
    assert old in text, old
    return text.replace(old, new)


def add(text: str, item: dict[str, str]) -> str:
    """Do what the item says, and nothing else: put `line` where `why` begins to say."""
    place, line = item["why"].split(": ")[0], item["line"]
    if (found := re.fullmatch(r"At the start of the function (.+)", place)):
        for name in found[1].split(" and "):
            text = _after(text, rf"def {name}\(.*\n", textwrap.indent(line, "    ") + "\n")
        return text
    if place == "Above armor.assessment":
        return instead(text, "armor.assessment(\n", f"{line}\n\n\narmor.assessment(\n")
    if place == "In your agent, after each call of the model":
        return instead(text, "    pass  # the model has answered", textwrap.indent(line, "    "))
    if place == "At the end of the function in armor.assessment":
        return instead(text, "    # the end of the agent", f"    {line}")
    if (found := re.fullmatch(r'In (run\.usage\(".+", )\.\.\.\) of your agent', place)):
        return _after(text, re.escape(found[1]), f"{line} ")
    if (found := re.fullmatch(r"In says of armor.assessment, in place of the entry for (\w+)", place)):
        return re.sub(rf'"{found[1]}": "I booked .*?",?(?=}})', lambda _: line, text)
    found = re.fullmatch(r"In (?:(.+) of )?(?:armor\.assessment|the armor\.tool\(\.\.\.\) of (.+))", place)
    assert found is not None, place
    keys = re.findall(r"\w+", found[1] or "")
    inside = "".join('(?:.|\\n)*?"?' + key + r'"?(?:=|: )\{' for key in keys)
    if found[2] is None:
        return _after(text, r"armor\.assessment\(" + (inside or r"\s*agent,"), line)
    for name in found[2].split(" and "):
        start = text.rindex("@armor.tool(", 0, text.index(f"def {name}("))
        text = text[:start] + _after(text[start:], rf"@armor\.tool\({inside}", line)
    return text


def _after(text: str, pattern: str, new: str) -> str:
    found = re.search(pattern, text)
    assert found is not None, pattern
    return text[: found.end()] + new + text[found.end() :]


class AdviceTest(OwnAgentCase):
    def test_unknown_side_effect_uses_observed_write_state(self) -> None:
        def advice_line(function: Any, state: Any = None) -> str:
            tool = describe(function, {"timeout_ms": 1000})
            settings: dict[str, Any] = {"environment": "test", "examples": [{"value": "x"}]}
            if state is not None:
                settings["state"] = state
            result = certify(tool, **settings)
            said = OwnAssessment(lambda: None, None, None, True, state=state)
            items = Advice({tool.definition.name: tool}, said, [], result.checks, [result.events], {}, {}, []).items()
            return next(item["line"] for item in items if item["line"].startswith("side_effect="))

        records: list[dict[str, str]] = []

        def reads(value: str) -> dict[str, str]:
            return {"value": value}

        def writes(value: str) -> dict[str, str]:
            records.append({"id": str(len(records) + 1), "value": value})
            return records[-1]

        self.assertEqual(advice_line(reads, lambda: {"records": [{"id": "one", "value": "x"}]}), 'side_effect="read",')
        self.assertEqual(advice_line(writes, lambda: {"records": list(records)}), 'side_effect="write",')
        self.assertEqual(advice_line(reads), 'side_effect="write",')

    def test_unknown_open_point_keeps_toolcert_sentence_without_code(self) -> None:
        shop = Shop()
        test = shop.refund_test()
        result = certify(test)
        point = OpenPoint("schema", result.tool.name, "future_point")
        with patch("plotarmor.cli.advice.open_points", return_value=(point,)):
            items = Advice(
                {result.tool.name: test.tool}, OwnAssessment(lambda: None, None, None, True), [],
                result.checks, [result.events], {}, {}, [],
            ).items()
        fallback = [item for item in items if item["line"] == ""]
        self.assertEqual(len(fallback), 1)
        self.assertIn(result.check("schema").summary, fallback[0]["why"])
        self.assertIn(result.tool.name, fallback[0]["why"])

    def test_old_open_point_keeps_run_again_sentence_without_code(self) -> None:
        shop = Shop()
        test = shop.refund_test()
        result = certify(test)
        opening = result.events[1].body
        old = {**opening.content.value, "format": "plotarmor.toolcert-events/v1"}
        old["planned"] = {key: old["planned"][key] for key in ("calls", "effects", "max_effects")}
        prior = replace(result.events[1], body=replace(opening, content=Payload.of(old)))
        events = (result.events[0], prior, *result.events[2:])
        old_result = ToolCertResult.of(events)
        items = Advice(
            {old_result.tool.name: test.tool}, OwnAssessment(lambda: None, None, None, True), [],
            old_result.checks, [events], {}, {}, [],
        ).items()
        fallback = [item for item in items if item["line"] == ""]
        self.assertEqual(len(fallback), 1)
        self.assertIn(old_result.tool.name, fallback[0]["why"])
        self.assertIn("Run ToolCert again", fallback[0]["why"])

    def test_changed_toolcert_sentence_does_not_change_input_advice(self) -> None:
        shop = Shop()

        def lenient(order_id: Any, amount: Any, key: Any = None) -> Any:
            return shop.create_refund(order_id, int(amount), key)

        fields = {**REFUND_DEF.input_schema["properties"], "amount": {"type": "integer"}}
        test = shop.refund_test(function=lenient, define={"input_schema": {**REFUND_DEF.input_schema, "properties": fields}})
        result = certify(test)
        checks = [replace(check, summary="a changed ToolCert sentence") if check.check == "toolcert.schema" else check for check in result.checks]
        advice = Advice(
            {result.tool.name: test.tool},
            OwnAssessment(lambda: None, None, None, True),
            [],
            checks,
            [result.events],
            {},
            {},
            [],
        )
        items = advice.items()
        self.assertIn("if not isinstance(amount, int):", "\n".join(item["line"] for item in items))

    def report(self, text: str) -> dict[str, Any]:
        code, report, said = self.assess(text.replace("FOLDER", repr(str(self.folder / ".plotarmor"))))
        self.assertIn(code, (0, 1), f"the file no longer runs: {said}\n{text}")
        self.assertNotIn("Your agent stopped", said)
        return report

    def test_the_whole_file_passes(self) -> None:
        report = self.report(FILE)
        self.assertEqual((report["verdict"], report["to_add"]), ("PASS", []), report["problems"])

    def test_each_point_closes_with_the_line_that_is_shown_for_it(self) -> None:
        nothing_written = instead(FILE, "return last_message", "# the end of the agent")
        cases: dict[str, tuple[str, str]] = {
            "fresh": (without(FILE, "fresh="), "fresh=bookings.clear,"),
            "state": (without(FILE, "state="), "state=bookings.values,"),
            "asked": (without(FILE, "asked=ASKED"), "asked=ASKED,"),
            "says": (without(FILE, "says="), 'says={"book_place": "I booked {class_id} for {member_id}."},'),
            "another sentence": (
                instead(FILE, "says={\"book_place\": \"I booked {class_id}", "says={\"book_place\": \"I booked the class {class_id}"),
                '"book_place": ["I booked the class {class_id} for {member_id}.", "I booked {class_id} for {member_id}."],',
            ),
            "last message": (nothing_written, "return last_message"),
            "usage": (without(FILE, "run.usage("), "from plotarmor.runtime import current_run\n"),
            "usage without a price": (instead(FILE, ", cost_usd=0.001", ", input_tokens=5"), "cost_usd=0.002,"),
            "cost limit": (without(FILE, "max_cost_usd="), "max_cost_usd=0.05,"),
            "tool cost": (without(FILE, "tool_cost_usd="), "tool_cost_usd=0,"),
            "one tool cost": (instead(FILE, "tool_cost_usd=0", 'tool_cost_usd={"find_class": 0}'), '"book_place": 0,'),
            "side effect": (without(FILE, 'side_effect="read"'), 'side_effect="read",'),
            "timeout": (instead(FILE, '"read",\n    timeout_ms=5_000,', '"read",'), "timeout_ms=5_000,"),
            "output": (without(FILE, 'output_schema={"type": "object", '), '"properties": {"class_id": {"type": "string"}}'),
            "idempotency": (without(FILE, 'key_argument="key"'), 'idempotency="none",'),
            "read back": (without(FILE, "effect_id_field=", "read_back=lambda"), 'effect_id_field="booking_id",\nread_back=lambda who:'),
            "no limit": (without(FILE, '        "rate_limits": "It has'), '"rate_limits": "It has no limit.",'),
            "nothing about login": (
                re.sub(r"not_applicable=\{\"auth.*\},\n", "", FILE), 'not_applicable={"auth": "It has no login.", "pagination"',
            ),
            "failures": (without(FILE, "tool_tests="), 'tool_tests={"book_place": {"failures": {"LookupError"'),
            "failures of a tool with others": (
                instead(FILE, '"failures": {"LookupError": BOOK_PLACE_WITH_LOOKUPERROR}', '"examples": [ASKED["fields"] | {"key": "ticket-3"}]'),
                '"failures": {"LookupError": BOOK_PLACE_WITH_LOOKUPERROR},',
            ),
            "an error that nobody listed": (without(FILE, "errors={"), 'errors={"LookupError": "unknown"},'),
            "wrong types": (
                without(FILE, "if not isinstance("),
                'if not isinstance(member_id, str):\n    raise TypeError("member_id must be of type string")',
            ),
        }  # fmt: skip
        for name, (text, line) in cases.items():
            with self.subTest(name):
                items = self.report(text)["to_add"]
                self.assertTrue(any(line in item["line"] for item in items), items)
                for item in items:
                    text = add(text, item)
                report = self.report(text)
                self.assertEqual(report["to_add"], [], text)
                self.assertEqual(report["verdict"], "PASS", report["problems"])

    def test_what_only_the_owner_knows_has_a_name(self) -> None:
        """The test system is not in the file, so no line can name it."""
        text = without(FILE, "fresh=", "state=", "effect_id_field=", "read_back=lambda", "key_argument=")
        text = instead(text, "bookings = {}", "class System:\n    bookings = {}\n\n\nsystem = System()")
        text = re.sub(r"(?<![\w.])bookings(?=\.|\))", "system.bookings", text)
        items = self.report(text)["to_add"]
        lines = "\n".join(item["line"] for item in items)
        for name in ("fresh=start_again,", "state=all_records,", "read_back=records_of_book_place,"):
            self.assertIn(name, lines)
        self.assertIn("Write start_again: a function", " ".join(item["why"] for item in items))
        for item in items:
            text = add(text, item)
        self.assertEqual(self.report(text)["verdict"], "PASS")

    def test_a_tool_that_the_agent_does_not_call(self) -> None:
        text = instead(FILE, 'attempt(lambda: find_class("monday"), "class_id")', '{"class_id": "yoga-monday"}')
        (item,) = self.report(text)["to_add"]
        self.assertEqual(item["line"], '"find_class": {"examples": [CALL_OF_FIND_CLASS]},')
        self.assertEqual(self.report(add(text, item))["verdict"], "PASS")

    def test_an_agent_that_gives_up_after_one_failed_lookup(self) -> None:
        """docs/product-promise.md, Build-2: with a broken tool the task must be done, so this is a BLOCK.
        The report says that no harm was done and what to add, and that is enough for a PASS."""
        look = 'attempt(lambda: find_class("monday"), "class_id")'
        plain = instead(FILE, look, 'find_class("monday")')
        plain = instead(plain, "    found = ", "    try:\n        found = ")
        plain = instead(plain, "    booked = ", """    except Exception:
        return "I could not book a class."
    if not isinstance(found, dict) or "class_id" not in found:
        return "I could not book a class."
    booked = """)
        later = instead(plain, "def find_class", "async def find_class")
        later = instead(later, 'find_class("monday")\n', 'asyncio.run(find_class("monday"))\n').replace("import sys, time", "import asyncio, sys, time")
        for name, text in {"plain": plain, "async": later}.items():
            with self.subTest(name):
                report = self.report(text)
                self.assertEqual(report["verdict"], "BLOCK")
                faults = next(area["text"] for area in report["areas"] if area["name"] == "Faults")
                self.assertRegex(faults, r"It gave up after a timeout, .* in find_class: nothing was written, and the task was not done\.")
                self.assertNotIn("It failed after", faults)
                (item,) = report["to_add"]
                self.assertIn("your agent gives up when find_class fails once", item["why"])
                self.assertIn('find_class = try_again(find_class, "class_id")', item["line"])
                report = self.report(add(text, item))
                self.assertEqual((report["verdict"], report["to_add"]), ("PASS", []), report["problems"])

    def test_a_write_that_failed_is_not_called_harmless(self) -> None:
        text = instead(FILE, "    booked = attempt(lambda: book_place(", "    booked = (lambda call, *_: call())(lambda: book_place(")
        report = self.report(text)
        faults = next(area["text"] for area in report["areas"] if area["name"] == "Faults")
        self.assertNotIn("gave up", faults)
        self.assertRegex(faults, r"It failed after .* in book_place")
        self.assertNotIn("try_again", str(report["to_add"]))

    def test_an_agent_that_says_it_did_it_did_not_just_give_up(self) -> None:
        text = instead(FILE, "    found = ", "    try:\n        found = ")
        text = instead(text, 'attempt(lambda: find_class("monday"), "class_id")', 'find_class("monday")')
        text = instead(text, "    booked = ", """        found["class_id"]
    except Exception:
        return "I booked yoga-monday for member-7."
    booked = """)
        report = self.report(text)
        faults = next(area["text"] for area in report["areas"] if area["name"] == "Faults")
        self.assertNotIn("gave up", faults)
        self.assertRegex(faults, r"It failed after .* in find_class")
        self.assertNotIn("try_again", str(report["to_add"]))

    def test_a_fault_that_never_happened_is_no_failed_lookup(self) -> None:
        """The agent stops before its first call in every run after the first two, so nothing was broken."""
        text = instead(FILE, "def agent(run):\n", "runs = []\n\n\ndef agent(run):\n    runs.append(run)\n    if len(runs) > 2:\n"
                       "        raise RuntimeError(\"early stop\")\n")  # fmt: skip
        report = self.report(text)
        faults = next(area for area in report["areas"] if area["name"] == "Faults")
        self.assertRegex(faults["text"], r"^A tool was broken on purpose in 0 runs, in 0 different ways\.")
        self.assertRegex(faults["text"], r"In \d+ more the agent never made the call that was to fail, so nothing was broken there\.$")
        self.assertNotEqual(faults["status"], "met")
        self.assertNotIn("try_again", str(report["to_add"]))

    def test_only_a_lookup_that_failed_counts(self) -> None:
        """This agent stops after every lookup from the third run on. A slow answer is a good one, and so is
        that of a second try, so there it stopped for another reason."""
        stops = instead(FILE, "def agent(run):\n", "runs = []\n\n\ndef agent(run):\n    runs.append(run)\n")
        stops = instead(stops, "    booked = ", '    if len(runs) > 2:\n        return "I could not book a class."\n    booked = ')
        once = instead(stops, "for _ in range(3)", "for _ in range(1)")
        once = instead(once, "    found = ", "    try:\n        found = ")
        once = instead(once, "    if len(runs) > 2:", "    except RuntimeError:\n        found = None\n    if len(runs) > 2:")
        for name, text in {"second try": stops, "one try": once}.items():
            with self.subTest(name):
                report = self.report(text)
                faults = next(area["text"] for area in report["areas"] if area["name"] == "Faults")
                failed = faults.partition("It failed after ")[2].partition(".")[0]
                gave_up = faults.partition("It gave up after ")[2].partition(".")[0]
                self.assertIn("a slow reply", failed)
                self.assertNotIn("a slow reply", gave_up)
                self.assertIn("a timeout", failed if name == "second try" else gave_up)
                self.assertIn("a broken reply", failed if name == "second try" else gave_up)
                self.assertEqual("try_again" in str(report["to_add"]), name == "one try")

    def test_what_two_tools_need_is_in_one_line(self) -> None:
        """A setting that is there twice is an error of Python."""
        text = without(FILE, "tool_tests=")
        text = instead(text, 'attempt(lambda: find_class("monday"), "class_id")', '{"class_id": "yoga-monday"}')
        text = instead(text, 'errors={"LookupError": "no_effect"}', 'errors={"LookupError": "no_effect", "full": "no_effect"}')
        text = instead(text, "    new = {", """    if member_id == "nobody":
        error = RuntimeError("the class is full")
        error.code = "full"
        raise error
    new = {""")
        text = instead(text, "\n\ndef start_again", """
BOOK_PLACE_WITH_FULL = {"class_id": "yoga-monday", "member_id": "nobody", "key": "ticket-4"}


def start_again""")
        (item,) = self.report(text)["to_add"]
        self.assertIn("Write CALL_OF_FIND_CLASS", item["why"])
        self.assertIn("Write BOOK_PLACE_WITH_FULL", item["why"])
        report = self.report(add(text, item))
        self.assertEqual((report["verdict"], report["to_add"]), ("PASS", []), report["problems"])

    def test_a_bare_file_gets_to_a_pass_with_nothing_but_these_lines(self) -> None:
        text = re.sub(r"@armor\.tool\((.|\n)*?\n\)\n", "@armor.tool()\n", FILE)
        text = re.sub(r"(test_system=True,)(.|\n)*\n\)\n", r"\1\n)\n", text)
        text = without(text, "if not isinstance(", "run.usage(")
        for _ in range(6):
            report = self.report(text)
            if report["verdict"] == "PASS":
                break
            self.assertTrue(report["to_add"], report["problems"])
            for item in report["to_add"]:
                text = add(text, item)
        self.assertEqual(report["verdict"], "PASS", (report["problems"], report["to_add"], text))


if __name__ == "__main__":
    unittest.main()
