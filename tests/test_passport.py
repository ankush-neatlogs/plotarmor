"""Passports of complete, partial, crashed and delegated runs."""

from __future__ import annotations

import unittest
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from plotarmor import passport as p
from plotarmor import schema as s
from plotarmor.contract import Effect, Label, Status, Verdict
from plotarmor.engine import check_run
from plotarmor.runtime import to_run
from plotarmor.schema import SectionName as N
from plotarmor.schema import SectionState as S
from tests.certificate_support import (
    LOOKUP,
    ORG,
    PROJECT,
    READ,
    REFUND,
    START,
    USAGE,
    MemoryEvents,
    MemoryRecords,
    answer,
    call,
    context,
    ended,
    events,
    final,
    good_run,
    referee,
)

DAY = 24 * 60 * 60 * 1000


def receipt(text: str = "Your refund of $50.00", start: int = 0, **changes: Any) -> s.ClaimReceipt:
    from plotarmor.contract import Claim

    claim = Claim("claim-1", "refund_completed", text, "create_refund", {"order_id": "order-1"}, {"amount": 1})
    ref = s.EvidenceRef.to("run-1", s.RecordType.EVENT, "6", good_run()[5].to_dict(), "body.effects")
    base = s.ClaimReceipt(
        "claim-receipt-1", ORG, PROJECT, "run-1", "message-1", s.Quote(start, start + len(text), text), claim,
        Label.PROVEN, True, "It is there.", "rules/1", "referee/1", (ref,),
    )  # fmt: skip
    return replace(base, **changes)


CLAIMS = p.Receipts(claims=(receipt(),))


def section(passport: s.Passport, name: N) -> s.PassportSection:
    return next(item for item in passport.sections if item.name is name)


def missing(passport: s.Passport, name: N) -> str:
    found = section(passport, name)
    assert found.state is S.MISSING, f"{name} is {found.state}"
    return "; ".join(found.missing)


def make(run: Sequence[s.Event], run_id: str = "run-1", **given: Any) -> s.Passport:
    return p.finalize(run, run_id, **{"result": referee(), "receipts": CLAIMS, **given})


