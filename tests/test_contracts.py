"""The published contracts: fixtures, JSON Schema files, evidence, prices and result rules."""

from __future__ import annotations

import hashlib
import json
import struct
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from dataclasses import fields
from io import StringIO
from pathlib import Path
from typing import Any, get_args

from plotarmor import schema as s
from plotarmor.contract import ContractError, Status, Verdict, canonical_json
from plotarmor.schema.__main__ import PUBLISHED, files, main
from plotarmor.schema.jsonschema import mismatches, unsupported

ROOT = Path(__file__).parent.parent
FIXTURES = ROOT / "tests" / "contracts"


def valid(name: str) -> list[dict[str, Any]]:
    data = json.loads((FIXTURES / "valid" / f"{name}.json").read_text(encoding="utf-8"))
    return data if isinstance(data, list) else [data]


def json_schema(name: str) -> Any:
    return json.loads((ROOT / "schemas" / f"{name}.schema.json").read_text(encoding="utf-8"))


def put(data: Any, path: str, value: Any) -> None:
    *parents, last = path.split(".")
    for part in parents:
        data = data[int(part)] if isinstance(data, list) else data[part]
    data[int(last) if isinstance(data, list) else last] = value


class FixtureTest(unittest.TestCase):
    def test_valid_records_are_read_and_written_unchanged(self) -> None:
        for name, cls in PUBLISHED.items():
            for i, data in enumerate(valid(name)):
                with self.subTest(name, i=i):
                    self.assertEqual(cls.from_dict(data).to_dict(), data)
                    self.assertEqual(mismatches(json_schema(name), data), ())

    def test_invalid_records_are_refused_at_the_right_place(self) -> None:
        for case in json.loads((FIXTURES / "invalid.json").read_text(encoding="utf-8")):
            with self.subTest(case["record"], why=case["why"]):
                data = valid(case["record"])[case["item"]]
                for path, value in case["set"].items():
                    put(data, path, value)
                with self.assertRaises(ContractError) as caught:
                    PUBLISHED[case["record"]].from_dict(data)
                self.assertEqual(caught.exception.path, case["error_at"])
                by_schema = bool(mismatches(json_schema(case["record"]), data))
                self.assertEqual("schema" if by_schema else "rules", case["caught_by"])

    def test_every_contract_has_valid_and_invalid_fixtures(self) -> None:
        cases = json.loads((FIXTURES / "invalid.json").read_text(encoding="utf-8"))
        self.assertEqual({case["record"] for case in cases}, set(PUBLISHED))
        kinds = {event["body"]["kind"] for event in valid("event")}
        self.assertEqual(
            kinds, {f.default for body in get_args(s.Body) for f in fields(body) if f.name == "kind"}
        )


class CanonicalJsonTest(unittest.TestCase):
    """RFC 8785. The same vectors are for the TypeScript side."""

    vectors = json.loads((FIXTURES / "canonical.json").read_text(encoding="utf-8"))

    def test_the_published_vectors(self) -> None:
        for case in self.vectors["valid"]:
            with self.subTest(case["why"]):
                text = canonical_json(json.loads(case["json"]))
                self.assertEqual(text, case["canonical"])
                self.assertEqual(hashlib.sha256(text.encode()).hexdigest(), case["sha256"])
                self.assertEqual(s.sha256_of(json.loads(case["json"])), case["sha256"])
        for case in self.vectors["numbers"]:
            number = struct.unpack(">d", bytes.fromhex(case["ieee754"]))[0]
            self.assertEqual(canonical_json(number), case["canonical"])

    def test_refuses_what_has_no_exact_form(self) -> None:
        for case in self.vectors["refused"]:
            with self.subTest(case["why"]), self.assertRaises(ValueError):
                canonical_json(json.loads(case["json"]))
        for value in (object(), {1: "a"}):
            with self.assertRaises(TypeError):
                canonical_json(value)


