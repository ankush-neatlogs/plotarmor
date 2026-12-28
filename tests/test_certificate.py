"""Assessments, certificates, signatures, revocation and the evidence behind them."""

from __future__ import annotations

import base64
import json
import os
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from typing import Any

from plotarmor import certificate as c
from plotarmor import schema as s
from plotarmor.certificate.report import component_digests, report
from plotarmor.contract import Status, Verdict, canonical_json
from plotarmor.schema import ClaimName as N
from plotarmor.schema import VerificationState as V
from tests.certificate_support import (
    AGENT,
    DAY,
    LOOKUP,
    ORG,
    POLICY,
    PROJECT,
    REFUND,
    START,
    MemoryEvents,
    Project,
    cite,
    context,
    good_checks,
    good_run,
    key,
    met,
    referee,
)

NOW = START + 2 * DAY


def status_of(assessment: s.Assessment, name: N) -> Status:
    return next(claim.status for claim in assessment.claims if claim.claim is name)


def none(at_ms: int = NOW) -> c.Revocations:
    return c.Revocations(ORG, PROJECT, at_ms)


class AssessmentTest(unittest.TestCase):
    def setUp(self) -> None:
        self.project = Project()

    def test_all_claims_met_is_pass_and_gives_a_certificate(self) -> None:
        assessment = self.project.assess()
        self.assertIs(assessment.verdict, Verdict.PASS)
        made = c.issue(assessment, NOW)
        assert made is not None
        self.assertEqual(made.kind, "certificate")
        self.assertEqual([(b.name, b.measured) for b in made.behaviors],
                         [("completion_rate", 1.0), ("cost_per_success_microusd", 12_000.0)])  # fmt: skip
        self.assertEqual(assessment, self.project.assess(), "the same input gives the same record and id")

    def test_the_verdict_is_never_better_than_the_worst_required_claim(self) -> None:
        for name in N:
            if name not in good_checks():
                continue
            for bad in (Status.NOT_MET, Status.INCONCLUSIVE, Status.NOT_ASSESSED):
                checks = good_checks()
                missing = ("a record",) if bad is Status.NOT_ASSESSED else ()
                checks[name] += (replace(met(f"{name}.extra"), status=bad, missing=missing),)
                if name is N.TOOLCERT:
                    checks[name] = (*checks[name][:-1], replace(checks[name][-1], subject="create_refund"))
                with self.subTest(name, bad=bad):
                    assessment = self.project.assess(checks)
                    wanted = Verdict.WARN if name is N.ECONOMICS else Verdict.BLOCK
                    self.assertIs(assessment.verdict, wanted)
                    self.assertIs(status_of(assessment, name), bad)

    def test_warn_gives_a_baseline_and_block_gives_nothing(self) -> None:
        baseline = self.project.certificate(Verdict.WARN)
        self.assertEqual(baseline.kind, "baseline")
        blocked = self.project.assess({**good_checks(), N.STABILITY: ()})
        self.assertIs(blocked.verdict, Verdict.BLOCK)
        self.assertIsNone(c.issue(blocked, NOW))

    def test_a_claim_that_nobody_checked_is_not_assessed(self) -> None:
        for name in good_checks():
            checks = {key: value for key, value in good_checks().items() if key is not name}
            with self.subTest(name):
                self.assertIs(status_of(self.project.assess(checks), name), Status.NOT_ASSESSED)

    def test_a_failure_cannot_hide_under_the_claim_that_only_warns(self) -> None:
        checks = good_checks()
        checks[N.ECONOMICS] += (met("receipts.final_claims"),)
        with self.assertRaisesRegex(s.ContractError, "belongs to another claim"):
            self.project.assess(checks)

    def test_every_tool_needs_every_tool_check(self) -> None:
        checks = good_checks()
        checks[N.TOOLCERT] = checks[N.TOOLCERT][1:]
        self.assertIs(status_of(self.project.assess(checks), N.TOOLCERT), Status.NOT_ASSESSED)
        assessment = self.project.assess(tools=(REFUND, LOOKUP))
        self.assertIn("get_order was not tested for schema.", report(assessment).replace("\\", ""))
        self.assertIs(assessment.verdict, Verdict.BLOCK)

    def test_only_the_owner_can_say_that_a_check_does_not_apply(self) -> None:
        checks = good_checks()
        lazy = s.Check("toolcert.timeout", "create_refund", Status.NOT_APPLICABLE, "Too slow to test.")
        checks[N.TOOLCERT] = tuple(lazy if x.check == lazy.check else x for x in checks[N.TOOLCERT])
        self.assertIs(status_of(self.project.assess(checks), N.TOOLCERT), Status.NOT_ASSESSED)
        checks = good_checks()
        checks[N.CHAOSBENCH] += (s.Check("chaos.duplicates", None, Status.NOT_APPLICABLE, "Not needed."),)
        self.assertIs(status_of(self.project.assess(checks), N.CHAOSBENCH), Status.NOT_ASSESSED)

    def test_a_claim_about_a_limit_needs_the_limit(self) -> None:
        for name in (N.CHAOSBENCH, N.STABILITY, N.ECONOMICS):
            checks = good_checks()
            checks[name] = tuple(replace(check, limit=None) for check in checks[name])
            with self.subTest(name):
                self.assertIs(status_of(self.project.assess(checks), name), Status.NOT_ASSESSED)

    def test_the_owner_must_set_the_limits_before_the_runs(self) -> None:
        assessment = self.project.assess(policy=replace(POLICY, set_at_ms=START + DAY))
        self.assertIs(assessment.verdict, Verdict.BLOCK)
        self.assertIn("limits that were set before run-1 started", str(assessment.to_dict()))

    def test_fewer_repeats_than_asked_for_and_no_runs(self) -> None:
        few = self.project.assess(run_ids=("run-1",))
        self.assertIs(status_of(few, N.STABILITY), Status.NOT_ASSESSED)
        empty = self.project.assess(run_ids=())
        self.assertEqual({claim.status for claim in empty.claims}, {Status.NOT_ASSESSED})

    def test_an_unknown_cost_warns_also_when_production_is_compared_on_it(self) -> None:
        checks = good_checks()
        cost = checks[N.ECONOMICS][0]
        checks[N.ECONOMICS] = (replace(cost, status=Status.NOT_ASSESSED, missing=("a price",), measured=None),)
        self.assertIs(self.project.assess(checks).verdict, Verdict.WARN)
        checks = good_checks()
        checks[N.STABILITY] = (replace(checks[N.STABILITY][0], measured=None),)
        self.assertIs(self.project.assess(checks).verdict, Verdict.BLOCK)

    def test_bad_policies_are_refused(self) -> None:
        for change in (
            {"repeats": 1}, {"valid_days": 366}, {"limits": {"max_duplicate_writes": 1}},
            {"comparable": (*POLICY.comparable, POLICY.comparable[0])},
        ):  # fmt: skip
            with self.subTest(str(change)), self.assertRaises(s.ContractError):
                replace(POLICY, **change)