class FinalizeTest(unittest.TestCase):
    def test_a_complete_run_has_every_section(self) -> None:
        passport = make(good_run())
        self.assertEqual({item.name: item.state for item in passport.sections}, dict.fromkeys(N, S.RECORDED))
        self.assertEqual((passport.last_seq, passport.lost_events, passport.verdict), (7, 0, Verdict.PASS))
        self.assertEqual(passport.ended_at_ms, START + 700)

    def test_the_same_events_give_the_same_passport_in_any_order(self) -> None:
        run = good_run()
        passport = make(run)
        self.assertEqual(make(list(reversed(run))).digest(), passport.digest())
        self.assertEqual(p.differences(passport, run, result=referee(), receipts=CLAIMS), ())
        changed = [*run[:3], replace(run[3], body=answer(effect_id="refund-2")), *run[4:]]
        self.assertIn("events_sha256", p.differences(passport, changed, result=referee(), receipts=CLAIMS))

    def test_every_reference_leads_to_its_event(self) -> None:
        run = good_run()
        for item in make(run).sections:
            for ref in item.evidence:
                if ref.record_type is s.RecordType.EVENT:
                    ref.verify(run[int(ref.record_id) - 1].to_dict())

    def test_events_after_the_end_of_the_passport_do_not_change_it(self) -> None:
        run = good_run()
        passport = make(run)
        late = [*run, s.Event(ORG, PROJECT, "run-1", 8, START + DAY, USAGE)]
        self.assertEqual(p.differences(passport, late, result=referee(), receipts=CLAIMS), ("late_events",))

    def test_a_crashed_run_names_its_end(self) -> None:
        run = good_run()[:3]  # it stopped during the write
        passport = p.finalize(run, "run-1")
        self.assertIsNone(passport.ended_at_ms)
        self.assertIn("the end of the run", missing(passport, N.OUTCOME))
        self.assertIn("the end of call-1", missing(passport, N.TOOLS))
        self.assertIn("the effects of create_refund", missing(passport, N.ACTIONS))
        self.assertIn("the final message", missing(passport, N.CLAIMS))
        self.assertIn("the end of the run", missing(passport, N.STABILITY))
        self.assertIn("the end of the run", missing(passport, N.COST))

    def test_lost_events_leave_no_section_that_counts_as_whole(self) -> None:
        counted = events(context(), USAGE, call(), answer(), final(), READ, ended(lost=2))
        gap = [event for event in good_run() if event.seq != 3]
        for run, lost in ((counted, 2), (gap, 1)):
            with self.subTest(lost=lost):
                passport = make(run)
                self.assertEqual(passport.lost_events, lost)
                for name in (N.TOOLS, N.ACTIONS, N.COST, N.STABILITY):
                    self.assertIn(f"{lost} lost events", missing(passport, name))
        self.assertIn("the start of call-1", missing(make(gap), N.TOOLS), "a result without its call")

    def test_the_effects_must_be_read_after_the_last_write(self) -> None:
        early = events(context(), USAGE, READ, call(), answer(), final(), ended())
        self.assertIn("the effects of create_refund", missing(make(early), N.ACTIONS))
        late = events(context(), USAGE, call(), answer(), final(), ended(), READ)
        self.assertIs(section(make(late), N.ACTIONS).state, S.RECORDED, "reading after the end is fine")

    def test_a_run_without_writes_calls_or_requests_says_none(self) -> None:
        quiet = events(context(requests=()), USAGE, final(), ended(), tools=(LOOKUP,))
        passport = make(quiet, receipts=p.Receipts(claims=()))
        for name in (N.ACCEPTED, N.TOOLS, N.ACTIONS, N.CLAIMS):
            self.assertIs(section(passport, name).state, S.NONE, name)
            self.assertTrue(section(passport, name).evidence, name)

    def test_unknown_is_not_none(self) -> None:
        run = events(context(requests=None), s.ModelUsage("usage-1", "m"), call(tool="other"), answer(), ended())
        passport = p.finalize(run, "run-1")
        self.assertIn("what was asked for", missing(passport, N.ACCEPTED))
        self.assertIn("the definition of other", missing(passport, N.TOOLS))
        self.assertIn("the effects of other", missing(passport, N.ACTIONS), "nobody said that it only reads")
        self.assertIn("the tokens of model turn usage-1", missing(passport, N.COST))
        self.assertIn("the referee's result", missing(passport, N.OUTCOME))

    def test_a_tool_that_was_added_later(self) -> None:
        def run(*tools: s.ToolDef) -> list[s.Event]:
            added = [s.ToolAdded(tool) for tool in tools]
            return events(context(), *added, USAGE, call(), answer(), final(), READ, ended(), tools=())

        self.assertIs(section(make(run(REFUND)), N.TOOLS).state, S.RECORDED)
        twice = make(run(REFUND, replace(REFUND, timeout_ms=5)))
        self.assertIn("which of two definitions of create_refund was used", missing(twice, N.TOOLS))

    def test_values_that_were_cut_are_named(self) -> None:
        cut = s.Payload.clipped({"text": "abc"}, ("text",))
        run = events(context(), USAGE, s.ToolCall("call-1", "create_refund", "1", cut), answer(), READ, ended())
        self.assertIn("parts of the arguments of call-1: text", missing(make(run), N.TOOLS))

    def test_an_imported_run_without_times(self) -> None:
        source = s.SourceRef("traces.json", "1", "e" * 64)
        run = [replace(event, at_ms=None, source_ref=source) for event in good_run()]
        passport = make(run)
        self.assertEqual((passport.started_at_ms, passport.ended_at_ms), (None, None))
        self.assertIs(section(passport, N.OUTCOME).state, S.RECORDED)
        self.assertTrue(p.is_due(run, START))

    def test_conflicts(self) -> None:
        nothing = s.EffectsRead(("create_refund",), ())
        cases: list[tuple[N, list[s.Event]]] = [
            (N.ACTIONS, events(context(), USAGE, call(), answer(), final(), nothing, ended())),
            (N.ACTIONS, events(context(), USAGE, call(tool="get_order"), answer(effect_id=None), final(),
                               s.EffectsRead(("get_order",), (Effect("e-1", "get_order", "call-1", None, {}),)),
                               ended(), tools=(LOOKUP,))),
            (N.OUTCOME, events(context(), USAGE, call(), answer(), final(), ended(), call("call-2"))),
            (N.OUTCOME, events(context(), USAGE, final(), ended(), ended("failed"))),
            (N.TOOLS, events(context(), USAGE, call(), call(), answer(), final(), ended())),
        ]  # fmt: skip
        for name, run in cases:
            with self.subTest(name, last=run[-1].body):
                self.assertIs(section(make(run), name).state, S.CONFLICTING)

    def test_an_inconclusive_result_makes_the_outcome_conflicting(self) -> None:
        def lie(data: Any) -> None:
            data["effects"][0]["fields"]["amount_minor"] = 1

        def forget(data: Any) -> None:
            data["requests"] = None

        for change in (lie, forget):
            result = referee(change=change)
            status = next(f.status for f in result.findings if f.check == "outcome.requested_effects")
            state = section(make(good_run(), result=result), N.OUTCOME).state
            wanted = {Status.INCONCLUSIVE: S.CONFLICTING, Status.NOT_ASSESSED: S.MISSING}.get(status, S.RECORDED)
            with self.subTest(status):
                self.assertIs(state, wanted)

    def test_claims(self) -> None:
        run = good_run()
        self.assertIn("the receipts of the claims", missing(make(run, receipts=None), N.CLAIMS))
        unsampled = section(make(run, receipts=p.Receipts(sampled=False)), N.CLAIMS)
        self.assertEqual((unsampled.state, unsampled.count), (S.NOT_SAMPLED, 0))
        other = p.Receipts(claims=(receipt("Your refund of $90.00"),))
        self.assertIs(section(make(run, receipts=other), N.CLAIMS).state, S.CONFLICTING)
        cut = s.Message("message-1", s.Role.AGENT, s.Payload(s.PayloadState.TOO_LARGE, None, sha256="0" * 64), True)
        hidden = events(context(), USAGE, call(), answer(), cut, READ, ended())
        self.assertIn("too_large", missing(make(hidden), N.CLAIMS))

    def test_things_about_another_run_are_refused(self) -> None:
        run = good_run()
        for given in (
            {"result": referee("run-2")}, {"result": referee(version="9")},
            {"receipts": p.Receipts(claims=(receipt(run_id="run-2"),))},
            {"receipts": p.Receipts(claims=(receipt(org_id="org-other"),))},
            {"receipts": p.Receipts(claims=(receipt(), receipt()))},
        ):  # fmt: skip
            with self.subTest(str(given)[:60]), self.assertRaises(s.ContractError):
                make(run, **given)
        with self.assertRaises(s.ContractError):
            make([*run, *events(context("run-2", org_id="org-other"), ended())])
        with self.assertRaises(s.ContractError):
            make(run[1:])

    def test_action_receipts(self) -> None:
        action = s.ExternalAction.of(context(), REFUND, {"order_id": "order-1", "amount_minor": 5000})
        run_it = s.ShieldDecision("call-1", s.Decision.RUN, True, "New.", action.key, 1, 1, "call-1", ())
        run = events(context(), USAGE, call(), run_it, answer(), final(), READ, ended())
        ref = section(make(run), N.ACTIONS).evidence[0]
        done = s.ActionReceipt("action-receipt-1", "run-1", action, 1, s.ActionState.DONE, ("call-1",), (), START,
                               "refund-1", s.ConfirmedBy.RESPONSE, evidence=(ref,))  # fmt: skip
        self.assertIn("the receipt of the write that call-1 made", missing(make(run), N.ACTIONS))

        def with_receipt(item: s.ActionReceipt) -> s.Passport:
            return make(run, receipts=replace(CLAIMS, actions=(item,)))

        good = section(with_receipt(done), N.ACTIONS)
        self.assertEqual((good.state, good.count, good.receipt_ids), (S.RECORDED, 1, ("action-receipt-1",)))
        self.assertIs(section(with_receipt(replace(done, effect_id="refund-9")), N.ACTIONS).state, S.CONFLICTING)
        open_one = replace(done, state=s.ActionState.UNCERTAIN, confirmed_by=None, effect_id=None)
        self.assertIn("whether the write of action-receipt-1 happened", missing(with_receipt(open_one), N.ACTIONS))

    def test_an_accepted_job_is_no_receipt_of_a_write(self) -> None:
        action = s.ExternalAction.of(context(), REFUND, {"order_id": "order-1", "amount_minor": 5000})
        run_it = s.ShieldDecision("call-1", s.Decision.RUN, True, "New.", action.key, 1, 1, "call-1", ())
        job = s.ToolAdded(replace(REFUND, job=s.Job("refund_id", 60_000)))
        for read, state in (((), s.ActionState.UNCERTAIN), ((READ,), s.ActionState.DONE)):
            run = events(context(), job, USAGE, call(), run_it, answer(), final(), *read, ended())
            [receipt] = p.action_receipts(run)
            self.assertIs(receipt.state, state)

    def test_declared_record_status_controls_action_receipts(self) -> None:
        declared = replace(REFUND, status=s.RecordStatus("status", done=("draft",), failed=("failed",)))
        action = s.ExternalAction.of(context(), declared, {"order_id": "order-1", "amount_minor": 5000})
        run_it = s.ShieldDecision("call-1", s.Decision.RUN, True, "New.", action.key, 1, 1, "call-1", ())
        failed_read = replace(READ, effects=(replace(READ.effects[0], fields=READ.effects[0].fields | {"status": "failed"}),))
        [receipt] = p.action_receipts(events(context(), USAGE, call(), run_it, answer(), final(), failed_read, ended(), tools=(declared,)))
        self.assertEqual((receipt.state, receipt.effect_id, receipt.confirmed_by), (s.ActionState.FAILED, None, None))

    def test_an_answer_without_the_id_that_the_tool_promises_is_no_receipt_of_a_write(self) -> None:
        action = s.ExternalAction.of(context(), REFUND, {"order_id": "order-1", "amount_minor": 5000})
        run_it = s.ShieldDecision("call-1", s.Decision.RUN, True, "New.", action.key, 1, 1, "call-1", ())
        names = s.ToolAdded(replace(REFUND, effect_id_field="refund_id"))
        hidden = s.Payload.of({"refund_id": "refund-1"}, ("refund_id",))
        for said, state in (
            (answer(), s.ActionState.DONE),
            (replace(answer(), effect_id=None), s.ActionState.UNCERTAIN),
            (replace(answer(), effect_id=None, result=hidden), s.ActionState.UNCERTAIN),
            (replace(answer(), effect_id=None, result=hidden, effect_hidden=True), s.ActionState.DONE),
        ):
            [receipt] = p.action_receipts(events(context(), names, USAGE, call(), run_it, said, final(), ended()))
            self.assertIs(receipt.state, state)


