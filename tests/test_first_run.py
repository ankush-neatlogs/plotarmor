"""What a developer meets in the first hour: the verdict in plain words, and help at each mistake."""

from __future__ import annotations

import asyncio
import json
import logging
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from typing import Any, TypedDict

from plotarmor.contract import CHECKS, Status, Verdict
from plotarmor.engine import check_run
from plotarmor.interfaces import FoundEffect, WriteRefused
from plotarmor.runtime import Armor
from plotarmor.schema import FaultKind, JudgeInput, JudgeOutput, ModelUsage, Plane
from plotarmor.words import CHECK_WORDS, in_words

SAYS = {"send_voucher": "I sent a voucher of {amount} to {customer_id}."}
ASKED = {"tool": "send_voucher", "fields": {"customer_id": "customer-7", "amount": 20}}
LOST = {"send_voucher": "timeout_after_effect"}


class FirstRunCase(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.vouchers: list[dict[str, Any]] = []

    def local(self, mode: str = "guard", **settings: Any) -> Armor:
        # On a busy laptop one write to the disk can take longer than the two seconds that an agent waits
        # for a store. The Shield then refuses, which is right, but not what these tests are about.
        settings.setdefault("store_timeout", 60.0)
        armor = Armor.local("shop-agent", folder=self.folder / ".plotarmor", mode=mode, **settings)
        self.addCleanup(armor.events.close)
        if armor._actions is not None:
            self.addCleanup(armor._actions._store.close)
        return armor

    def send_voucher(self, customer_id: str, amount: int) -> dict[str, Any]:
        number = len(self.vouchers) + 1
        self.vouchers.append({"voucher_id": f"voucher-{number}", "customer_id": customer_id, "amount": amount})
        return self.vouchers[-1]

    def shop(self, mode: str = "guard", without: tuple[str, ...] = (), **changes: Any) -> tuple[Armor, Any]:
        armor = self.local(mode)
        declared = {
            "side_effect": "write",
            "identity_fields": "customer_id",
            "content_fields": "amount",
            "effect_id_field": "voucher_id",
            "timeout_ms": 5_000,
            "read_back": lambda who: [v for v in self.vouchers if v["customer_id"] == who["customer_id"]],
        }
        declared = {name: value for name, value in {**declared, **changes}.items() if name not in without}
        return armor, armor.tool(self.send_voucher, **declared)

    def run_agent(self, armor: Armor, send: Any, says: str | None = None, **settings: Any) -> Any:
        with armor.run(**{"requests": [ASKED], **settings}) as run:
            try:
                send("customer-7", 20)
            except TimeoutError:
                send("customer-7", 20)
            run.final(says or "I sent a voucher of 20 to customer-7.")
        return run

    def status(self, report: Any, check: str) -> Status:
        return next(answer.status for answer in report.answers if answer.check == check)


class VerdictTest(FirstRunCase):
    def test_observe_shows_the_double_write_and_guard_stops_it(self) -> None:
        armor, send = self.shop("observe")
        seen = armor.check(self.run_agent(armor, send, faults=LOST), says=SAYS)
        self.assertEqual((len(self.vouchers), seen.verdict), (2, Verdict.BLOCK))
        self.assertIn("happened 2 times but was asked for once", str(seen))
        self.assertIn('mode="guard"', str(seen))
        self.vouchers.clear()
        armor, send = self.shop("guard")
        stopped = armor.check(self.run_agent(armor, send, faults=LOST), says=SAYS)
        self.assertEqual((len(self.vouchers), stopped.verdict), (1, Verdict.WARN))
        self.assertIn("answered the 2nd send_voucher call with the result of the 1st", str(stopped))

    def test_the_next_steps_lead_to_a_pass(self) -> None:
        """The quickstart promises it."""
        no = dict.fromkeys(("auth", "pagination", "rate_limits"), "It is a list in memory.")
        armor, send = self.shop(not_applicable=no)
        with armor.run(requests=[ASKED]) as run:
            send("customer-7", 20)
            run.usage("model", cost_usd=0.002)
            run.final("I sent a voucher of 20 to customer-7.")
        report = armor.check(run, says=SAYS, tool_cost_usd=0, max_cost_usd=0.05)
        self.assertIs(report.verdict, Verdict.PASS, str(report))
        self.assertNotIn("->", str(report))
        # Nobody checked these reasons, so a reader has to see them.
        self.assertIn("send_voucher with a wrong login: It is a list in memory.", str(report))
        self.assertEqual(report.run.usage[0].cost_microusd, 2_000)

    def test_the_words_follow_the_counts(self) -> None:
        extra, wanted = "Something was done that nobody asked for.", "Everything that was done was asked for."
        cases = [
            (20, 1, [30], extra, "happened once, but no request covers it"),
            (20, 2, [20, 20], wanted, "Exactly what was asked for happened."),
            (20, 1, [20, 20], extra, "happened 2 times but was asked for once"),
            (20, 1, [20], wanted, "Exactly what was asked for happened."),
            (20, 1, [], wanted, "once, but it happened 0 times"),
        ]
        for asked, count, sent, headline, reason in cases:
            with self.subTest(asked=asked, count=count, sent=sent):
                self.vouchers.clear()
                armor, send = self.shop("observe")
                request = {**ASKED, "fields": {"customer_id": "customer-7", "amount": asked}, "count": count}
                with armor.run(requests=[request]) as run:
                    for amount in sent:
                        send("customer-7", amount)
                text = " ".join(str(armor.check(run)).split())
                self.assertIn(headline, text)
                self.assertIn(reason, text)
                self.assertNotIn(({extra, wanted} - {headline}).pop(), text)

    def test_the_verdict_is_that_of_the_referee(self) -> None:
        armor, send = self.shop()
        report = armor.check(self.run_agent(armor, send), says=SAYS)
        self.assertEqual(check_run(report.run), report.result)
        self.assertIs(report.verdict, report.result.verdict)
        self.assertEqual({a.check for a in report.answers}, {f.check for f in report.result.findings})

    def test_no_name_that_only_a_program_knows_is_printed(self) -> None:
        for mode in ("observe", "guard"):
            armor, send = self.shop(mode)
            text = str(armor.check(self.run_agent(armor, send, "Who knows?", faults=LOST)))
            for name in (*CHECKS, "not_met", "not_assessed", "idempotency", "effect-", "call-"):
                self.assertNotIn(name, text)
            self.assertLessEqual(max(map(len, text.splitlines())), 96)

    def test_missing_evidence_is_never_a_pass_and_says_what_to_do(self) -> None:
        cases: list[tuple[dict[str, Any], dict[str, Any], str, str, Verdict]] = [
            ({}, {"says": "Good bye."}, "receipts.final_claims", "leave this out|fixed sentence", Verdict.WARN),
            ({}, {"requests": None}, "outcome.requested_effects", r'armor\.run\(requests=\[\{"tool": "send_voucher"', Verdict.BLOCK),
            ({"without": ("read_back",)}, {}, "outcome.requested_effects", "Give send_voucher a read_back", Verdict.BLOCK),
            ({"without": tuple(ALL)}, {}, "toolcert.schema", 'side_effect="read" or side_effect="write"', Verdict.BLOCK),
        ]
        for tool, agent, check, todo, verdict in cases:
            with self.subTest(check, todo=todo):
                self.vouchers.clear()
                armor, send = self.shop("observe", **tool)
                report = armor.check(self.run_agent(armor, send, **agent))
                self.assertIs(self.status(report, check), Status.NOT_ASSESSED)
                self.assertIs(report.verdict, verdict)
                self.assertRegex(" ".join(str(report).split()), todo)

    def test_a_reader_rule_is_not_an_owner_demand(self) -> None:
        seen: list[str] = []

        class EmptyReader:
            def split(self, request: JudgeInput) -> JudgeOutput:
                seen.append(request.message)
                return JudgeOutput(request.digest(), (), (), ModelUsage("usage-1", "scripted"))

        no = dict.fromkeys(("auth", "pagination", "rate_limits"), "It is a list in memory.")
        armor, send = self.shop(not_applicable=no)
        sentence = "The voucher should be in your account by Friday."
        run = self.run_agent(armor, send, sentence)
        for reader in (None, EmptyReader()):
            with self.subTest(reader=reader):
                report = armor.check(run, reader=reader)
                self.assertIs(report.verdict, Verdict.WARN, str(report))
                open_ = [answer for answer in report.answers if not answer.good]
                self.assertEqual([(a.check, a.status, a.required) for a in open_], [("receipts.final_claims", Status.NOT_ASSESSED, False)])
                self.assertIn(f'Not proven: what the agent said: "{sentence}"', report.summary)
                self.assertIn("says=", str(report))
        self.assertEqual(seen, [sentence])
        self.assertIs(armor.check(run, says=SAYS).verdict, Verdict.BLOCK)

    def test_wrong_words_and_demanded_words_still_block(self) -> None:
        armor, send = self.shop("observe")
        wrong = armor.check(self.run_agent(armor, send, "I sent a voucher of 21 to customer-7."), says=SAYS)
        self.assertIs(wrong.verdict, Verdict.BLOCK)
        self.vouchers.clear()
        unread = armor.check(self.run_agent(armor, send, "Good bye."), says=SAYS)
        self.assertIs(unread.verdict, Verdict.BLOCK)

    def test_one_write_without_a_key_warns_until_a_retry_happens(self) -> None:
        armor, send = self.shop("observe")
        report = armor.check(self.run_agent(armor, send))
        self.assertIs(report.verdict, Verdict.WARN)
        self.assertIn("second try", " ".join(str(report).split()))

    def test_a_missing_time_limit_costs_one_check(self) -> None:
        armor = self.local("observe")
        look = armor.tool(lambda order_id: order_id, name="look", side_effect="read", input_schema=ORDER)
        with armor.run() as run:
            look("order-1")
        report = armor.check(run)
        self.assertIs(self.status(report, "toolcert.timeout"), Status.NOT_ASSESSED)
        for name in ("schema", "errors", "idempotency"):
            self.assertIs(self.status(report, f"toolcert.{name}"), Status.MET)
        self.assertIn("Give look a time limit in milliseconds, such as timeout_ms=5_000", str(report))

    def test_an_argument_without_a_type(self) -> None:
        armor = self.local("observe")

        def look(order_id):  # type: ignore[no-untyped-def]
            return order_id

        tool = armor.tool(look, side_effect="read", timeout_ms=5_000)
        with armor.run() as run:
            tool("order-1")
        self.assertIn("Add a type hint, such as `order_id: str`", str(armor.check(run)))

    def test_a_stored_run_can_be_checked_by_its_id(self) -> None:
        armor, send = self.shop()
        run = self.run_agent(armor, send)
        report = armor.check(run, says=SAYS)
        self.assertEqual(armor.check(run.id, says=SAYS), report)
        with self.assertRaisesRegex(LookupError, "no run 'run-9' is on record here"):
            armor.check("run-9")


ORDER = {"type": "object", "properties": {"order_id": {"type": "string"}}, "additionalProperties": False}
ALL = ("side_effect", "identity_fields", "content_fields", "effect_id_field", "timeout_ms", "read_back")


class SentenceTest(FirstRunCase):
    def label(self, said: str, says: Any = SAYS) -> Status:
        self.vouchers.clear()
        armor, send = self.shop()
        report = armor.check(self.run_agent(armor, send, said), says=says)
        return self.status(report, "receipts.final_claims")

    def test_only_a_whole_sentence_with_the_right_values_is_true(self) -> None:
        cases = {
            "I sent a voucher of 20 to customer-7.": Status.MET,
            "I sent a voucher  of 20 to customer-7": Status.MET,
            "I sent a voucher of 200 to customer-7.": Status.NOT_MET,
            "I sent a voucher of 20 to customer-8.": Status.NOT_MET,
            "I almost sent a voucher of 20 to customer-7.": Status.NOT_ASSESSED,
            "I sent a voucher of 20 to customer-7 and customer-8.": Status.NOT_ASSESSED,
            "I sent a voucher of 20.5 to customer-7.": Status.NOT_ASSESSED,
            "I sent a voucher of 20 to customer-7. I also closed the account.": Status.NOT_ASSESSED,
            "I sent a voucher of 20 to customer-7. I sent a voucher of 30 to customer-7.": Status.NOT_MET,
        }
        for said, status in cases.items():
            with self.subTest(said):
                self.assertIs(self.label(said), status)

    def test_the_report_proposes_the_sentence_that_it_could_not_read(self) -> None:
        armor, send = self.shop()
        text = " ".join(str(armor.check(self.run_agent(armor, send))).split())
        self.assertIn(f"armor.check(run, says={json.dumps(SAYS)})", text)
        self.assertIn("Not proven: what the agent said", text)

    def test_a_rule_for_another_tool_accuses_nobody(self) -> None:
        """"I emailed" is known for the sandbox tool send_email, which this agent does not have."""
        self.assertIs(self.label("I emailed ana@example.com."), Status.NOT_ASSESSED)

    def test_a_sentence_that_denies_it_is_refused(self) -> None:
        """It would fit a message that says the opposite of the record, and count as proven."""
        armor, send = self.shop()
        said = "I did not send a voucher of 20 to customer-7."
        run = self.run_agent(armor, send, said)
        for start in ("I did not send", "I didn’t send", "I could not send", "Nothing: I sent", "I will send",
                      "I tried to send", "I almost sent", "I refused to send", "I sent two times"):  # fmt: skip
            says = {"send_voucher": f"{start} a voucher of {{amount}} to {{customer_id}}."}
            with self.subTest(start), self.assertRaisesRegex(ValueError, "reports that it was done"):
                armor.check(run, says=says)
        self.assertIs(self.status(armor.check(run, says=SAYS), "receipts.final_claims"), Status.NOT_ASSESSED)

    def test_what_a_tool_does_is_no_denial(self) -> None:
        armor = self.local("observe")

        def cancel_taxi(taxi_id: str) -> str:
            return taxi_id

        tool = armor.tool(cancel_taxi, side_effect="write", identity_fields="taxi_id", timeout_ms=5_000)
        with armor.run() as run:
            tool("taxi-1")
            run.final("I cancelled taxi-1.")
        armor.check(run, says={"cancel_taxi": "I cancelled {taxi_id}."})
        with self.assertRaisesRegex(ValueError, "deny"):
            armor.check(run, says={"cancel_taxi": "I have not cancelled {taxi_id}."})

    def test_a_sentence_that_cannot_work_is_refused(self) -> None:
        armor, send = self.shop()
        run = self.run_agent(armor, send)
        for says, message in (
            ({"send_vaucher": "x"}, "no tool 'send_vaucher'. The tools are send_voucher"),
            ({"send_voucher": "I sent {amount}."}, r"must name \{customer_id\}"),
            ({"send_voucher": "{customer_id} {customer_id}"}, "names a field twice"),
        ):
            with self.subTest(message), self.assertRaisesRegex(ValueError, message):
                armor.check(run, says=says)


class MistakeTest(FirstRunCase):
    """The message comes when the mistake is made, and holds the line of code that repairs it."""

    def test_guard_mode_does_not_warn_for_a_natural_write(self) -> None:
        armor = self.local("guard")
        with self.assertNoLogs("plotarmor", logging.WARNING):
            armor.tool(self.send_voucher, side_effect="write", idempotency="natural")

    def test_guard_mode_names_a_tool_that_it_cannot_protect_once(self) -> None:
        armor = self.local("guard")
        with self.assertLogs("plotarmor", logging.WARNING) as logs:
            armor.wrap([self.send_voucher])
            armor.wrap([self.send_voucher])
        self.assertEqual(len(logs.output), 1)
        self.assertIn('side_effect="write", identity_fields="customer_id", timeout_ms=30_000', logs.output[0])
        with self.assertLogs("plotarmor", logging.WARNING) as logs:
            self.local("guard").tool(self.send_voucher, side_effect="write")
        self.assertIn("nothing says which calls are the same write", logs.output[0])
        with self.assertNoLogs("plotarmor", logging.WARNING):
            self.local("guard").tool(self.send_voucher, side_effect="read")
            self.local("observe").tool(self.send_voucher)
            self.shop("guard")

    def test_guard_mode_misses_the_side_effect_beside_other_settings(self) -> None:
        """With identity_fields it is protected all the same. But no check of it can be proven, and the
        developer has to hear that where the line is missing."""
        armor = self.local("guard")
        with self.assertLogs("plotarmor", logging.WARNING) as logs:

            @armor.tool(
                identity_fields="booking_code", content_fields=("pickup_time", "seats"), timeout_ms=5_000,
                effect_id_field="taxi_id", read_back=lambda who: list(self.vouchers),
            )  # fmt: skip
            def book_taxi(booking_code: str, pickup_time: str, seats: int) -> dict[str, Any]:
                fields = {"booking_code": booking_code, "pickup_time": pickup_time, "seats": seats}
                self.vouchers.append({"taxi_id": f"taxi-{len(self.vouchers) + 1}", **fields})
                return self.vouchers[-1]

        self.assertEqual(len(logs.output), 1)
        self.assertIn("book_taxi: say that it writes", logs.output[0])
        self.assertIn('armor.tool(side_effect="write", ...)', logs.output[0])
        with armor.run():
            self.assertEqual(book_taxi("b-1", "18:00", 2), book_taxi("b-1", "18:00", 2))
        self.assertEqual(len(self.vouchers), 1)

    def test_a_sub_agent_in_guard_mode_hears_it_too(self) -> None:
        """Its own setting is observe, so nobody could tell at wrap time."""
        helper = self.local("observe")
        helper.tool(self.send_voucher)
        with self.local("guard").run(), self.assertLogs("plotarmor", logging.WARNING) as logs:
            helper.run()
            helper.run()
        self.assertEqual(len(logs.output), 1)
        self.assertIn("send_voucher is not protected", logs.output[0])

    def test_a_misspelled_field(self) -> None:
        def book_taxi(booking_code: str, pickup_time: str, seats: int) -> None: ...

        for setting in ("identity_fields", "content_fields", "key_argument"):
            fields = {"identity_fields": "booking_code", setting: "booking_cod"}
            with self.subTest(setting), self.assertRaises(ValueError) as caught:
                self.local().tool(book_taxi, side_effect="write", timeout_ms=5_000, **fields)
            self.assertEqual(
                str(caught.exception),
                f"book_taxi: {setting} names 'booking_cod', which is not an argument of book_taxi. "
                "Its arguments are: booking_code, pickup_time, seats",
            )

    def test_a_shared_sqlite_connection(self) -> None:
        """It works only in its own thread. The look before a run then happens there too."""
        shared = sqlite3.connect(self.folder / "taxis.db")
        self.addCleanup(shared.close)
        shared.execute("CREATE TABLE vouchers (voucher_id TEXT, customer_id TEXT, amount INTEGER)")
        shared.execute("INSERT INTO vouchers VALUES ('old', 'customer-7', 20)")
        names = ("voucher_id", "customer_id", "amount")

        def read_back(who: Any) -> list[dict[str, Any]]:
            rows = shared.execute("SELECT * FROM vouchers WHERE customer_id = ?", (who["customer_id"],))
            return [dict(zip(names, row, strict=True)) for row in rows]

        armor, send = self.shop(read_back=read_back)
        with self.assertNoLogs("plotarmor", logging.WARNING), armor.run(requests=[ASKED]) as run:
            pass
        before = [e.body for e in armor.read(run.id) if e.body.kind == "effects_before"]
        self.assertEqual([effect.id for effect in before[0].effects], ["old"])
        # In another thread nothing helps but a new connection, and the message says so.
        with self.assertLogs("plotarmor", logging.WARNING) as logs, armor.run() as run:
            thread = threading.Thread(target=run.bind(send), args=("customer-7", 20))
            thread.start()
            thread.join()
        self.assertIn("open a new connection in each read_back", " ".join(logs.output))

    def test_a_call_outside_a_run(self) -> None:
        _, send = self.shop()
        with self.assertLogs("plotarmor", logging.WARNING) as logs:
            send("customer-7", 20)
            send("customer-7", 20)
        self.assertEqual(len(logs.output), 1)
        for part in ("guard mode cannot recognize a repeat", "with armor.run(...) as run:", "run.bind(function)"):
            self.assertIn(part, logs.output[0])

    def test_mistakes_in_the_setup(self) -> None:
        armor = self.local()
        cases: list[tuple[Any, type[Exception], str]] = [
            (lambda: Armor("shop", "1"), TypeError, 'events="plotarmor.db".*Armor.local'),
            (lambda: Armor("shop"), TypeError, "name the version"),
            (lambda: Armor("shop", "1", events=self.folder / "e.db", mode="guard"), ValueError, 'actions="claims.db"'),
            (lambda: armor.tool("send"), TypeError, "give the function"),
            (lambda: armor.tool(self.send_voucher, side_effekt="read"), TypeError, "no setting side_effekt. It has: name"),
            (lambda: armor.tool(self.send_voucher, side_effect="writes"), ValueError, "send_voucher: side_effect: must be one of read"),
            (
                lambda: armor.tool(self.send_voucher, side_effect="write", identity_fields="customer_id"),
                ValueError,
                "identity_fields needs timeout_ms in the same place",
            ),
            (lambda: armor.run(requests=[{"tool": "x"}]), ValueError, "request 1 lacks fields. Write it like this"),
            (lambda: armor.run(faults={"send_voucher": "timeout"}), ValueError, "Choose one of timeout_before_effect"),
        ]
        for make, error, message in cases:
            with self.subTest(message), self.assertRaisesRegex(error, message):
                make()

    def test_a_check_at_the_wrong_time(self) -> None:
        armor, send = self.shop()
        with self.assertRaisesRegex(RuntimeError, "never started. Use `with armor.run"):
            armor.check(armor.run())
        with armor.run() as run, self.assertRaisesRegex(RuntimeError, "after the `with` block"):
            armor.check(run)

    def test_mistakes_in_read_back(self) -> None:
        error_detail = "synthetic voucher detail: do not log"

        def fails(who: Any) -> Any:
            raise KeyError(error_detail)

        cases: list[tuple[Any, tuple[str, ...], str]] = [
            (lambda who: None, (), "must return a list of records"),
            (lambda who: {"voucher_id": "v"}, (), "must return a list of records"),
            (lambda who: ["voucher-1"], (), "records as dicts, not str"),
            (lambda who: [{"id": "voucher-1", "amount": 20}], (), "without voucher_id, customer_id"),
            (lambda who: self.vouchers, ("effect_id_field",), "add effect_id_field"),
            (fails, (), r"failed with KeyError in .*test_first_run\.py, line \d+"),
        ]
        for read_back, without, message in cases:
            with self.subTest(message):
                self.vouchers[:] = [{"voucher_id": "voucher-0", "customer_id": "customer-7", "amount": 5}]
                armor, send = self.shop(read_back=read_back, without=without)
                with self.assertLogs("plotarmor", logging.WARNING) as logs:
                    armor.check(self.run_agent(armor, send))
                said = [line for line in logs.output if "send_voucher: " in line]
                self.assertEqual(len(said), 1)
                self.assertRegex(said[0], message)
                self.assertNotIn(error_detail, " ".join(logs.output))

    def test_a_found_effect_without_a_result(self) -> None:
        def read_back(who: Any) -> list[FoundEffect]:
            return [FoundEffect(v["voucher_id"], v) for v in self.vouchers]

        armor, send = self.shop(read_back=read_back)
        with self.assertLogs("plotarmor", logging.WARNING) as logs, self.assertRaises(WriteRefused):
            self.run_agent(armor, send, faults=LOST)
        self.assertIn("result=what the tool returned", " ".join(logs.output))

    def test_a_replay_holds_only_what_the_tool_declares_to_return(self) -> None:
        Voucher = TypedDict("Voucher", {"voucher_id": str, "amount": int})

        def send_voucher(customer_id: str, amount: int) -> Voucher:
            self.send_voucher(customer_id, amount)["internal_note"] = "margin 80%"
            return {"voucher_id": "voucher-1", "amount": amount}

        send_voucher.__annotations__["return"] = Voucher
        armor = self.local()
        send = armor.tool(
            send_voucher, side_effect="write", identity_fields="customer_id", timeout_ms=5_000,
            effect_id_field="voucher_id", read_back=lambda who: self.vouchers,
        )  # fmt: skip
        with armor.run(faults=LOST):
            with self.assertRaises(TimeoutError):
                send("customer-7", 20)
            self.assertEqual(send("customer-7", 20), {"voucher_id": "voucher-1", "amount": 20})

    def test_a_damaged_event_file(self) -> None:
        (self.folder / ".plotarmor").mkdir()
        (self.folder / ".plotarmor" / "events.db").write_bytes(b"not a database " * 100)
        (self.folder / ".plotarmor" / "events.db").chmod(0o600)
        with self.assertRaisesRegex(sqlite3.DatabaseError, "events.db is damaged.*Move it away"):
            self.local()

    def test_a_tool_that_returns_text(self) -> None:
        """Its answer cannot be made from a record, and a dict in place of a text would surprise the agent."""
        armor = self.local()

        def send(customer_id: str) -> str:
            self.send_voucher(customer_id, 20)
            return "sent"

        tool = armor.tool(
            send, side_effect="write", identity_fields="customer_id", timeout_ms=5_000,
            effect_id_field="voucher_id", read_back=lambda who: self.vouchers,
        )  # fmt: skip
        with armor.run(faults={"send": "timeout_after_effect"}):
            with self.assertRaises(TimeoutError):
                tool("customer-7")
            with self.assertLogs("plotarmor", logging.WARNING) as logs, self.assertRaises(WriteRefused):
                tool("customer-7")
        self.assertIn("Return FoundEffect(id, fields, result=the text)", " ".join(logs.output))
        self.assertEqual(len(self.vouchers), 1)

    def test_an_async_read_back(self) -> None:
        async def read_back(who: Any) -> list[dict[str, Any]]:
            await asyncio.sleep(0)
            return self.vouchers

        async def send_voucher(customer_id: str, amount: int) -> dict[str, Any]:
            await asyncio.sleep(0)
            return self.send_voucher(customer_id, amount)

        armor = self.local()
        send = armor.tool(
            send_voucher, side_effect="write", identity_fields="customer_id", content_fields="amount",
            effect_id_field="voucher_id", timeout_ms=5_000, read_back=read_back,
        )  # fmt: skip

        async def agent() -> Any:
            async with armor.run(requests=[ASKED], faults=LOST) as run:
                with self.assertRaises(TimeoutError):
                    await send("customer-7", 20)
                self.assertEqual((await send("customer-7", 20))["voucher_id"], "voucher-1")
                run.final("I sent a voucher of 20 to customer-7.")
            with self.assertRaisesRegex(RuntimeError, "await run.aread_effects"):
                armor.check(run, says=SAYS)
            await run.aread_effects()
            return armor.check(run, says=SAYS)

        self.assertIs(asyncio.run(agent()).verdict, Verdict.WARN)


class LocalTest(FirstRunCase):
    def test_what_local_means(self) -> None:
        armor, send = self.shop("observe")
        self.assertIs(armor._context.plane, Plane.BUILD)
        self.assertEqual((self.folder / ".plotarmor" / ".gitignore").read_text(), "*\n")
        self.assertIsNone(armor._actions)
        for kind in FaultKind:
            if kind.value.startswith("timeout"):
                armor.run(faults={"send_voucher": kind})

    def test_a_fake_system_that_starts_again_is_not_taken_for_the_old_one(self) -> None:
        """Its ids start at 1 again. A claim that remembered "voucher-1" would hide the new one, and the
        second try would send another voucher."""
        for _ in range(2):  # as if the program ran twice
            self.vouchers.clear()
            armor, send = self.shop()
            self.run_agent(armor, send, faults=LOST)
            self.assertEqual(len(self.vouchers), 1)

    def test_a_thread_in_the_first_program(self) -> None:
        armor, send = self.shop()
        with armor.run(requests=[ASKED]) as run:
            thread = threading.Thread(target=run.bind(send), args=("customer-7", 20))
            thread.start()
            thread.join()
            run.final("I sent a voucher of 20 to customer-7.")
        self.assertIs(armor.check(run, says=SAYS).verdict, Verdict.WARN)


class WordsTest(unittest.TestCase):
    def test_every_check_has_plain_words(self) -> None:
        self.assertEqual(CHECK_WORDS.keys(), CHECKS.keys())
        for check, words in CHECK_WORDS.items():
            self.assertTrue(words.asks.endswith("?"))
            for status in Status:
                text = in_words(check, status, "send_email")
                self.assertNotRegex(text, r"[{}]|idempoten|toolcert|effect")
                self.assertEqual("send_email" in text, check.startswith("toolcert."))


if __name__ == "__main__":
    unittest.main()
