"""Production against its certificate: drift, and the result of a window (DRIFT-012)."""

from __future__ import annotations

import base64
import unittest
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from plotarmor import certificate as c
from plotarmor import drift as d
from plotarmor import passport as p
from plotarmor import schema as s
from plotarmor.certificate.report import report
from plotarmor.contract import Effect, RunResult, Status, Verdict, canonical_json
from plotarmor.schema import ClaimName as N
from tests.certificate_support import (
    AGENT,
    DAY,
    LOOKUP,
    ORG,
    POLICY,
    PROJECT,
    READ,
    REFUND,
    START,
    USAGE,
    Project,
    answer,
    call,
    context,
    cost,
    ended,
    events,
    final,
    good_run,
    key,
    met,
    receipt_report,
    referee,
)
from tests.test_passport import CLAIMS, receipt

OPEN = START + 10 * DAY
WINDOW = s.Window(OPEN, OPEN + DAY)
NOW = WINDOW.to_ms + 1000
KEYS = c.KeyList((key().public,))


def live(run_id: str = "live-1", at: int = OPEN + 5, **changes: Any) -> list[s.Event]:
    return good_run(run_id, at, **{"plane": s.Plane.PRODUCTION, **changes})


def observed(run: Sequence[s.Event], result: RunResult | None = None) -> d.ObservedRun:
    return d.ObservedRun(tuple(run), result)


