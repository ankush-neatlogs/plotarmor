"""The ActionStore of the service, so that agents on many machines share one memory of their writes."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from plotarmor.client.http import Client
from plotarmor.schema import (
    AcceptedJob,
    ActionRecord,
    ActionState,
    Attempt,
    Claim,
    ConfirmedBy,
    ExternalAction,
    Payload,
    Settlement,
)


class HttpActionStore:
    """Every method is one call to the service, which decides in one step on the clock of its
    database. A call that gets no answer within the timeout of the client raises `ServiceError`. The
    Shield then does what the tool declares in `on_shield_failure`: it refuses the write, or lets it
    through.

    The stored result of a write comes back to this store, for the agent that repeats the write. So
    the key of an agent, with the scope `ingest`, is as secret as the results of its tools.
    """

    def __init__(self, client: Client) -> None:
        self._client = client

    def now_ms(self) -> int:
        return int(self._client.get("/v1/actions:now")["now_ms"])

    def claim(self, action: ExternalAction, attempt: Attempt, now_ms: int) -> Claim:
        body = {"action": action.to_dict(), "attempt": attempt.to_dict(), "now_ms": now_ms}
        return Claim.from_dict(self._client.post("/v1/actions:claim", body))

    def claim_batch(
        self, actions: Sequence[ExternalAction], attempts: Sequence[Attempt], now_ms: int
    ) -> tuple[Claim, ...]:
        body = {
            "actions": [action.to_dict() for action in actions],
            "attempts": [attempt.to_dict() for attempt in attempts],
            "now_ms": now_ms,
        }
        return tuple(Claim.from_dict(item) for item in self._client.post("/v1/actions:claim-batch", body)["claims"])

    def retry(self, record: ActionRecord, attempt: Attempt, now_ms: int) -> ActionRecord | None:
        body = {"record": record.to_dict(), "attempt": attempt.to_dict(), "now_ms": now_ms}
        again = self._client.post("/v1/actions:retry", body)["record"]
        return None if again is None else ActionRecord.from_dict(again)

    def finish(
        self,
        record: ActionRecord,
        state: ActionState,
        now_ms: int,
        *,
        settles_at_ms: int | None = None,
        effect_id: str | None = None,
        extra_effect_ids: tuple[str, ...] = (),
        result: Payload | None = None,
        confirmed_by: ConfirmedBy | None = None,
        settlement: Settlement | None = None,
        job: AcceptedJob | None = None,
    ) -> bool:
        body: dict[str, Any] = {
            "record": record.to_dict(),
            "state": str(state),
            "now_ms": now_ms,
            "settles_at_ms": settles_at_ms,
            "effect_id": effect_id,
            "extra_effect_ids": list(extra_effect_ids),
            "result": None if result is None else result.to_dict(),
            "confirmed_by": None if confirmed_by is None else str(confirmed_by),
            "settlement": None if settlement is None else settlement.to_dict(),
            "job": None if job is None else job.to_dict(),
        }
        # An older service refuses a field that it does not know. So it is sent only if it says something.
        body = {name: value for name, value in body.items() if value not in (None, [])}
        return bool(self._client.post("/v1/actions:finish", body)["finished"])

    def find(self, org_id: str, project_id: str, action_key: str) -> Sequence[ActionRecord]:
        """The key of the client says whose slots these are. For another project there are none."""
        if (org_id, project_id) != (self._client.org_id, self._client.project_id):
            return ()
        found = self._client.post("/v1/actions:find", {"action_key": action_key})["records"]
        return tuple(ActionRecord.from_dict(record) for record in found)
