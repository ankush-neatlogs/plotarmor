"""A person says what became of a write that nothing else can tell about."""

from __future__ import annotations

import time

from plotarmor.interfaces import ActionStore
from plotarmor.schema import ActionRecord, ActionState, ConfirmedBy, Settlement
from plotarmor.shield import rules


class CannotSettle(ValueError):
    """Nothing was changed. The message says why, and what to do."""


def settle(
    store: ActionStore,
    org_id: str,
    project_id: str,
    action_key: str,
    slot: int,
    *,
    happened: bool,
    person: str,
    reason: str,
    effect_id: str | None = None,
) -> ActionRecord:
    """Look in the target system first. If the write is there, the agent is told from now on that it is
    done. If it is not, the next call makes it, so say that only when you are sure.

    The decision is stored with the write, with the name and the reason. Only a write in doubt can be
    settled. The Shield records the action key and the slot in `shield_decision`.
    """
    if effect_id is not None and not happened:
        raise CannotSettle("A write that did not happen has no effect.")
    record = _find(store, org_id, project_id, action_key, slot)
    if record is None:
        raise CannotSettle("There is no such write.")
    if record.state not in rules.OPEN:
        raise CannotSettle(f"This write is {record.state}, and not in doubt.")
    try:
        stored = store.finish(
            record,
            ActionState.DONE if happened else ActionState.FAILED,
            0,
            effect_id=effect_id,
            confirmed_by=ConfirmedBy.PERSON if happened else None,
            settlement=Settlement(person, reason, happened, int(time.time() * 1000)),
        )
    except ValueError as exc:
        raise CannotSettle(str(exc)) from exc
    now = _find(store, org_id, project_id, action_key, slot)
    if stored and now is not None:
        return now
    if effect_id is not None and not rules.has_moved_on(now, record):
        raise CannotSettle(f"{effect_id} belongs to another write.")
    raise CannotSettle("A call has just taken up this write. Look at it again.")


def _find(store: ActionStore, org_id: str, project_id: str, action_key: str, slot: int) -> ActionRecord | None:
    slots = store.find(org_id, project_id, action_key)
    return next((record for record in slots if record.slot == slot), None)