class CompareTest(unittest.TestCase):
    def setUp(self) -> None:
        self.certificate = Project().certificate()

    def checks(self, *runs: d.ObservedRun, running: s.AgentVersion = AGENT, **more: Any) -> dict[str, s.Check]:
        report = d.compare(more.pop("certificate", self.certificate), running, runs, WINDOW)
        self.assertEqual(report.run_ids, tuple(run.run_id for run in runs))
        self.assertEqual(report.drifted, any(check.status is Status.NOT_MET for check in report.checks))
        return {f"{check.check}:{check.subject}" if check.subject else check.check: check for check in report.checks}

    def test_the_same_agent_has_no_drift(self) -> None:
        found = self.checks(observed(live("live-1")), observed(live("live-2")))
        self.assertEqual({name: check.status for name, check in found.items()}, dict.fromkeys(found, Status.MET))
        self.assertEqual(len(found), 8)

    def test_each_part_of_the_identity(self) -> None:
        other = {"version": "1.5.0", "model": "scripted-2", "provider": "x", "prompt_sha256": "c" * 64,
                 "config_sha256": "d" * 64}  # fmt: skip
        names = {"version": "drift.version", "model": "drift.model", "provider": "drift.model:provider",
                 "prompt_sha256": "drift.prompt", "config_sha256": "drift.config"}  # fmt: skip
        for field, value in other.items():
            changed = replace(AGENT, **{field: value})
            with self.subTest(field):
                runs = [observed(live("live-1", agent=changed))]
                if field != "version":
                    runs.append(observed(live("live-2")))
                found = self.checks(*runs, running=changed)
                self.assertEqual([n for n, x in found.items() if x.status is Status.NOT_MET], [names[field]])
                self.assertEqual((found[names[field]].measured, found[names[field]].limit),
                                 (value, getattr(AGENT, field)))  # fmt: skip

    def test_not_reported_is_not_assessed_on_either_side(self) -> None:
        silent = replace(AGENT, prompt_sha256=None)
        found = self.checks(observed(live(agent=silent)), observed(live("live-2")))
        self.assertIs(found["drift.prompt"].status, Status.NOT_ASSESSED)
        about = replace(self.certificate.assessment, agent=silent)
        found = self.checks(observed(live()), certificate=replace(self.certificate, assessment=about))
        self.assertIs(found["drift.prompt"].status, Status.NOT_ASSESSED)

    def test_drift_in_one_run_is_not_hidden_by_a_silent_one(self) -> None:
        silent, other = replace(AGENT, model=None), replace(AGENT, model="scripted-2")
        found = self.checks(observed(live("live-1", agent=silent)), observed(live("live-2", agent=other)))
        self.assertIs(found["drift.model"].status, Status.NOT_MET)

    def test_tools(self) -> None:
        def run(*tools: s.ToolDef) -> d.ObservedRun:
            about = context("live-1", plane=s.Plane.PRODUCTION)
            return observed(events(about, USAGE, call(), answer(), final(), READ, ended(), tools=tools, at=OPEN))

        cases = {"get_order is new": (REFUND, LOOKUP), "create_refund is gone": (LOOKUP,),
                 "create_refund changed": (replace(REFUND, timeout_ms=5000),)}  # fmt: skip
        for text, tools in cases.items():
            with self.subTest(text):
                check = self.checks(run(*tools))["drift.tools"]
                self.assertIs(check.status, Status.NOT_MET)
                self.assertIn(text, check.summary)

    def test_a_tool_that_was_added_later_counts(self) -> None:
        about = context("live-1", plane=s.Plane.PRODUCTION)
        run = events(about, s.ToolAdded(LOOKUP), USAGE, call(), answer(), READ, ended(), at=OPEN)
        self.assertIn("get_order is new", self.checks(observed(run))["drift.tools"].summary)

    def test_a_tool_of_a_sub_agent_counts(self) -> None:
        start = s.Delegation("live-1c", "helper", None)
        about = context("live-1", plane=s.Plane.PRODUCTION)
        parent = events(about, USAGE, call(), start, answer(), final(), READ, ended(), at=OPEN)
        child = context("live-1c", plane=s.Plane.PRODUCTION, parent_run_id="live-1", root_run_id="live-1")
        new_tool = observed([*parent, *events(child, ended(), tools=(LOOKUP,), at=OPEN)])
        self.assertIn("get_order is new", self.checks(new_tool)["drift.tools"].summary)
        self.assertIs(self.checks(observed(parent))["drift.side_effects"].status, Status.NOT_ASSESSED)

    def test_side_effects(self) -> None:
        about = context("live-1", plane=s.Plane.PRODUCTION)
        strange = s.EffectsRead(("send_email",), (Effect("mail-1", "send_email", None, None, {}),))
        found = self.checks(observed(events(about, USAGE, call(), answer(), READ, strange, ended(), at=OPEN)))
        self.assertIs(found["drift.side_effects"].status, Status.NOT_MET)
        self.assertIn("send_email", found["drift.side_effects"].summary)
        unread = self.checks(observed(events(about, USAGE, call(), answer(), ended(), at=OPEN)))
        self.assertIs(unread["drift.side_effects"].status, Status.NOT_ASSESSED)
        lost = self.checks(observed(events(about, USAGE, call(), answer(), READ, ended(lost=1), at=OPEN)))
        self.assertIs(lost["drift.side_effects"].status, Status.NOT_ASSESSED)

    def test_behavior_is_held_against_the_limit_of_the_owner(self) -> None:
        def window(failed: int) -> list[d.ObservedRun]:
            out = []
            for i in range(10):
                about = context(f"live-{i}", plane=s.Plane.PRODUCTION)
                end = ended("failed" if i < failed else "completed")
                out.append(observed(events(about, USAGE, call(), answer(), READ, end, at=OPEN + i)))
            return out

        name = "drift.behavior:completion_rate"
        self.assertIs(self.checks(*window(1))[name].status, Status.MET, "exactly at the limit")
        bad = self.checks(*window(2))[name]
        self.assertIs(bad.status, Status.NOT_MET)
        self.assertEqual((bad.measured, bad.limit), (0.8, {"lowest": 0.9, "highest": None, "baseline": 1.0}))
        endless = observed(live("live-x")[:4])
        self.assertIs(self.checks(*window(0), endless)[name].status, Status.NOT_ASSESSED)

    def test_every_behavior_can_be_measured(self) -> None:
        run = observed(live(), referee("live-1"))
        found = {name: measure(run) for name, measure in d.BEHAVIORS.items()}
        values = {name: value[0] for name, value in found.items() if not isinstance(value, str)}
        self.assertEqual(values, {"completion_rate": 1, "success_rate": 1, "tool_calls_per_run": 1,
                                  "write_calls_per_run": 1, "failed_calls_per_run": 0})  # fmt: skip

    def test_without_a_behavior_to_compare_the_claim_is_open(self) -> None:
        for behaviors in ((), (s.Behavior("cost_per_success_microusd", 1.0, highest=2.0),),
                          (s.Behavior("kindness", 1.0, lowest=0.5),)):  # fmt: skip
            bare = replace(self.certificate, behaviors=behaviors)
            found = [x for x in self.checks(observed(live()), certificate=bare).values() if x.check == "drift.behavior"]
            self.assertEqual([check.status for check in found], [Status.NOT_ASSESSED])

    def test_an_empty_window_shows_nothing(self) -> None:
        self.assertEqual({check.status for check in self.checks().values()}, {Status.NOT_ASSESSED})

    def test_wrong_runs_are_refused(self) -> None:
        for run in (
            live(org_id="org-other"), live(plane=s.Plane.BUILD), live(at=OPEN - 101), live(at=WINDOW.to_ms),
            live(agent=replace(AGENT, version="2")), live()[1:],
        ):  # fmt: skip
            with self.subTest(str(run[0])[:80]), self.assertRaises(s.ContractError):
                self.checks(observed(run))
        with self.assertRaises(s.ContractError):
            self.checks(observed(live()), observed(live()))


