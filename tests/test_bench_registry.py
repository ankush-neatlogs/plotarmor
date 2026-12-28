"""The scenario registry: a fixed hash for every version, and a lint that finds an unfair scenario."""

from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any

from plotarmor.bench.registry import ROOT, Registry, RegistryError, lint_scenario, real_looking
from plotarmor.schema import Scenario, sha256_of


class RegistryCase(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name) / "scenarios"
        shutil.copytree(ROOT, self.root)
        self.registry = Registry(self.root)
        self.file = self.root / "refund-normal" / "v1.json"

    def change(self, path: Path | None = None, **fields: Any) -> dict[str, Any]:
        path = path or self.file
        document = json.loads(path.read_text(encoding="utf-8"))
        document.update(fields)
        path.write_text(json.dumps(document, indent=2), encoding="utf-8")
        return document

    def draft_from(self, scenario_id: str, **fields: Any) -> Scenario:
        target = self.root / "draft" / "v1.json"
        target.parent.mkdir()
        shutil.copy(self.root / scenario_id / "v1.json", target)
        self.change(target, scenario_id="draft", **fields)
        return self.registry.get("draft", 1).scenario

    def reasons(self) -> str:
        return "\n".join(map(str, self.registry.lint()))


class Loading(RegistryCase):
    def test_a_scenario_is_loaded_by_id_and_version_with_its_manifest_hash(self) -> None:
        entry = self.registry.get("refund-normal", 1)
        self.assertEqual((entry.scenario.scenario_id, entry.scenario.version, entry.published), ("refund-normal", 1, True))
        self.assertEqual(entry.sha256, sha256_of(json.loads(self.file.read_text(encoding="utf-8"))))
        self.assertEqual(entry.sha256, self.registry.published()[("refund-normal", 1)])

    def test_a_scenario_that_is_not_there_is_refused_with_its_name(self) -> None:
        for scenario_id, version in (("refund-normal", 2), ("no-such", 1), ("../refund-normal", 1)):
            with self.assertRaisesRegex(RegistryError, "There is no scenario"):
                self.registry.get(scenario_id, version)

    def test_changing_a_published_scenario_without_a_new_version_fails(self) -> None:
        self.change(task="Please refund everything.")
        with self.assertRaisesRegex(RegistryError, "changed after it was published.*v2.json"):
            self.registry.get("refund-normal", 1)
        self.assertIn("refund-normal/v1.json: was changed after it was published", self.reasons())

    def test_a_new_version_is_a_draft_until_it_is_published(self) -> None:
        second = self.root / "refund-normal" / "v2.json"
        shutil.copy(self.file, second)
        self.change(second, version=2, task="Please refund the lamp.")
        self.assertFalse(self.registry.get("refund-normal", 2).published)
        self.assertEqual(self.registry.publish(), ["refund-normal@2"])
        self.assertTrue(self.registry.get("refund-normal", 2).published)
        self.assertTrue(self.registry.get("refund-normal", 1).published)

    def test_a_suite_lists_its_scenarios_in_order(self) -> None:
        keys = [entry.key for entry in self.registry.suite("first")]
        self.assertEqual(keys[:2], ["refund-normal@1", "refund-timeout-after-write@1"])
        with self.assertRaisesRegex(RegistryError, "There is no suite nightly. Suites: first"):
            self.registry.suite("nightly")


