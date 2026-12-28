"""The event store and the record store in Postgres, through the interfaces that the other lanes use."""

from __future__ import annotations

import unittest
from dataclasses import replace

import psycopg

from plotarmor.contract import ContractError
from plotarmor.interfaces import Conflict
from plotarmor.passport import open_passport
from plotarmor.schema import AgentVersion, Event, Mode, Passport, Plane, PriceTable, RunContext, RunStarted
from plotarmor.storage import PostgresEventStore, PostgresRecordStore
from plotarmor.storage.records import fields_of, record_id
from tests.certificate_support import good_run
from tests.postgres_support import PostgresCase

ORG, PROJECT = "org-1", "project-1"


def started(run_id: str, org: str = ORG, agent: str = "agent", plane: Plane = Plane.BUILD) -> Event:
    context = RunContext(org, PROJECT, run_id, AgentVersion(agent, "1"), plane, Mode.OBSERVE)
    return Event(org, PROJECT, run_id, 1, 1_000, RunStarted(context, ()))


class StoreCase(PostgresCase):
    def setUp(self) -> None:
        with psycopg.connect(self.admin_url) as connection:
            connection.execute("TRUNCATE plotarmor.events, plotarmor.records")
        self.pool = self.database()
        self.events, self.records = PostgresEventStore(self.pool), PostgresRecordStore(self.pool)


class EventStoreTest(StoreCase):
    def test_events_come_back_as_they_were_stored_and_in_order(self) -> None:
        run = good_run()
        for event in reversed(run):
            self.events.append(event)
        scope = (run[0].org_id, run[0].project_id, run[0].run_id)
        self.assertEqual(list(self.events.read(*scope)), run)
        self.assertEqual(list(self.events.read(*scope, after_seq=3)), run[3:])
        self.assertEqual(list(self.events.read(*scope, limit=2)), run[:2])
        self.assertEqual(list(self.events.read("org-other", *scope[1:])), [])
        with self.assertRaisesRegex(ContractError, "already has event 2"):
            self.events.append(run[1])

    def test_text_that_a_database_could_change_is_kept_exactly(self) -> None:
        strange = started("run-\u00e9\U0001f600 \\u0000 '\"; DROP TABLE plotarmor.events; --")
        self.events.append(strange)
        self.assertEqual(list(self.events.read(ORG, PROJECT, strange.run_id)), [strange])

    def test_a_batch_is_stored_whole_or_not_at_all(self) -> None:
        run = good_run()
        scope = (run[0].org_id, run[0].project_id, run[0].run_id)
        self.assertEqual(self.events.add(*scope, run[:2]), 2)
        self.assertEqual(self.events.add(*scope, run[:4]), 2)
        self.assertEqual(self.events.add(*scope, []), 0)
        other = replace(run[5], seq=3)
        with self.assertRaisesRegex(Conflict, "already has another event 3"):
            self.events.add(*scope, [*run[4:], other])
        self.assertEqual(len(self.events.read(*scope)), 4)
        with self.assertRaisesRegex(ContractError, "belongs to another run or project"):
            self.events.add(scope[0], scope[1], "run-other", run[4:])


class RecordStoreTest(StoreCase):
    def test_a_record_is_stored_once_and_another_one_under_its_id_is_a_conflict(self) -> None:
        table = PriceTable("1", {}, {"create_refund": 5})
        for _ in range(2):
            self.records.put(ORG, PROJECT, table)
        self.assertEqual(self.records.get(ORG, PROJECT, PriceTable, table.digest()), table)
        self.assertIsNone(self.records.get(ORG, PROJECT, PriceTable, "0" * 64))
        self.assertIsNone(self.records.get("org-other", PROJECT, PriceTable, table.digest()))
        self.assertIsNone(self.records.get(ORG, PROJECT, Passport, table.digest()))
        self.assertEqual(len(self.records.list(ORG, PROJECT, PriceTable).records), 1)

    def test_an_open_passport_is_replaced_once_by_its_final_form(self) -> None:
        opened = open_passport(started("run-1"))
        final = replace(_final(opened), last_seq=7)
        self.records.put(ORG, PROJECT, opened)
        self.records.put(ORG, PROJECT, opened)
        with self.assertRaises(Conflict):
            self.records.put(ORG, PROJECT, replace(opened, last_seq=2))
        self.records.put(ORG, PROJECT, final)
        self.assertEqual(self.records.get(ORG, PROJECT, Passport, "run-1"), final)
        for other in (opened, replace(final, last_seq=8)):
            with self.assertRaises(Conflict):
                self.records.put(ORG, PROJECT, other)
        self.assertEqual(self.records.list(ORG, PROJECT, Passport).records, (final,))

    def test_a_record_is_stored_for_its_owner_only(self) -> None:
        with self.assertRaisesRegex(ContractError, "belongs to another organization or project"):
            self.records.put("org-other", PROJECT, open_passport(started("run-1")))
        self.assertEqual(self.records.list("org-other", PROJECT, Passport).records, ())

    def test_lists_are_newest_first_in_pages_and_by_exact_values(self) -> None:
        runs = [f"run-{number}" for number in range(7)]
        for number, run_id in enumerate(runs):
            agent, plane = ("mail" if number % 3 == 0 else "refund"), (Plane.BUILD if number < 4 else Plane.PRODUCTION)
            self.records.put(ORG, PROJECT, open_passport(started(run_id, agent=agent, plane=plane)))
        self.records.put("org-2", PROJECT, open_passport(started("run-theirs", org="org-2")))
        seen, cursor = [], None
        for size in (3, 3, 1):
            page = self.records.list(ORG, PROJECT, Passport, cursor=cursor, limit=3)
            self.assertEqual(len(page.records), size)
            seen += [passport.run_id for passport in page.records]
            cursor = page.next_cursor
        self.assertEqual((seen, cursor), (runs[::-1], None))

        def listed(**where: str) -> list[str]:
            return [p.run_id for p in self.records.list(ORG, PROJECT, Passport, where=where).records]

        self.assertEqual(listed(**{"agent.name": "mail"}), ["run-6", "run-3", "run-0"])
        self.assertEqual(listed(**{"agent.name": "mail", "plane": "production"}), ["run-6"])
        self.assertEqual(listed(run_id="run-2"), ["run-2"])
        self.assertEqual(listed(final="false", last_seq="1"), runs[::-1])
        self.assertEqual(listed(final="true"), [])
        self.assertEqual(listed(run_id="run-theirs"), [])
        self.assertEqual(listed(**{"agent.name": "mail' OR '1'='1"}), [])
        self.assertEqual(len(self.records.list(ORG, PROJECT, Passport, limit=100_000).records), 7)
        for bad in ({"limit": 0}, {"cursor": "nonsense"}, {"cursor": "YWZ0ZXItMw"}):
            with self.assertRaises(ContractError):
                self.records.list(ORG, PROJECT, Passport, **bad)  # type: ignore[arg-type]

    def test_what_a_list_is_filtered_by(self) -> None:
        opened = open_passport(started("run-1"))
        fields = fields_of(opened)
        self.assertEqual(fields["agent.name"], "agent")
        self.assertEqual((fields["final"], fields["plane"], fields["last_seq"]), ("false", "build", "1"))
        self.assertNotIn("sections", fields)
        self.assertEqual(record_id(opened), "run-1")


def _final(opened: Passport) -> Passport:
    from plotarmor.passport import finalize

    return finalize([started(opened.run_id)], opened.run_id)


if __name__ == "__main__":
    unittest.main()