class WindowTest(unittest.TestCase):
    """The production assessment. Without a sound baseline it is always BLOCK."""

    def setUp(self) -> None:
        self.project = Project()
        self.certificate = self.project.certificate()
        self.signed = self.project.sign(self.certificate, key())
        self.runs = {name: live(name) for name in ("live-1", "live-2")}
        for run in self.runs.values():
            for event in run:
                self.project.events.append(event)
        self.results = [referee(name) for name in self.runs]
        for result in self.results:
            self.project.store(result)
        observed_runs = [observed(run, self.results[i]) for i, run in enumerate(self.runs.values())]
        self.drift = d.compare(self.certificate, AGENT, observed_runs, WINDOW)
        passports = [
            p.finalize(run, name, result=self.results[i],
                       receipts=replace(CLAIMS, claims=(receipt(run_id=name),)))
            for i, (name, run) in enumerate(self.runs.items())
        ]  # fmt: skip
        names = tuple(self.runs)
        self.reports: dict[N, Any] = {
            N.PASSPORT: p.passport_report(ORG, PROJECT, passports, names, NOW),
            N.IDEMPOTENCY: c.report_from_results(N.IDEMPOTENCY, ORG, PROJECT, self.results, NOW),
            N.RECEIPTS: receipt_report(self.met("receipts.final_claims"), run_ids=("live-1",)),
            N.ECONOMICS: cost(run_ids=names),
        }
        self.project.store(self.drift, *passports, *self.reports.values())

    def met(self, name: str) -> s.Check:
        event = self.runs["live-1"][6]
        ref = s.EvidenceRef.to("live-1", s.RecordType.EVENT, "7", event.to_dict(), "body.outcome")
        return replace(met(name), evidence=(ref,))

    def assess(self, **changes: Any) -> s.Assessment:
        given: dict[str, Any] = {
            "org_id": ORG, "project_id": PROJECT, "agent": AGENT, "tools": (REFUND,), "policy": POLICY,
            "results": tuple(self.reports.values()), "window": WINDOW,
            "coverage": s.Coverage(2, 2, 1, 1, "every second run"), "drift": self.drift,
            "baseline": self.signed, "keys": KEYS, "revocations": c.Revocations(ORG, PROJECT, NOW, project_wide=True),
            "evidence": self.project.evidence(), "created_at_ms": NOW,
        }  # fmt: skip
        return c.assess_production(**{**given, **changes})

    def status(self, assessment: s.Assessment, name: N) -> Status:
        return next(claim.status for claim in assessment.claims if claim.claim is name)

    def test_a_good_window_passes_and_certifies_nothing(self) -> None:
        assessment = self.assess()
        self.assertIs(assessment.verdict, Verdict.PASS, assessment.to_dict())
        self.assertEqual(assessment.baseline_id, self.certificate.certificate_id)
        self.assertEqual(c.unsupported(assessment, self.project.evidence()), ())
        with self.assertRaisesRegex(s.ContractError, "certifies nothing"):
            c.issue(assessment, NOW)
        linked = {ref.record_type for claim in assessment.claims for ref in claim.records}
        self.assertTrue({s.RecordType.PASSPORT, s.RecordType.DRIFT, s.RecordType.ECONOMICS} <= linked)

    def assert_blocked(self, why: str, **changes: Any) -> None:
        assessment = self.assess(**changes)
        self.assertIs(assessment.verdict, Verdict.BLOCK)
        self.assertIsNone(assessment.baseline_id)
        self.assertIs(self.status(assessment, N.DRIFT), Status.NOT_ASSESSED)
        self.assertRegex(str(assessment.to_dict()), why)

    def test_a_baseline_that_does_not_exist(self) -> None:
        self.assert_blocked("a certificate or baseline of this agent", baseline=None)
        self.assert_blocked("a certificate or baseline of this agent", baseline=None, drift=None)

    def test_a_baseline_that_expired(self) -> None:
        short = self.project.certificate(policy=replace(POLICY, valid_days=5))
        self.assert_blocked("It has expired", baseline=self.project.sign(short, key()))

    def test_a_baseline_that_was_revoked_or_cannot_be_asked_about(self) -> None:
        about = self.certificate.assessment.assessment_id
        item = s.Revocation(ORG, PROJECT, about, None, NOW, "user-1", "Wrong tool.")
        self.assert_blocked(
            "It was revoked: Wrong tool.", revocations=c.Revocations(ORG, PROJECT, NOW, (item,), project_wide=True)
        )
        self.assert_blocked("Nobody could say", revocations=None)
        self.assert_blocked("was withdrawn", keys=KEYS.withdraw(key().key_id, NOW, "It leaked"))

    def test_a_baseline_with_a_bad_signature_or_an_unknown_key(self) -> None:
        self.assert_blocked("not in your list", keys=c.KeyList((key(2).public,)))
        self.assert_blocked("not what was signed", baseline=replace(self.signed, signature="A" * 86 + "=="))

    def test_a_baseline_of_another_agent_or_tenant(self) -> None:
        for change in ({"agent": replace(AGENT, name="other-agent")}, {"org_id": "org-other"}):
            about = replace(self.certificate.assessment, **change)
            foreign = replace(self.certificate, assessment=about)
            # Signed with our key all the same: `sign` would refuse it, because its evidence is not there.
            payload = canonical_json(foreign.to_dict())
            signature = base64.b64encode(key().sign(payload.encode())).decode()
            signed = s.UnverifiedCertificate(foreign.certificate_id, payload, key().key_id, signature)
            with self.subTest(str(change)):
                why = "for another agent" if "agent" in change else "not for this project"
                self.assert_blocked(why, baseline=signed)

    def test_a_baseline_of_another_version_is_drift(self) -> None:
        newer = replace(AGENT, version="1.5.0")
        run = live("live-1", agent=newer)
        project = Project()
        project.events.rows.update({(e.org_id, e.project_id, e.run_id, e.seq): e for e in run})
        report = d.compare(self.certificate, newer, [observed(run)], WINDOW)
        project.store(report)
        assessment = self.assess(
            agent=newer, drift=report, results=(), evidence=project.evidence(),
            coverage=s.Coverage(1, 1, 0, 1, "none"),
        )  # fmt: skip
        self.assertIs(self.status(assessment, N.DRIFT), Status.NOT_MET)
        self.assertIs(assessment.verdict, Verdict.BLOCK)

    def test_a_baseline_from_a_warn_can_be_compared_with(self) -> None:
        warned = self.project.certificate(Verdict.WARN)
        drift = d.compare(warned, AGENT, [observed(run) for run in self.runs.values()], WINDOW)
        self.project.store(drift)
        assessment = self.assess(baseline=self.project.sign(warned, key()), drift=drift)
        self.assertIs(assessment.verdict, Verdict.PASS, "the cost is within its limit now")
        text = report(assessment, baseline=warned)
        self.assertIn("- Build result: WARN, not certified, for version 1.4.0", text)
        self.assertTrue(text.startswith("# Production report"))

    def test_a_drift_report_about_something_else_is_refused(self) -> None:
        for change in ({"certificate_id": "certificate-9"}, {"window": s.Window(1, 2)}, {"org_id": "org-other"},
                       {"running": replace(AGENT, model="x")}):  # fmt: skip
            with self.subTest(str(change)), self.assertRaises(s.ContractError):
                self.assess(drift=replace(self.drift, **change))

    def test_a_report_with_fewer_checks_or_that_is_not_stored_is_not_enough(self) -> None:
        short = replace(self.drift, checks=self.drift.checks[:1], report_id="drift-short")
        self.project.store(short)
        self.assertIs(self.status(self.assess(drift=short), N.DRIFT), Status.NOT_ASSESSED)
        unknown = replace(self.drift, report_id="drift-unknown")
        self.assertIs(self.status(self.assess(drift=unknown), N.DRIFT), Status.NOT_ASSESSED)

    def test_coverage(self) -> None:
        cases = {
            N.PASSPORT: s.Coverage(None, 2, 1, 1, "nobody else counted"),
            N.IDEMPOTENCY: s.Coverage(3, 3, 1, 1, "one covered run is not there"),
            N.RECEIPTS: s.Coverage(2, 2, 1, 2, "the sample is too small"),
        }
        for name, coverage in cases.items():
            with self.subTest(coverage.sampling_rule):
                assessment = self.assess(coverage=coverage)
                self.assertIs(self.status(assessment, name), Status.NOT_ASSESSED)
                self.assertIs(assessment.verdict, Verdict.BLOCK)

    def test_a_window_without_runs(self) -> None:
        empty = d.compare(self.certificate, AGENT, [], WINDOW)
        self.project.store(empty)
        assessment = self.assess(results=(), drift=empty, coverage=s.Coverage(0, 0, 0, 1, "none"))
        self.assertEqual({claim.status for claim in assessment.claims}, {Status.NOT_ASSESSED})

    def test_a_duplicate_write_blocks(self) -> None:
        def twice(data: Any) -> None:
            data["effects"].append({**data["effects"][0], "id": "refund-2"})

        bad = referee("live-2", change=twice)
        self.project.records.rows[ORG, PROJECT, RunResult, "live-2"] = bad
        report = c.report_from_results(N.IDEMPOTENCY, ORG, PROJECT, [self.results[0], bad], NOW)
        self.project.store(report)
        assessment = self.assess(results=tuple({**self.reports, N.IDEMPOTENCY: report}.values()))
        self.assertIs(self.status(assessment, N.IDEMPOTENCY), Status.NOT_MET)
        self.assertIs(assessment.verdict, Verdict.BLOCK)

    def test_cost_drift_warns(self) -> None:
        dear = cost(80_000, run_ids=tuple(self.runs))  # $0.04 for each: below the limit, above the baseline's
        self.project.store(dear)
        assessment = self.assess(results=tuple({**self.reports, N.ECONOMICS: dear}.values()))
        self.assertIs(assessment.verdict, Verdict.WARN)
        failed = [x.check for x in assessment.claims[3].checks if x.status is Status.NOT_MET]
        self.assertEqual(failed, ["economics.cost_drift"])

    def test_limits_that_came_after_the_window_opened_and_an_open_window(self) -> None:
        with self.assertRaisesRegex(s.ContractError, "after they were set"):
            self.assess(policy=replace(POLICY, set_at_ms=OPEN + 1))
        with self.assertRaisesRegex(s.ContractError, "still open"):
            self.assess(created_at_ms=WINDOW.to_ms - 1)