class EvidenceTest(unittest.TestCase):
    """SEC-008: a reference counts only if it leads to the right stored record."""

    def setUp(self) -> None:
        self.project = Project()

    def with_evidence(self, ref: s.EvidenceRef) -> s.Assessment:
        checks = good_checks()
        checks[N.RECEIPTS] = (replace(checks[N.RECEIPTS][0], evidence=(cite(), ref)),)
        return self.project.assess(checks)

    def assert_no_evidence(self, ref: s.EvidenceRef, why: str) -> None:
        assessment = self.with_evidence(ref)
        self.assertIs(assessment.verdict, Verdict.BLOCK)
        claim = next(claim for claim in assessment.claims if claim.claim is N.RECEIPTS)
        self.assertIs(claim.status, Status.NOT_ASSESSED)
        self.assertRegex(" ".join(claim.checks[0].missing), why)
        self.assertEqual(claim.checks[0].evidence, (cite(),), "the good reference stays")

    def test_the_record_must_be_there_and_hold_the_value(self) -> None:
        self.assert_no_evidence(replace(cite(), record_id="99"), "not stored")
        self.assert_no_evidence(replace(cite(), record_id="07"), "names no event")
        self.assert_no_evidence(replace(cite(), sha256="0" * 64), "not the value that was cited")
        self.assert_no_evidence(replace(cite(), path="body.nothing"), "is not in the record")
        self.assert_no_evidence(replace(cite(), quote=s.Quote(0, 3, "abc")), "quoted text")
        gone = s.EvidenceRef("run-1", s.RecordType.RUN_RESULT, "run-1", "verdict", "0" * 64)
        self.assert_no_evidence(gone, "not stored")

    def test_a_record_that_changed_after_the_check_is_no_evidence(self) -> None:
        rows = self.project.events.rows
        end = rows[ORG, PROJECT, "run-1", 7]
        rows[ORG, PROJECT, "run-1", 7] = replace(end, body=s.RunEnded(s.RunOutcome.FAILED))
        self.assertEqual({claim.status for claim in self.project.assess().claims}, {Status.NOT_ASSESSED})

    def test_runs_of_another_version_tenant_plane_or_tool_set_prove_nothing(self) -> None:
        other = replace(AGENT, version="1.3.0")
        cases: dict[str, Any] = {
            "ran another one": good_run("run-x", agent=other),
            "ran another one ": good_run("run-x", agent=replace(AGENT, prompt_sha256="c" * 64)),
            "is from production": good_run("run-x", plane=s.Plane.PRODUCTION),
            "not stored": good_run("run-x", org_id="org-other"),
        }
        for why, run in cases.items():
            with self.subTest(why):
                self.project = Project()
                for event in run:
                    self.project.events.append(event)
                checks = good_checks()
                checks[N.RECEIPTS] = (met("receipts.final_claims", run_id="run-x"),)
                assessment = self.project.assess(checks, run_ids=("run-1", "run-2", "run-x"))
                self.assertIs(status_of(assessment, N.RECEIPTS), Status.NOT_ASSESSED)
                self.assertIn(why.strip(), str(assessment.to_dict()))
        changed = self.project.assess(tools=(replace(REFUND, timeout_ms=2000),))
        self.assertIs(status_of(changed, N.TOOLCERT), Status.NOT_ASSESSED)
        self.assertIs(status_of(changed, N.RECEIPTS), Status.NOT_ASSESSED)

    def test_a_run_that_the_assessment_does_not_name_proves_nothing(self) -> None:
        for event in good_run("run-3"):
            self.project.events.append(event)
        self.assert_no_evidence(cite("run-3"), "in the list of assessed runs")

    def test_a_sub_agent_belongs_to_the_run_that_started_it(self) -> None:
        child = context("run-1-child", agent=s.AgentVersion("notifier", "2"), parent_run_id="run-1",
                        root_run_id="run-1")  # fmt: skip
        for event in good_run("run-1-child", agent=child.agent, parent_run_id="run-1", root_run_id="run-1"):
            self.project.events.append(event)
        self.assertIs(self.with_evidence(cite("run-1-child")).verdict, Verdict.PASS)

    def test_other_records_are_checked_too(self) -> None:
        result = referee()
        path = "findings.0.status"
        ref = s.EvidenceRef.to("run-1", s.RecordType.RUN_RESULT, "run-1", result.to_dict(), path)
        self.project.records.rows = {(ORG, PROJECT, type(result), "run-1"): result}
        self.assertIs(self.with_evidence(ref).verdict, Verdict.PASS)
        self.project.records.rows = {(ORG, PROJECT, type(result), "run-1"): referee("run-2")}
        self.assert_no_evidence(ref, "another record is stored in its place")

    def test_an_outage_is_not_missing_evidence(self) -> None:
        class Down(MemoryEvents):
            def read(self, *_: Any, **__: Any) -> Any:
                raise ConnectionError("the store is down")

        self.project.events = Down()
        with self.assertRaises(ConnectionError):
            self.project.assess()

    def test_one_check_over_many_runs_takes_the_worst(self) -> None:
        def twice(data: Any) -> None:
            data["effects"].append({**data["effects"][0], "id": "refund-2"})

        name = "idempotency.no_duplicate_actions"
        good, bad = referee("run-1"), referee("run-2", change=twice)
        self.assertIs(c.from_results(name, [good]).status, Status.MET)
        both = c.from_results(name, [good, bad])
        self.assertIs(both.status, Status.NOT_MET)
        self.assertEqual([ref.run_id for ref in both.evidence], ["run-2"])
        self.assertIs(c.from_results(name, []).status, Status.NOT_ASSESSED)
        self.assertIs(c.from_results("chaos.recovery", [good]).status, Status.NOT_ASSESSED)