class DelegationTest(unittest.TestCase):
    def setUp(self) -> None:
        both = s.EffectsRead(
            ("create_refund",),
            (
                Effect("refund-1", "create_refund", "call-1", None, {}),
                Effect("refund-2", "create_refund", "call-c", None, {}),
            ),
        )
        start = s.Delegation("run-c", "helper", "call-1")
        self.parent = events(context(), USAGE, call(), start, answer(), final(), ended(), both)
        about = context("run-c", agent=s.AgentVersion("helper", "1"), parent_run_id="run-1", root_run_id="run-1")
        reply = answer("call-c", "refund-2")
        self.child = events(about, USAGE, call("call-c"), reply, ended(), at=START + 50)

    def test_each_run_has_its_own_passport_and_its_own_writes(self) -> None:
        work = [*self.parent, *self.child]
        parent, child = make(work), p.finalize(work, "run-c")
        self.assertEqual((parent.child_run_ids, child.parent_run_id), (("run-c",), "run-1"))
        for passport in (parent, child):
            actions = section(passport, N.ACTIONS)
            self.assertEqual((actions.state, actions.count), (S.RECORDED, 1))
        self.assertIs(section(child, N.CLAIMS).state, S.NONE, "its answer goes to the parent")
        self.assertIs(section(child, N.OUTCOME).state, S.RECORDED)

    def test_a_sub_agent_without_a_record_is_named(self) -> None:
        cases = {
            "the record of sub-agent run run-c": self.parent,
            "the full record of sub-agent run run-c": [*self.parent, *self.child[:-1]],
        }
        for text, work in cases.items():
            with self.subTest(text):
                for name in (N.TOOLS, N.ACTIONS, N.COST, N.STABILITY):
                    self.assertIn(text, missing(make(work), name))
        silent = events(context(), USAGE, call(), answer(), final(), READ, ended())
        text = missing(make([*silent, *self.child]), N.TOOLS)
        self.assertIn("the event that started sub-agent run run-c", text)

    def test_the_child_needs_the_parent_for_its_effects(self) -> None:
        self.assertIn("the effects of create_refund", missing(p.finalize(self.child, "run-c"), N.ACTIONS))