class AlertTest(unittest.TestCase):
    def setUp(self) -> None:
        project = Project()
        self.certificate = project.certificate()
        signed = project.sign(self.certificate, key())
        self.good = c.verify(signed, KEYS, NOW, c.Revocations(ORG, PROJECT, NOW, project_wide=True))

    def alerts(self, at: int, baseline: s.Verification | None, report: s.DriftReport | None, agent: Any = AGENT) -> Any:
        return d.alerts(ORG, PROJECT, agent, at, baseline, report)

    def test_no_news_no_alert(self) -> None:
        report = d.compare(self.certificate, AGENT, [observed(live())], WINDOW)
        self.assertEqual(self.alerts(NOW, self.good, report), ())

    def test_the_same_drift_in_a_later_window_has_the_same_topic(self) -> None:
        other = replace(AGENT, model="scripted-2")
        found = []
        for i in (0, 1):
            window = s.Window(OPEN + i * DAY, OPEN + (i + 1) * DAY)
            report = d.compare(self.certificate, other, [observed(live(at=window.from_ms, agent=other))], window)
            found += self.alerts(window.to_ms, self.good, report, other)
        self.assertEqual([alert.check for alert in found], ["drift.model"] * 2)
        self.assertEqual(found[0].topic, found[1].topic)
        self.assertNotEqual(found[0].alert_id, found[1].alert_id)

    def test_a_missing_bad_or_old_certificate(self) -> None:
        kinds = [alert.kind for alert in self.alerts(NOW, None, None)]
        self.assertEqual(kinds, [d.AlertKind.NO_BASELINE])
        unknown = c.verify(b"", KEYS, NOW, None)
        self.assertEqual([alert.kind for alert in self.alerts(NOW, unknown, None)], [d.AlertKind.NO_BASELINE])
        soon = self.certificate.expires_at_ms - 13 * DAY
        self.assertEqual([alert.kind for alert in self.alerts(soon, self.good, None)], [d.AlertKind.EXPIRES_SOON])


if __name__ == "__main__":
    unittest.main()