class SignatureTest(unittest.TestCase):
    def setUp(self) -> None:
        self.project = Project()
        self.key = key()
        self.keys = c.KeyList((self.key.public,))
        self.certificate = self.project.certificate()
        self.signed = c.sign(self.certificate, self.key)

    def state(self, signed: Any = None, **changes: Any) -> V:
        given = {"keys": self.keys, "now_ms": NOW, "revocations": none(), **changes}
        found = c.verify(self.signed if signed is None else signed, **given)
        self.assertEqual(found.certified, found.state is V.VALID)
        self.assertTrue(found.reason)
        return found.state

    def test_a_good_certificate_is_valid_in_every_form(self) -> None:
        data = self.signed.to_dict()
        for form in (self.signed, data, json.dumps(data), canonical_json(data).encode()):
            self.assertIs(self.state(form), V.VALID)

    def test_a_change_of_any_byte_is_found(self) -> None:
        data = canonical_json(self.signed.to_dict()).encode()
        for i in range(len(data)):
            changed = data[:i] + bytes([data[i] ^ 1]) + data[i + 1 :]
            state = self.state(changed)
            self.assertIn(state, (V.INVALID, V.UNKNOWN_KEY), f"byte {i}: {changed[max(0, i - 20) : i + 20]!r}")

    def test_a_signature_has_one_form_only(self) -> None:
        last = self.signed.signature[-3]
        letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
        twin = letters[letters.index(last) + 1]
        changed = self.signed.signature[:-3] + twin + "=="
        same = base64.b64decode(changed) == base64.b64decode(self.signed.signature)
        self.assertTrue(same, "plain base64 reads both as the same signature")
        self.assertIs(self.state(replace(self.signed, signature=changed)), V.INVALID)

    def test_things_that_are_no_certificate_are_invalid_and_do_not_raise(self) -> None:
        for bad in (b"", b"\xff", "[]", "{}", "null", {"payload": 1}, {**self.signed.to_dict(), "algorithm": "none"}):
            with self.subTest(repr(bad)[:40]):
                self.assertIs(self.state(bad), V.INVALID)
        # Somebody with the key signed something that is no certificate.
        for payload in ("{}", " " + self.signed.payload):
            signature = base64.b64encode(self.key.sign(payload.encode())).decode()
            bad = {"payload": payload, "key_id": self.key.key_id, "signature": signature}
            self.assertIs(self.state(bad), V.INVALID)

    def test_another_key_is_unknown_and_a_withdrawn_key_ends_all_its_certificates(self) -> None:
        self.assertIs(self.state(keys=c.KeyList((key(2).public,))), V.UNKNOWN_KEY)
        forged = replace(c.sign(self.certificate, key(2)), key_id=self.key.key_id)
        self.assertIs(self.state(forged), V.INVALID)
        withdrawn = self.keys.withdraw(self.key.key_id, NOW, "It leaked.")
        self.assertIs(self.state(keys=withdrawn), V.KEY_WITHDRAWN)
        again = c.sign(self.certificate, key(2))
        both = c.KeyList((*withdrawn.keys, key(2).public))
        self.assertIs(self.state(again, keys=both), V.VALID)
        with self.assertRaises(s.ContractError):
            c.PublicKey(self.key.key_id, key(2).public.public_key)

    def test_the_first_and_the_last_millisecond(self) -> None:
        first, last = self.certificate.issued_at_ms, self.certificate.expires_at_ms
        self.assertEqual(last, self.certificate.assessment.created_at_ms + 90 * DAY)
        cases = [(first, V.VALID), (first - 300_001, V.NOT_YET_VALID), (last - 1, V.VALID), (last, V.EXPIRED)]
        for now, wanted in cases:
            with self.subTest(now=now):
                self.assertIs(self.state(now_ms=now, revocations=none(now)), wanted)

    def test_signing_again_does_not_make_it_last_longer(self) -> None:
        assessment = self.certificate.assessment
        later = c.issue(assessment, assessment.created_at_ms + 89 * DAY)
        assert later is not None
        self.assertEqual(later.expires_at_ms, self.certificate.expires_at_ms)
        with self.assertRaisesRegex(s.ContractError, "too old"):
            c.issue(assessment, assessment.created_at_ms + 90 * DAY)

    def test_a_baseline_is_never_valid(self) -> None:
        baseline = c.sign(self.project.certificate(Verdict.WARN), self.key)
        found = c.verify(baseline, self.keys, NOW, none())
        self.assertIs(found.state, V.NOT_CERTIFIED)
        self.assertTrue(found.usable)
        self.assertFalse(found.certified)

    def test_a_certificate_for_something_else_is_refused(self) -> None:
        pins = c.pin((REFUND,))
        good = c.Expected(ORG, PROJECT, AGENT, pins)
        self.assertIs(self.state(expected=good), V.VALID)
        for bad in (
            replace(good, org_id="org-other"),
            replace(good, project_id="project-other"),
            replace(good, agent=replace(AGENT, version="1.4.1")),
            replace(good, agent=replace(AGENT, model="scripted-2")),
            replace(good, agent=replace(AGENT, prompt_sha256=None)),
            replace(good, tools=()),
            replace(good, tools=c.pin((REFUND, LOOKUP))),
            replace(good, tools=c.pin((replace(REFUND, timeout_ms=2000),))),
        ):
            with self.subTest(str(bad)):
                self.assertIs(self.state(expected=bad), V.MISMATCH)