class SettleTest(unittest.TestCase):
    def setUp(self) -> None:
        self.records = MemoryRecords()
        self.asked = 0

    def settle(self, store: MemoryEvents, now: int, run_id: str = "run-1") -> s.Passport | None:
        def conclude(_: Sequence[s.Event]) -> Any:
            self.asked += 1
            return referee(), CLAIMS

        return p.settle(store, self.records, ORG, PROJECT, run_id, now, conclude)

    def test_open_then_final_then_unchanged(self) -> None:
        store = MemoryEvents(good_run()[:4])
        opened = self.settle(store, START + 1000)
        assert opened is not None
        self.assertFalse(opened.final)
        for event in good_run()[4:]:
            store.append(event)
        self.assertEqual(self.settle(store, START + 1000), opened, "effects may still come")
        self.assertEqual(self.asked, 0)
        done = self.settle(store, START + 700 + p.store.QUIET_MS)
        assert done is not None
        self.assertTrue(done.final)
        store.append(s.Event(ORG, PROJECT, "run-1", 8, START + 800, USAGE))
        self.assertEqual(self.settle(store, START + DAY), done)
        self.assertEqual(self.asked, 1)

    def test_a_run_without_an_end_is_closed_after_a_day(self) -> None:
        store = MemoryEvents(good_run()[:4])
        last = good_run()[3].at_ms
        early = self.settle(store, last + p.CLOSE_AFTER_MS - 1)
        self.assertFalse(early and early.final)
        closed = self.settle(store, last + p.CLOSE_AFTER_MS)
        assert closed is not None
        self.assertTrue(closed.final)
        self.assertIn("the end of the run", missing(closed, N.OUTCOME))

    def test_the_parent_waits_for_its_sub_agents(self) -> None:
        case = DelegationTest()
        case.setUp()
        store = MemoryEvents(case.parent, case.child[:-1])
        now = START + 10 * p.store.QUIET_MS
        waiting = self.settle(store, now)
        self.assertFalse(waiting and waiting.final)
        store.append(case.child[-1])
        done = self.settle(store, now)
        self.assertTrue(done and done.final)
        work = p.read_work(store, ORG, PROJECT, "run-c")
        self.assertEqual({event.run_id for event in work}, {"run-1", "run-c"})
        self.assertEqual(len(work), len(case.parent) + len(case.child))

    def test_nothing_is_there_for_another_tenant(self) -> None:
        store = MemoryEvents(good_run())
        found = p.settle(store, self.records, "org-other", PROJECT, "run-1", START + DAY, _never)
        self.assertIsNone(found)


