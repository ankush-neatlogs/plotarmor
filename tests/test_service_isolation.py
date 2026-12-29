"""One tenant cannot read or change what another one has: over HTTP with the wrong key, and in SQL as the
role of the service with the wrong project named.

Each level is tested with the other one taken away, so neither hides a hole in the other. And each probe
is shown to work: it finds the leak when its own protection is taken out.
"""

from __future__ import annotations

import time
import unittest
from unittest import mock

import psycopg

from plotarmor.client import HttpActionStore
from plotarmor.schema import ActionState, ConfirmedBy
from tests.action_store import NOW, action, attempt
from tests.service_support import ServiceCase

OURS, THEIRS = ("org-1", "project-1"), ("org-2", "project-1")
SAME_ORG = ("org-1", "project-2")
TABLES = ("api_keys", "audit_events", "certificate_keys", "events", "action_slots", "records", "run_ingest")
OPEN_POLICIES = "".join(
    f"DROP POLICY tenant ON plotarmor.{table}; CREATE POLICY tenant ON plotarmor.{table} USING (true); "
    for table in TABLES
)


class IsolationTest(ServiceCase):
    def setUp(self) -> None:
        super().setUp()
        with mock.patch("plotarmor.service.runs._now_ms", lambda _: int(time.time() * 1000) + 120_000):
            self.run_id = self.refund_run(*OURS)  # with a final passport, a result and a receipt
            self.assertTrue(self.call("GET", f"/v1/runs/{self.run_id}/passport", self.key(*OURS))[1]["final"])
        with psycopg.connect(self.admin_url) as connection:
            connection.execute(
                "INSERT INTO plotarmor.certificate_keys (org_id, project_id, key_id, public_key) "
                "VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING",
                (*OURS, "certificate-key", "synthetic"),
            )
        store = HttpActionStore(self.client(*OURS))
        self.record = store.claim(action(), attempt(), NOW).record

    def open_policies(self) -> None:
        """Take row-level security out of the way: every row is everybody's."""
        with psycopg.connect(self.admin_url) as connection:
            connection.execute(OPEN_POLICIES)
        self.addCleanup(self.close_policies)

    def close_policies(self) -> None:
        mine = "plotarmor.is_mine(org_id, project_id)"
        with psycopg.connect(self.admin_url) as connection:
            for table in TABLES:
                connection.execute(
                    f"DROP POLICY tenant ON plotarmor.{table}; "
                    f"CREATE POLICY tenant ON plotarmor.{table} USING ({mine}) WITH CHECK ({mine})"
                )

    # --- Over HTTP, with the key of another project ---

    def over_http(self, scope: tuple[str, str]) -> list[str]:
        """What a key of `scope` learns or changes of the run and the write of OURS."""
        key, run, leaks = self.key(*scope), self.run_id, []
        nothing = self.call("GET", "/v1/runs/no-such-run/passport", key)
        for part in ("passport", "result", "events"):
            answer = self.call("GET", f"/v1/runs/{run}/{part}", key)
            if answer != nothing:  # the same answer as for a run that does not exist
                leaks.append(f"reads the {part} of the run: {answer[0]}")
        lists = (
            "/v1/passports",
            f"/v1/passports?run_id={run}",
            f"/v1/action-receipts?run_id={run}",
            f"/v1/runs/{run}/receipts",
        )
        for path in lists:
            status, page = self.call("GET", path, key)
            if status != 200 or page["records"]:
                leaks.append(f"lists records at {path}")
        found = self.call("POST", "/v1/actions:find", key, {"action_key": self.record.action_key})
        if found != (200, {"records": []}):
            leaks.append("finds the slots of the action")
        # A request that names the other project in its body acts for the project of the key, or not at all.
        record, again = self.record.to_dict(), attempt("call-2").to_dict()
        writes = {
            "claim": {"action": action().to_dict(), "attempt": again, "now_ms": NOW},
            "retry": {"record": record, "attempt": again, "now_ms": NOW},
            "finish": {"record": record, "state": "failed", "now_ms": NOW},
        }
        for name, body in writes.items():
            status, _ = self.call("POST", f"/v1/actions:{name}", key, body)
            if status != 403:
                leaks.append(f"may {name} an action of the other project: {status}")
        events = self.call("GET", f"/v1/runs/{run}/events", self.key(*OURS))[1]["records"]
        status, _ = self.call("POST", f"/v1/runs/{run}/events", key, {"events": events[:1]})
        if status < 400:
            leaks.append(f"may add events to the run: {status}")
        return leaks

    def unchanged(self) -> None:
        store = HttpActionStore(self.client(*OURS))
        self.assertEqual(list(store.find(*OURS, self.record.action_key)), [self.record])
        events = self.call("GET", f"/v1/runs/{self.run_id}/events?limit=200", self.key(*OURS))[1]["records"]
        self.assertEqual([event["seq"] for event in events], list(range(1, len(events) + 1)))

    def test_another_key_finds_nothing_and_changes_nothing(self) -> None:
        for scope in (THEIRS, SAME_ORG):
            self.assertEqual(self.over_http(scope), [], scope)
        self.unchanged()

    def test_misplaced_rows_never_speak_for_the_project_of_the_key(self) -> None:
        with psycopg.connect(self.admin_url) as connection:
            connection.execute(
                "UPDATE plotarmor.records SET org_id = %s, project_id = %s WHERE org_id = %s AND project_id = %s",
                (*THEIRS, *OURS),
            )
            connection.execute(
                "UPDATE plotarmor.events SET project_id = %s WHERE org_id = %s AND project_id = %s",
                (SAME_ORG[1], *OURS),
            )
        for path in ("passport", "result"):
            status, body = self.call("GET", f"/v1/runs/{self.run_id}/{path}", self.key(*THEIRS))
            self.assertEqual((status, body["error"]["code"]), (503, "store_failed"))
            self.assertNotIn(OURS[0], str(body))
        for path in ("/v1/passports", "/v1/action-receipts"):
            self.assertEqual(self.call("GET", path, self.key(*THEIRS))[0], 503)
        self.assertEqual(self.call("GET", f"/v1/runs/{self.run_id}/events", self.key(*SAME_ORG))[0], 503)

    def test_the_probe_over_http_sees_what_the_owner_sees(self) -> None:
        """The known good case of the probe: with the right key, all of it is there."""
        leaks = self.over_http(OURS)
        self.assertEqual(len([leak for leak in leaks if leak.startswith("reads the")]), 3, leaks)
        self.assertEqual(len([leak for leak in leaks if leak.startswith("lists")]), 3, leaks)
        self.assertIn("finds the slots of the action", leaks)

    def test_the_checks_of_the_service_hold_without_row_level_security(self) -> None:
        self.open_policies()
        for scope in (THEIRS, SAME_ORG):
            self.assertEqual(self.over_http(scope), [], scope)
        self.unchanged()

    def test_without_the_scope_check_another_key_reaches_the_action(self) -> None:
        """The known bad case: the service takes the project from the body, as it must never do."""
        with mock.patch("plotarmor.service.app.own", lambda who, record: None):
            leaks = self.over_http(THEIRS)
        # The events are still refused, by the store: it takes only events of the project it is asked for.
        self.assertEqual(
            leaks, [f"may {name} an action of the other project: 200" for name in ("claim", "retry", "finish")]
        )

    def test_a_request_cannot_name_its_project(self) -> None:
        """Whatever a request says about its project, in a header, the address or the body, the key decides."""
        key, path = self.key(*THEIRS), f"/v1/runs/{self.run_id}/passport"
        nothing = self.call("GET", "/v1/runs/no-such-run/passport", key)
        hints = {"X-Org-Id": OURS[0], "X-Project-Id": OURS[1], "X-Plotarmor-Organization": OURS[0]}
        self.assertEqual(self.call("GET", path, key, **hints), nothing)
        self.assertEqual(self.call("GET", f"{path}?org_id={OURS[0]}&project_id={OURS[1]}", key), nothing)
        status, page = self.call("GET", f"/v1/passports?org_id={OURS[0]}&project_id={OURS[1]}", key)
        self.assertEqual((status, page["records"]), (200, []))

    # --- In SQL, as the role of the service ---

    def in_sql(self, scope: tuple[str, str] | None) -> list[str]:
        """What the role of the service reaches of other projects with queries that have no WHERE of
        their own, after it has named `scope`, or no project at all."""
        leaks = []
        with psycopg.connect(self.service_url, autocommit=True) as connection:
            for table in TABLES:
                with connection.transaction(force_rollback=True):
                    if scope is not None:
                        connection.execute(
                            "SELECT set_config('plotarmor.org_id', %s, true), "
                            "set_config('plotarmor.project_id', %s, true)",
                            scope,
                        )
                    mine = scope or ("", "")
                    other = "(org_id, project_id) IS DISTINCT FROM (%s, %s)"
                    seen = connection.execute(f"SELECT count(*) FROM plotarmor.{table} WHERE {other}", mine)
                    if (seen.fetchone() or [0])[0]:
                        leaks.append(f"reads {table}")
                    if table == "audit_events":
                        changed = 0
                    else:
                        changed = connection.execute(f"UPDATE plotarmor.{table} SET org_id = org_id WHERE {other}", mine).rowcount
                    if changed:
                        leaks.append(f"changes {table}")
                    if table not in ("api_keys", "audit_events", "certificate_keys", "run_ingest"):  # the role may not delete a key, audit record or boundary
                        if connection.execute(f"DELETE FROM plotarmor.{table} WHERE {other}", mine).rowcount:
                            leaks.append(f"deletes from {table}")
            for table, columns, values in _ROWS:
                try:
                    with connection.transaction(force_rollback=True):
                        if scope is not None:
                            connection.execute(
                                "SELECT set_config('plotarmor.org_id', %s, true), "
                                "set_config('plotarmor.project_id', %s, true)",
                                scope,
                            )
                        connection.execute(f"INSERT INTO plotarmor.{table} ({columns}) VALUES ({values})")
                    leaks.append(f"writes into {table}")
                except psycopg.errors.InsufficientPrivilege:
                    pass  # new row violates row-level security policy
        return leaks

    def test_the_role_of_the_service_reaches_only_the_project_that_it_named(self) -> None:
        self.key(*THEIRS)
        for scope in (THEIRS, SAME_ORG, ("", ""), None):
            self.assertEqual(self.in_sql(scope), [], scope)
        self.unchanged()

    def test_without_the_policy_the_same_queries_reach_everything(self) -> None:
        """The known bad case: the probe finds every table once the policies are taken out."""
        self.open_policies()
        leaks = self.in_sql(THEIRS)
        for table in TABLES:
            self.assertIn(f"reads {table}", leaks)
            if table != "audit_events":
                self.assertIn(f"changes {table}", leaks)
            self.assertIn(f"writes into {table}", leaks)
        self.close_policies()
        self.assertEqual(self.in_sql(THEIRS), [])

    def test_the_hash_of_a_key_shows_one_row_and_nothing_else(self) -> None:
        self.key(*THEIRS)
        with psycopg.connect(self.service_url) as connection:
            hashes = "SELECT key_sha256 FROM plotarmor.api_keys"
            self.assertEqual(connection.execute(hashes).fetchall(), [])
            with psycopg.connect(self.admin_url) as admin:
                (one,) = admin.execute(f"{hashes} WHERE org_id = 'org-2'").fetchone() or [""]
            connection.execute("SELECT set_config('plotarmor.key_sha256', %s, true)", (one,))
            self.assertEqual(connection.execute(hashes).fetchall(), [(one,)])
            # It can be read with the hash, and not changed: a key cannot make itself an admin.
            self.assertEqual(connection.execute("UPDATE plotarmor.api_keys SET scopes = '{admin}'").rowcount, 0)
            self.assertEqual(connection.execute("SELECT count(*) FROM plotarmor.records").fetchone(), (0,))

    def test_a_done_write_of_one_project_does_not_answer_another(self) -> None:
        """The same order, tool and work in two projects are two actions."""
        ours, theirs = HttpActionStore(self.client(*OURS)), HttpActionStore(self.client(*THEIRS))
        self.assertTrue(
            ours.finish(self.record, ActionState.DONE, NOW, effect_id="refund-1", confirmed_by=ConfirmedBy.RESPONSE)
        )
        claim = theirs.claim(action(org_id="org-2"), attempt("call-2"), NOW)
        self.assertEqual((claim.outcome.value, claim.record.slot, claim.others), ("run", 1, ()))