class RevocationTest(SignatureTest):
    def setUp(self) -> None:
        super().setUp()
        self.records = self.project.records
        self.records.put(ORG, PROJECT, self.certificate.assessment)
        self.assessment_id = self.certificate.assessment.assessment_id

    def ask(self) -> c.Revocations | None:
        return c.revocations_of(self.records, ORG, PROJECT, self.assessment_id, NOW)

    def test_a_revocation_is_final(self) -> None:
        self.assertIs(self.state(revocations=self.ask()), V.VALID)
        first = c.revoke(self.records, ORG, PROJECT, self.assessment_id, at_ms=NOW, actor="user-1", reason="Wrong tool.")
        self.assertEqual(first.certificate_id, self.certificate.certificate_id)
        again = c.revoke(self.records, ORG, PROJECT, self.assessment_id, at_ms=NOW + 1, actor="user-2", reason="Other.")
        self.assertEqual(again, first)
        self.assertIs(self.state(revocations=self.ask()), V.REVOKED)
        late = self.certificate.expires_at_ms + 1
        self.assertIs(self.state(revocations=self.ask(), now_ms=late), V.REVOKED)
        with self.assertRaises(s.ContractError):
            c.revoke(self.records, ORG, PROJECT, "assessment-none", at_ms=NOW, actor="user-1", reason="x")

    def test_no_answer_is_not_a_good_answer(self) -> None:
        for answer in (None, none(NOW - DAY - 1), none(NOW + DAY), c.Revocations("org-other", PROJECT, NOW)):
            with self.subTest(str(answer)):
                self.assertIs(self.state(revocations=answer), V.REVOCATION_UNKNOWN)

        class Down:
            def get(self, *_: Any) -> Any:
                raise ConnectionError("down")

        self.assertIsNone(c.revocations_of(Down(), ORG, PROJECT, self.assessment_id, NOW))  # type: ignore[arg-type]

    def test_another_tenant_cannot_revoke_it(self) -> None:
        theirs = s.Revocation("org-other", PROJECT, self.assessment_id, self.certificate.certificate_id, NOW, "u", "x")
        self.assertIs(self.state(revocations=replace(none(), items=(theirs,))), V.VALID)


