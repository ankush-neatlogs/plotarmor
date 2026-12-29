"""The action store over HTTP: the conformance tests through the service, each project with its own key."""

from __future__ import annotations

import unittest
from collections.abc import Sequence
from typing import Any

from plotarmor.client import HttpActionStore
from plotarmor.interfaces import ActionStore
from plotarmor.schema import ActionRecord, Attempt, Claim, ExternalAction
from tests.action_store import ActionStoreConformance
from tests.service_support import ServiceCase


class EachWithItsKey:
    """An ActionStore for many projects. Each one calls the service with its own key, as its agents do."""

    def __init__(self, case: ServiceCase) -> None:
        self._case = case
        self._stores: dict[tuple[str, str], HttpActionStore] = {}

    def of(self, org_id: str, project_id: str) -> HttpActionStore:
        place = (org_id, project_id)
        if place not in self._stores:
            self._stores[place] = HttpActionStore(self._case.client(*place, timeout=10))
        return self._stores[place]

    def claim(self, action: ExternalAction, attempt: Attempt, now_ms: int) -> Claim:
        return self.of(action.org_id, action.project_id).claim(action, attempt, now_ms)

    def retry(self, record: ActionRecord, attempt: Attempt, now_ms: int) -> ActionRecord | None:
        return self.of(record.org_id, record.project_id).retry(record, attempt, now_ms)

    def finish(self, record: ActionRecord, *args: Any, **ending: Any) -> bool:
        return self.of(record.org_id, record.project_id).finish(record, *args, **ending)

    def find(self, org_id: str, project_id: str, action_key: str) -> Sequence[ActionRecord]:
        return self.of(org_id, project_id).find(org_id, project_id, action_key)


class HttpActionStoreTest(ActionStoreConformance, ServiceCase):
    def setUp(self) -> None:
        ServiceCase.setUp(self)
        self.each = EachWithItsKey(self)
        self.store = self.open()

    def open(self) -> ActionStore:
        return self.each


if __name__ == "__main__":
    unittest.main()