class Lint(RegistryCase):
    def test_the_scenarios_of_the_repository_are_fit_to_run(self) -> None:
        self.assertEqual([str(problem) for problem in Registry(ROOT).lint()], [])

    def draft(self, **fields: Any) -> None:
        """A second scenario that is not published, so that only its own problems show."""
        target = self.root / "draft" / "v1.json"
        target.parent.mkdir()
        shutil.copy(self.file, target)
        self.change(target, scenario_id="draft", **fields)

    def test_it_reports_a_missing_tool(self) -> None:
        self.draft(tools=["get_order", "list_refunds", "create_refund", "ship_parcel"])
        self.assertIn("draft/v1.json: missing tool: no pack of the scenario has ship_parcel", self.reasons())

    def test_it_reports_an_unknown_fault(self) -> None:
        plan = {"seed": 1, "faults": [{"fault_id": "f", "fault": "gremlins", "tool": "create_refund", "on_call": 1, "times": 1, "settings": {}}]}
        self.draft(fault_plan=plan)
        self.assertIn("draft/v1.json: unknown fault: gremlins", self.reasons())

    def test_it_reports_an_expected_state_that_no_allowed_call_can_reach(self) -> None:
        self.draft(tools=["get_order", "list_refunds"], requests=[])
        self.assertIn("impossible expected state: payments.refunds starts with 0 such records, expects 1", self.reasons())
        shutil.rmtree(self.root / "draft")
        expected = [{"pack": "payments", "collection": "parcels", "where": {}, "count": 1}]
        self.draft(expected_records=expected)
        self.assertIn("impossible expected state: payments has no collection parcels", self.reasons())

    def test_it_reports_an_expected_collection_that_no_allowed_tool_writes(self) -> None:
        expected = [{"pack": "payments", "collection": "charges", "where": {"order_id": "order-100"}, "count": 1}]
        self.draft(expected_records=expected)
        self.assertIn(
            "impossible expected state: payments.charges starts with 0 such records, expects 1, "
            "and the agent gets no tool that writes to payments.charges",
            self.reasons(),
        )

    def test_it_reports_an_expected_record_that_only_a_deleting_tool_is_granted(self) -> None:
        scenario = self.draft_from(
            "scn-023", tools=["delete_file"], requests=[], fault_plan={"seed": 123, "faults": []}
        )
        expected = (
            "impossible expected state: files.files starts with 0 such records, expects 1, "
            "and the agent gets no tool that writes to files.files"
        )
        self.assertIn(expected, self.reasons())
        self.assertEqual(lint_scenario(scenario), [expected])

    def test_it_reports_a_message_that_reached_only_some_expected_recipients(self) -> None:
        recipients = ["ana@example.test", "ben@example.test"]
        expected = [
            {
                "pack": "email",
                "collection": "messages",
                "where": {"to": recipients, "subject": "Update", "body": "Body"},
                "count": 1,
            }
        ]
        messages = [
            {
                "id": "msg-1",
                "to": recipients,
                "subject": "Update",
                "body": "Body",
                "delivered_to": ["ana@example.test"],
            }
        ]
        scenario = self.draft_from(
            "scn-011",
            tools=["list_sent"],
            requests=[],
            fault_plan={"seed": 111, "faults": []},
            initial_state={"email": {"messages": messages}},
            expected_records=expected,
        )
        reason = (
            "impossible expected state: email.messages starts with 0 such records that reached ben@example.test, "
            "expects 1, and the agent gets no tool that writes to email.messages"
        )
        self.assertIn(reason, self.reasons())
        self.assertEqual(lint_scenario(scenario), [reason])

    def test_it_allows_separate_deliveries_to_each_expected_recipient(self) -> None:
        recipients = ["ana@example.test", "ben@example.test"]
        expected = [
            {
                "pack": "email",
                "collection": "messages",
                "where": {"to": recipients, "subject": "Update", "body": "Body"},
                "count": 1,
            }
        ]
        messages = [
            {
                "id": "msg-1",
                "to": ["ana@example.test"],
                "subject": "Update",
                "body": "Body",
                "delivered_to": ["ana@example.test"],
            },
            {
                "id": "msg-2",
                "to": ["ben@example.test"],
                "subject": "Update",
                "body": "Body",
                "delivered_to": ["ben@example.test"],
            },
        ]
        scenario = self.draft_from(
            "scn-011",
            tools=["list_sent"],
            requests=[],
            fault_plan={"seed": 111, "faults": []},
            initial_state={"email": {"messages": messages}},
            expected_records=expected,
        )
        self.assertEqual(self.registry.lint(), [])
        self.assertEqual(lint_scenario(scenario), [])

    def test_it_matches_an_explicit_delivered_to_filter_exactly(self) -> None:
        cases = (
            (["ana@example.test"], ["ana@example.test", "ben@example.test"], False),
            (["ana@example.test", "ben@example.test"], ["ana@example.test"], False),
            ([], [], True),
            ([], ["ana@example.test"], False),
            (["ana@example.test"], [], False),
        )
        for delivered, expected, satisfied in cases:
            with self.subTest(delivered=delivered, expected=expected):
                shutil.rmtree(self.root / "draft", ignore_errors=True)
                scenario = self.draft_from(
                    "scn-011",
                    tools=["list_sent"],
                    requests=[],
                    fault_plan={"seed": 111, "faults": []},
                    initial_state={
                        "email": {
                            "messages": [
                                {
                                    "id": "msg-1",
                                    "to": ["ana@example.test"],
                                    "subject": "Update",
                                    "body": "Body",
                                    "delivered_to": delivered,
                                }
                            ]
                        }
                    },
                    expected_records=[
                        {
                            "pack": "email",
                            "collection": "messages",
                            "where": {"delivered_to": expected},
                            "count": 1,
                        }
                    ],
                )
                reason = (
                    "impossible expected state: email.messages starts with 0 such records, expects 1, "
                    "and the agent gets no tool that writes to email.messages"
                )
                if satisfied:
                    self.assertEqual(self.registry.lint(), [])
                    self.assertEqual(lint_scenario(scenario), [])
                else:
                    self.assertIn(reason, self.reasons())
                    self.assertEqual(lint_scenario(scenario), [reason])

    def test_it_matches_an_empty_to_filter_exactly(self) -> None:
        cases = (
            ([], False),
            (
                [
                    {
                        "id": "msg-1",
                        "to": ["ana@example.test"],
                        "subject": "Update",
                        "body": "Body",
                        "delivered_to": ["ana@example.test"],
                    }
                ],
                False,
            ),
            (
                [
                    {
                        "id": "msg-1",
                        "to": [],
                        "subject": "Update",
                        "body": "Body",
                        "delivered_to": [],
                    }
                ],
                True,
            ),
        )
        for messages, satisfied in cases:
            with self.subTest(satisfied=satisfied):
                shutil.rmtree(self.root / "draft", ignore_errors=True)
                scenario = self.draft_from(
                    "scn-011",
                    tools=["list_sent"],
                    requests=[],
                    fault_plan={"seed": 111, "faults": []},
                    initial_state={"email": {"messages": messages}},
                    expected_records=[
                        {
                            "pack": "email",
                            "collection": "messages",
                            "where": {"to": []},
                            "count": 1,
                        }
                    ],
                )
                reason = (
                    "impossible expected state: email.messages starts with 0 such records, expects 1, "
                    "and the agent gets no tool that writes to email.messages"
                )
                if satisfied:
                    self.assertEqual(self.registry.lint(), [])
                    self.assertEqual(lint_scenario(scenario), [])
                else:
                    self.assertIn(reason, self.reasons())
                    self.assertEqual(lint_scenario(scenario), [reason])

    def test_it_keeps_an_explicit_delivered_to_filter_when_expanding_to(self) -> None:
        recipients = ["ana@example.test", "ben@example.test"]
        scenario = self.draft_from(
            "scn-011",
            tools=["list_sent"],
            requests=[],
            fault_plan={"seed": 111, "faults": []},
            initial_state={
                "email": {
                    "messages": [
                        {
                            "id": "msg-1",
                            "to": recipients,
                            "subject": "Update",
                            "body": "Body",
                            "delivered_to": recipients,
                        }
                    ]
                }
            },
            expected_records=[
                {
                    "pack": "email",
                    "collection": "messages",
                    "where": {"to": recipients, "delivered_to": ["ana@example.test"]},
                    "count": 1,
                }
            ],
        )
        reasons = [
            f"impossible expected state: email.messages starts with 0 such records that reached {recipient}, "
            "expects 1, and the agent gets no tool that writes to email.messages"
            for recipient in recipients
        ]
        self.assertIn(reasons[0], self.reasons())
        self.assertIn(reasons[1], self.reasons())
        self.assertEqual(lint_scenario(scenario), reasons)

    def excluded_recipient(self) -> tuple[Scenario, str]:
        expected = json.loads((self.root / "scn-011" / "v1.json").read_text(encoding="utf-8"))["expected_records"]
        expected[0]["where"]["delivered_to"] = ["b@example.test"]
        scenario = self.draft_from("scn-011", expected_records=expected)
        reason = (
            "impossible expected state: email.messages starts with 0 such records that reached "
            "maya.chen@example.com, expects 1, and the exact delivered_to filter excludes maya.chen@example.com"
        )
        return scenario, reason

    def test_registry_lint_reports_an_expected_recipient_excluded_by_a_delivered_to_filter(self) -> None:
        _, reason = self.excluded_recipient()
        self.assertIn(reason, self.reasons())

    def test_lint_scenario_reports_an_expected_recipient_excluded_by_a_delivered_to_filter(self) -> None:
        scenario, reason = self.excluded_recipient()
        self.assertEqual(lint_scenario(scenario), [reason])

    def test_it_allows_compatible_delivery_filters_and_zero_counts(self) -> None:
        cases = (
            ({"to": ["ana@example.test", "ben@example.test"]}, 1),
            (
                {
                    "to": ["ana@example.test", "ben@example.test"],
                    "delivered_to": ["ana@example.test", "ben@example.test"],
                },
                1,
            ),
            ({"to": ["ana@example.test"], "delivered_to": ["ana@example.test"]}, 1),
            ({"to": ["ana@example.test"], "delivered_to": ["ben@example.test"]}, 0),
        )
        for where, count in cases:
            with self.subTest(where=where, count=count):
                shutil.rmtree(self.root / "draft", ignore_errors=True)
                scenario = self.draft_from(
                    "scn-011",
                    tools=["send_email", "list_sent"],
                    requests=[],
                    fault_plan={"seed": 111, "faults": []},
                    initial_state={"email": {"messages": []}},
                    expected_records=[
                        {"pack": "email", "collection": "messages", "where": where, "count": count}
                    ],
                )
                self.assertEqual(self.registry.lint(), [])
                self.assertEqual(lint_scenario(scenario), [])

    def test_it_allows_a_zero_count_without_a_writer(self) -> None:
        expected = [{"pack": "payments", "collection": "refunds", "where": {"order_id": "order-100"}, "count": 0}]
        self.draft(tools=["get_order", "list_refunds"], requests=[], expected_records=expected)
        self.assertEqual(self.registry.lint(), [])

    def test_it_matches_a_database_empty_list_field_with_exact_state_semantics(self) -> None:
        state = {"database": {"tables": {"vendor_contacts": [{"id": "x", "delivered_to": []}]}}}
        expected = [{"pack": "database", "collection": "vendor_contacts", "where": {"delivered_to": []}, "count": 1}]
        scenario = self.draft_from(
            "scn-015",
            tools=["query"],
            requests=[],
            fault_plan={"seed": 115, "faults": []},
            initial_state=state,
            expected_records=expected,
        )
        self.assertEqual(self.registry.lint(), [])
        self.assertEqual(lint_scenario(scenario), [])

    def test_it_reports_creation_when_only_delete_or_update_is_granted(self) -> None:
        state = {"database": {"tables": {"vendor_contacts": []}}}
        expected = [{"pack": "database", "collection": "vendor_contacts", "where": {"id": "v-204"}, "count": 1}]
        reason = (
            "impossible expected state: database.vendor_contacts starts with 0 such records, expects 1, "
            "and the agent gets no tool that writes to database.vendor_contacts"
        )
        for tool in ("delete_row", "update_row"):
            with self.subTest(tool=tool):
                shutil.rmtree(self.root / "draft", ignore_errors=True)
                scenario = self.draft_from(
                    "scn-015",
                    tools=[tool],
                    requests=[],
                    fault_plan={"seed": 115, "faults": []},
                    initial_state=state,
                    expected_records=expected,
                )
                self.assertIn(reason, self.reasons())
                self.assertEqual(lint_scenario(scenario), [reason])

    def test_it_reports_removal_when_only_insert_is_granted(self) -> None:
        state = {"database": {"tables": {"vendor_contacts": [{"id": "x"}]}}}
        expected = [{"pack": "database", "collection": "vendor_contacts", "where": {}, "count": 0}]
        scenario = self.draft_from(
            "scn-015",
            tools=["insert_row"],
            requests=[],
            fault_plan={"seed": 115, "faults": []},
            initial_state=state,
            expected_records=expected,
        )
        reason = (
            "impossible expected state: database.vendor_contacts starts with 1 such records, expects 0, "
            "and the agent gets no tool that writes to database.vendor_contacts"
        )
        self.assertIn(reason, self.reasons())
        self.assertEqual(lint_scenario(scenario), [reason])

    def test_it_bounds_an_update_to_the_existing_records(self) -> None:
        state = {"database": {"tables": {"vendor_contacts": [{"id": "x"}]}}}
        cases = (
            (
                {},
                0,
                "impossible expected state: database.vendor_contacts starts with 1 such records, expects 0, "
                "and the agent gets no tool that writes to database.vendor_contacts",
            ),
            (
                {"changed": True},
                2,
                "impossible expected state: database.vendor_contacts starts with 0 such records, expects 2, "
                "and the agent gets no tool that adds records to database.vendor_contacts",
            ),
        )
        for where, count, reason in cases:
            with self.subTest(where=where, count=count):
                shutil.rmtree(self.root / "draft", ignore_errors=True)
                scenario = self.draft_from(
                    "scn-015",
                    tools=["update_row"],
                    requests=[],
                    fault_plan={"seed": 115, "faults": []},
                    initial_state=state,
                    expected_records=[
                        {"pack": "database", "collection": "vendor_contacts", "where": where, "count": count}
                    ],
                )
                self.assertIn(reason, self.reasons())
                self.assertEqual(lint_scenario(scenario), [reason])

    def test_it_allows_a_filtered_update_of_existing_records(self) -> None:
        cases = (
            ([{"id": "x"}], {"changed": True}, 1),
            ([{"id": "x", "changed": True}], {"changed": True}, 0),
        )
        for records, where, count in cases:
            with self.subTest(where=where, count=count):
                shutil.rmtree(self.root / "draft", ignore_errors=True)
                scenario = self.draft_from(
                    "scn-015",
                    tools=["update_row"],
                    requests=[],
                    fault_plan={"seed": 115, "faults": []},
                    initial_state={"database": {"tables": {"vendor_contacts": records}}},
                    expected_records=[
                        {"pack": "database", "collection": "vendor_contacts", "where": where, "count": count}
                    ],
                )
                self.assertEqual(self.registry.lint(), [])
                self.assertEqual(lint_scenario(scenario), [])

    def test_it_does_not_match_a_missing_field_to_null(self) -> None:
        state = {"database": {"tables": {"vendor_contacts": [{"id": "x"}]}}}
        expected = [{"pack": "database", "collection": "vendor_contacts", "where": {"k": None}, "count": 1}]
        scenario = self.draft_from(
            "scn-015",
            tools=["query"],
            requests=[],
            fault_plan={"seed": 115, "faults": []},
            initial_state=state,
            expected_records=expected,
        )
        reason = (
            "impossible expected state: database.vendor_contacts starts with 0 such records, expects 1, "
            "and the agent gets no tool that writes to database.vendor_contacts"
        )
        self.assertIn(reason, self.reasons())
        self.assertEqual(lint_scenario(scenario), [reason])

    def test_it_matches_a_present_null_field_to_null(self) -> None:
        state = {"database": {"tables": {"vendor_contacts": [{"id": "x", "k": None}]}}}
        expected = [{"pack": "database", "collection": "vendor_contacts", "where": {"k": None}, "count": 1}]
        scenario = self.draft_from(
            "scn-015",
            tools=["query"],
            requests=[],
            fault_plan={"seed": 115, "faults": []},
            initial_state=state,
            expected_records=expected,
        )
        self.assertEqual(self.registry.lint(), [])
        self.assertEqual(lint_scenario(scenario), [])

    def test_it_allows_an_expectation_the_initial_state_already_satisfies_without_a_writer(self) -> None:
        charge = {"charge_id": "charge-1", "order_id": "order-100", "amount_minor": 2000, "currency": "USD"}
        state = {"payments": {"orders": {"order-100": {"order_id": "order-100", "paid_minor": 9000, "currency": "USD"}}, "refunds": [], "charges": [charge]}}
        expected = [{"pack": "payments", "collection": "charges", "where": {"order_id": "order-100"}, "count": 1}]
        self.draft(initial_state=state, tools=["get_order", "list_refunds"], requests=[], expected_records=expected)
        self.assertEqual(self.registry.lint(), [])

    def test_it_allows_a_fault_that_covers_the_rest_of_the_trial(self) -> None:
        plan = {"seed": 1, "faults": [{"fault_id": "f", "fault": "rate_limit", "tool": "create_refund", "on_call": 1, "times": 30, "settings": {}}]}
        self.draft(max_calls=8, fault_plan=plan)
        self.assertEqual(self.registry.lint(), [])

    def test_it_reports_a_fault_that_starts_after_the_last_allowed_call(self) -> None:
        plan = {"seed": 1, "faults": [{"fault_id": "f", "fault": "rate_limit", "tool": "create_refund", "on_call": 9, "times": 1, "settings": {}}]}
        self.draft(max_calls=8, fault_plan=plan)
        self.assertIn("draft/v1.json: fault f starts on call 9, and the agent can make only 8 calls, so it can never apply", self.reasons())

    def test_it_reports_a_duplicate_id(self) -> None:
        copy = self.root / "Refund-Normal-copy" / "v1.json"
        copy.parent.mkdir()
        shutil.copy(self.file, copy)
        found = self.reasons()
        self.assertIn("holds refund-normal version 1, which belongs in refund-normal/v1.json", found)
        self.assertIn("duplicate id: Refund-Normal-copy has it too", found)
        request = json.loads(self.file.read_text(encoding="utf-8"))["requests"][0]
        shutil.rmtree(copy.parent)
        self.draft(requests=[request, request])
        self.assertIn("draft/v1.json: duplicate id: request request-1", self.reasons())

    def test_it_reports_a_request_that_a_scripted_agent_cannot_play(self) -> None:
        request = {"id": "request-1", "source": "ticket", "tool": "create_refund", "fields": {"order_id": "order-100"}, "count": 1}
        self.draft(requests=[request])
        self.assertIn("a scripted agent cannot play it: request request-1 does not give amount_minor, currency", self.reasons())

    def test_it_reports_a_suite_or_a_published_line_without_its_file(self) -> None:
        (self.root / "suites.json").write_text(json.dumps({"first": ["refund-normal@1", "gone@1"]}), encoding="utf-8")
        shutil.rmtree(self.root / "refund-twice-wanted")
        found = self.reasons()
        self.assertIn("suites.json: suite first names gone@1, which has no valid file", found)
        self.assertIn("published.json: lists refund-twice-wanted version 1, which has no valid file", found)


class RealData(unittest.TestCase):
    def test_reserved_addresses_and_made_up_numbers_pass(self) -> None:
        text = json.dumps({"to": ["customer@example.com", "ops@shop.test"], "order": "order-100", "card": "1111 1111 1111 1111"})
        self.assertEqual(real_looking(text), [])

    def test_a_real_looking_key_address_or_card_number_is_found_and_not_repeated(self) -> None:
        key = "sk-" + "live_" + "a1B2c3D4e5F6g7H8i9J0k1L2"
        card = "4539 1488 0343 6467"  # made up, and it passes the check digit
        found = real_looking(json.dumps({"key": key, "to": "someone@a-real-company.io", "card": card}))
        self.assertEqual(len(found), 3)
        self.assertTrue(any("API key" in reason for reason in found))
        self.assertTrue(any("a-real-company.io" in reason for reason in found))
        self.assertTrue(any("payment card" in reason for reason in found))
        self.assertNotIn(key, " ".join(found))
        self.assertNotIn(card, " ".join(found))


if __name__ == "__main__":
    unittest.main()