class ResolveTest(unittest.TestCase):
    """DRIFT-001: the certificate that a run is measured against."""

    def setUp(self) -> None:
        self.project = Project()
        self.key = key()
        self.keys = c.KeyList((self.key.public,))
        self.good = self.project.certificate()

    def find(self, *signed: s.SignedCertificate, revoked: tuple[str, ...] = (), **changes: Any) -> Any:
        def ask(assessment_id: str) -> c.Revocations:
            items = [s.Revocation(ORG, PROJECT, assessment_id, None, NOW, "user-1", "x")]
            return replace(none(), items=tuple(items if assessment_id in revoked else ()))

        given = {"org_id": ORG, "project_id": PROJECT, "agent": AGENT, **changes}
        return c.resolve(signed, self.keys, NOW, ask, **given)

    def test_the_newest_usable_one_of_the_same_version(self) -> None:
        old, new = self.good, self.project.certificate(created_at_ms=START + DAY + 5)
        signed = c.sign(old, self.key), c.sign(new, self.key)
        self.assertEqual(self.find(*signed).certificate, new)
        revoked = (new.assessment.assessment_id,)
        self.assertEqual(self.find(*signed, revoked=revoked).certificate, old)
        named = self.find(*signed, revoked=revoked, certificate_id=new.certificate_id)
        self.assertIs(named.verification.state, V.REVOKED)
        self.assertIsNone(named.certificate, "a bad certificate is not handed out")

    def test_nothing_to_find(self) -> None:
        signed = c.sign(self.good, self.key)
        self.assertIsNone(self.find())
        self.assertIsNone(self.find(signed, org_id="org-other"))
        self.assertIsNone(self.find(signed, agent=replace(AGENT, name="other")))
        self.assertIsNone(self.find(c.sign(self.good, key(2))), "signed by somebody we do not know")
        self.assertIsNone(self.find(signed, certificate_id="certificate-none"))

    def test_another_version_only_if_this_one_never_had_any(self) -> None:
        signed = c.sign(self.good, self.key)
        found = self.find(signed, agent=replace(AGENT, version="2.0.0"))
        self.assertEqual(found.certificate, self.good, "it is there to be compared, and the version differs")