def _never(_: Any) -> Any:
    raise AssertionError("must not be asked")


class ActionReceiptTest(unittest.TestCase):
    def test_non_object_arguments_leave_receipts_and_results_safe(self) -> None:
        ctx = context()
        action = s.ExternalAction.of(ctx, REFUND, {"order_id": "order-1", "amount_minor": 5000})
        run = events(
            ctx,
            s.ToolCall("call-1", "create_refund", "1", s.Payload.of(["not", "an", "object"])),
            s.ShieldDecision("call-1", s.Decision.RUN, True, "run", action.key, 1, 1),
            s.ToolResult("call-1", s.ResultStatus.OK, 10, s.Payload.of({"refund_id": "refund-1"})),
            final("done"),
            ended(),
        )
        self.assertEqual(p.action_receipts(run), ())
        result = check_run(to_run(run))
        self.assertNotEqual(result.verdict, Verdict.PASS)
        findings = {finding.check: finding.status for finding in result.findings}
        self.assertIn(findings["toolcert.schema"], (Status.NOT_ASSESSED, Status.INCONCLUSIVE))


class ReportTest(unittest.TestCase):
    def report(self, *passports: s.Passport, run_ids: Sequence[str] = ("run-1",)) -> dict[str, s.Check]:
        made = p.passport_report(ORG, PROJECT, passports, run_ids, START + DAY)
        return {check.check: check for check in made.checks}

    def test_whole_missing_and_conflicting(self) -> None:
        good = self.report(make(good_run()))
        self.assertEqual({check.status for check in good.values()}, {Status.MET})
        self.assertEqual(len(good), 8)
        crashed = self.report(p.finalize(good_run()[:3], "run-1"))
        self.assertIs(crashed["passport.outcome"].status, Status.NOT_ASSESSED)
        self.assertIn("the end of the run (run-1)", crashed["passport.outcome"].missing)
        twice = events(context(), USAGE, final(), ended(), ended())
        self.assertIs(self.report(make(twice))["passport.outcome"].status, Status.INCONCLUSIVE)

    def test_a_run_without_a_final_passport_is_named(self) -> None:
        self.assertEqual(self.report()["passport.final"].missing, ("the final passport of run-1",))
        opened = p.open_passport(good_run()[0])
        self.assertIs(self.report(opened)["passport.final"].status, Status.NOT_ASSESSED)
        case = DelegationTest()
        case.setUp()
        parent = make([*case.parent, *case.child])
        self.assertEqual(self.report(parent)["passport.final"].missing, ("the final passport of run-c",))
        with self.assertRaises(s.ContractError):
            self.report(make(good_run()), run_ids=("run-2",))


if __name__ == "__main__":
    unittest.main()