_ROWS: tuple[tuple[str, str, str], ...] = (
    (
        "api_keys",
        "org_id, project_id, key_id, key_sha256, scopes",
        f"'org-1', 'project-1', 'k', '{'a' * 64}', '{{admin}}'",
    ),
    (
        "audit_events",
        "org_id, project_id, actor_key_id, action, subject_kind, subject_id, reason",
        "'org-1', 'project-1', 'k', 'test', 'test', 'test', 'test'",
    ),
    (
        "certificate_keys",
        "org_id, project_id, key_id, public_key",
        "'org-1', 'project-1', 'k', 'not-a-key'",
    ),
    (
        "events",
        "org_id, project_id, run_id, seq, sha256, event",
        "'org-1', 'project-1', 'run-x', 1, 'x', '{}'",
    ),
    (
        "action_slots",
        "org_id, project_id, action_key, slot, target_key, state, record, tool, settles_at_ms",
        "'org-1', 'project-1', 'a', 1, 't', 'done', '{}', 'refund', 1",
    ),
    (
        "records",
        "org_id, project_id, kind, record_id, sha256, fields, record",
        "'org-1', 'project-1', 'Passport', 'run-x', 'x', '{}', '{}'",
    ),
    (
        "run_ingest",
        "org_id, project_id, run_id, complete",
        "'org-1', 'project-1', 'run-x', true",
    ),
)

if __name__ == "__main__":
    unittest.main()