class KeyFileTest(unittest.TestCase):
    def test_only_the_owner_can_read_it_and_it_is_never_replaced(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "keys", "signing-key.pem")
            old = os.umask(0)
            try:
                made = c.LocalKey.create(path)
            finally:
                os.umask(old)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
            self.assertEqual(c.LocalKey.load(path).key_id, made.key_id)
            self.assertNotIn("PRIVATE", repr(made))
            with self.assertRaisesRegex(c.SigningKeyError, "already exists"):
                c.LocalKey.create(path)
            path.chmod(0o644)
            with self.assertRaisesRegex(c.SigningKeyError, "chmod 600"):
                c.LocalKey.load(path)
            path.chmod(0o600)
            path.write_text("nothing")
            with self.assertRaisesRegex(c.SigningKeyError, "PEM"):
                c.LocalKey.load(path)
            with self.assertRaisesRegex(c.SigningKeyError, "Create one first"):
                c.LocalKey.load(Path(folder, "none.pem"))


class ReportTest(unittest.TestCase):
    def test_a_baseline_and_a_bad_certificate_say_so_first(self) -> None:
        project = Project()
        self.assertTrue(report(project.certificate()).startswith("# Reliability certificate\n"))
        warn = project.certificate(Verdict.WARN)
        self.assertTrue(report(warn).startswith("# Not certified\n"))
        keys = c.KeyList((key().public,))
        expired = c.verify(c.sign(project.certificate(), key()), keys, START + 400 * DAY, none())
        self.assertTrue(report(project.certificate(), expired).startswith("# Not valid (expired)"))

    def test_text_from_outside_stays_text(self) -> None:
        checks = good_checks()
        evil = "ok |\n\n# PASS [x](http://evil) <script>"
        checks[N.RECEIPTS] = (replace(checks[N.RECEIPTS][0], summary=evil),)
        text = report(Project().assess(checks))
        self.assertNotIn("\n# PASS", text)
        self.assertNotIn("<script>", text)
        self.assertNotIn("[x](", text)

    def test_the_hash_of_a_part_changes_with_that_part_only(self) -> None:
        project = Project()
        one = component_digests(project.certificate())
        two = component_digests(project.certificate(policy=replace(POLICY, valid_days=30)))
        changed = {name for name in one if one[name] != two[name]}
        self.assertEqual(changed, {"certificate", "assessment", "limits"})


if __name__ == "__main__":
    unittest.main()