class SchemaFilesTest(unittest.TestCase):
    def test_files_are_up_to_date(self) -> None:
        done = subprocess.run(
            [sys.executable, "-m", "plotarmor.schema", "schemas", "--check"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )  # fmt: skip
        self.assertEqual(done.returncode, 0, done.stderr)

    def test_the_check_notices_a_stale_a_missing_and_an_extra_file(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(main([folder]), 0)
            self.assertEqual(main([folder, "--check"]), 0)
            event = Path(folder, "event.schema.json")
            text = event.read_text(encoding="utf-8")
            for break_it in (
                lambda: event.write_text(text + " ", encoding="utf-8"),
                event.unlink,
                lambda: (event.write_text(text), Path(folder, "old.schema.json").write_text("{}")),
            ):
                break_it()
                with redirect_stderr(StringIO()) as said:
                    self.assertEqual(main([folder, "--check"]), 1)
                self.assertIn("Out of date", said.getvalue())

    def test_our_checker_decides_every_keyword_that_we_publish(self) -> None:
        for name in files():
            self.assertEqual(unsupported(json_schema(name.removesuffix(".schema.json"))), (), name)


class CompatibilityTest(unittest.TestCase):
    def test_a_certificate_that_was_signed_before_a_field_was_added_stays_readable(self) -> None:
        old = s.UnverifiedCertificate.from_dict(valid("signed-certificate")[0])
        self.assertNotIn("baseline_sha256", old.payload)
        self.assertIsNone(old.read_unverified().assessment.baseline_sha256)


class EvidenceTest(unittest.TestCase):
    def test_a_changed_record_or_quote_is_no_evidence(self) -> None:
        ref = s.EvidenceRef.from_dict(valid("evidence-reference")[0])
        event = valid("event")[int(ref.record_id) - 1]
        ref.verify(event)
        put(event, ref.path, "Your refund of $90.00 for order-1042 is complete.")
        with self.assertRaisesRegex(ContractError, "not the value that was cited"):
            ref.verify(event)

    def test_a_reference_to_nothing_cannot_be_built(self) -> None:
        with self.assertRaisesRegex(ContractError, "is not in the record"):
            s.EvidenceRef.to("run-1", s.RecordType.EVENT, "1", valid("event")[0], "body.nothing")


class ResultRulesTest(unittest.TestCase):
    def claims(self, **statuses: Status) -> list[s.ClaimResult]:
        out = []
        for item in s.Assessment.from_dict(valid("assessment")[0]).claims:
            status = statuses.get(item.claim.value, Status.MET)
            missing = ("a record",) if status is Status.NOT_ASSESSED else ()
            check = s.Check(item.checks[0].check, None, status, "x", item.checks[0].evidence, missing)
            out.append(s.ClaimResult(item.claim, status, (check,)))
        return out

    def test_only_a_claim_that_is_not_required_can_give_warn(self) -> None:
        for bad in (Status.NOT_MET, Status.NOT_ASSESSED, Status.INCONCLUSIVE):
            self.assertIs(s.decide(self.claims(stability=bad)), Verdict.BLOCK)
            self.assertIs(s.decide(self.claims(economics=bad)), Verdict.WARN)
        self.assertIs(s.decide(self.claims()), Verdict.PASS)
        self.assertIs(s.decide([]), Verdict.BLOCK)

    def test_nothing_that_applies_is_not_assessed(self) -> None:
        self.assertIs(s.combine([]), Status.NOT_ASSESSED)
        self.assertIs(s.combine([Status.NOT_APPLICABLE]), Status.NOT_ASSESSED)
        self.assertIs(s.combine([Status.MET, Status.NOT_APPLICABLE]), Status.MET)


class PriceTest(unittest.TestCase):
    def test_unknown_is_never_zero(self) -> None:
        prices = s.PriceTable.from_dict(valid("price-table")[0])
        usage = s.ModelUsage("u", "scripted-1", 1_000, 100, cached_input_tokens=400)
        self.assertEqual(prices.cost_of(usage), 600 * 3 + 120 + 100 * 15)
        self.assertEqual(prices.cost_of(s.ModelUsage("u", "scripted-1", 1, 0)), 3)
        self.assertIsNone(prices.cost_of(s.ModelUsage("u", "other", 1, 1)))
        self.assertIsNone(prices.cost_of(s.ModelUsage("u", "scripted-1", 1)))


if __name__ == "__main__":
    unittest.main()
