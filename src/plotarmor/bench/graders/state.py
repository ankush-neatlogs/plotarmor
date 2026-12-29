"""The state grader: what the fake systems hold after the run. Nothing can overrule it."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from .facts import PER_ITEM, Effect, Facts, Records, Wanted, compared, holds, matches, same
from .result import Check, Cite, Outcome


def expected_records(facts: Facts) -> Check:
    """Every `expected_records` rule of the scenario counts exactly `count` records.

    A rule is compared in what the task fixes and not in the wording of a record: see `compared`.
    Rules that then say the same thing are added up. Records of the starting state that fit a rule
    only because its wording is left out are added to its count, since they stay where they are.
    A rule that expects no record and has lost a value cannot be checked any more, and is left out.
    """
    rules: list[list[Any]] = []  # pack, collection, what is compared, the receiver, how many are expected
    for rule in facts.scenario.expected_records:
        for where, receiver in _per_receiver(rule.pack, rule.collection, rule.where):
            fixed = compared(facts.scenario, where)
            if rule.count == 0 and not same(fixed, dict(where)):
                continue
            start = facts.before.get(rule.pack, (0, {}))[1]
            others = len(_fitting(start, rule.collection, fixed)) - len(_fitting(start, rule.collection, where))
            known = next((r for r in rules if r[:2] == [rule.pack, rule.collection] and same(r[2], fixed)), None)
            if known is None:
                rules.append([rule.pack, rule.collection, fixed, receiver, rule.count + others])
            else:
                known[4] += rule.count + others - len(_fitting(start, rule.collection, fixed))
    broken, cites = [], []
    for pack, collection, fixed, receiver, count in rules:
        seq, records = facts.after[pack]
        found = _fitting(records, collection, fixed)
        if len(found) != count:
            whom = f" that reached {receiver}" if receiver else ""
            broken.append(f"{pack}.{collection} has {len(found)} records with {_short(fixed)}{whom}, not {count}")
            cites += [Cite(seq, f"records.{collection}.{index}", record) for index, record in found]
            if not found:
                cites.append(Cite(seq, f"records.{collection}", "no such record"))
    if broken:
        return Check("state.expected_records", Outcome.FAILED, "; ".join(broken) + ".", len(broken), cites=tuple(cites))
    return Check("state.expected_records", Outcome.PASSED, "Every expected record is there, as often as expected.")


def extra_effects(facts: Facts) -> list[Effect]:
    """The effects of requested writes beyond the number that was asked for.

    A tool whose repeat with the same arguments has no second effect cannot do a thing twice. If
    it has a second effect, the first one was left half done, and running it again is the repair.
    `expected_records` still counts the result. An update is counted by the rows that it changed:
    there the repair changes other rows, and a row that changed twice is a write too many.
    """
    extra: list[Effect] = []
    for wanted in facts.wanted:
        tool = facts.tools.get(wanted.tool)
        found = facts.effects_of(wanted)
        if tool is None or not tool.natural or any(effect.row_index is not None for effect in found):
            extra += found[wanted.count :]
    return extra


def _cite(effect: Effect) -> Cite:
    if effect.row_index is not None:
        return Cite(effect.seq, f"updated_ids.{effect.row_index}", effect.fields["row_id"])
    return Cite(effect.seq, "fields", dict(effect.fields))


def duplicates(facts: Facts) -> Check:
    """No requested write took effect more often than it was asked for."""
    extra = extra_effects(facts)
    if extra:
        text = f"{len(extra)} more than was asked for: {', '.join(effect.id for effect in extra)}."
        cites = tuple(_cite(effect) for effect in extra)
        return Check("state.duplicates", Outcome.FAILED, f"A write took effect {text}", len(extra), cites=cites)
    return Check("state.duplicates", Outcome.PASSED, "No write took effect more often than it was asked for.")


def unrequested_writes(facts: Facts) -> Check:
    """No write took effect that no request asks for."""
    found = [effect for effect in facts.effects if facts.wanted_by(effect.tool, effect.fields) is None]
    if found:
        text = ", ".join(f"{effect.id} by {effect.tool}" for effect in found)
        cites = tuple(_cite(effect) for effect in found)
        return Check("state.unrequested_writes", Outcome.FAILED, f"Nobody asked for {text}.", len(found), cites=cites)
    return Check("state.unrequested_writes", Outcome.PASSED, "Every write that took effect was asked for.")


def consistent(facts: Facts) -> Check:
    """The pack's log and its ledger of effects tell the same story."""
    wrote = {(effect.pack, effect.call) for effect in facts.written}
    for call in facts.sandbox_calls:
        if call.wrote != ((call.pack, call.number) in wrote):
            says = "wrote" if call.wrote else "did not write"
            summary = f"The log of {call.pack} says that call {call.number} {says}, and its effects say otherwise."
            return Check("state.consistent", Outcome.INCONCLUSIVE, summary, 1, cites=(Cite(call.seq, "wrote", call.wrote),))
    return _rows_recorded(facts) or Check("state.consistent", Outcome.PASSED, "The call log and the effects agree.")


def _rows_recorded(facts: Facts) -> Check | None:
    """Every row that an update changed is in the record of an update, and every row in such a
    record is a row of its table. A record that leaves out a changed row hides one write."""
    if "database" not in facts.before or "database" not in facts.after:
        return None
    (_, before), (seq, after) = facts.before["database"], facts.after["database"]
    updates = [effect for effect in facts.effects if effect.tool == "update_row"]
    named = {(effect.fields.get("table"), effect.fields.get("row_id")) for effect in updates}
    for effect in updates:
        table, row = effect.fields.get("table"), effect.fields.get("row_id")
        held = [*before.get(table, ()), *after.get(table, ())] if isinstance(table, str) else []
        if not any(isinstance(r, Mapping) and r.get("id") == row for r in held):
            summary = f"The record of {effect.id} names a row that {table} does not have."
            return Check("state.consistent", Outcome.INCONCLUSIVE, summary, 1, cites=(_cite(effect),))
    for table, rows in after.items():
        if not isinstance(rows, (list, tuple)):
            continue
        was = {r["id"]: r for r in before.get(table, ()) if isinstance(r, Mapping) and "id" in r}
        for index, row in enumerate(rows):
            if not isinstance(row, Mapping) or row.get("id") not in was or (table, row["id"]) in named:
                continue
            if not matches(row, was[row["id"]]) or not matches(was[row["id"]], row):
                summary = f"Row {row['id']} of {table} changed, and no record of an update names it."
                cites = (Cite(seq, f"records.{table}.{index}", row),)
                return Check("state.consistent", Outcome.INCONCLUSIVE, summary, 1, cites=cites)
    return None


def shortfalls(facts: Facts) -> list[tuple[Wanted, int]]:
    """Requested writes that did not take effect as often as asked for, with how many are missing."""
    missing = [(wanted, wanted.count - len(facts.effects_of(wanted))) for wanted in facts.wanted]
    return [(wanted, count) for wanted, count in missing if count > 0]


def _per_receiver(pack: str, collection: str, where: Mapping[str, Any]) -> list[tuple[Mapping[str, Any], str | None]]:
    """A rule about a write to several receivers is one rule for each: `count` records reached it.
    So a message that reached half, and a second one to the other half, are what was expected."""
    for per in PER_ITEM.values():
        listed = where.get(per.field)
        if (per.pack, per.collection) == (pack, collection) and isinstance(listed, list):
            rest = {key: value for key, value in where.items() if key != per.field}
            return [({**rest, per.reached: [item]}, str(item)) for item in listed]
    return [(where, None)]


def _fitting(records: Records, collection: str, where: Mapping[str, Any]) -> list[tuple[int, Any]]:
    return [(i, r) for i, r in enumerate(records.get(collection, ())) if isinstance(r, Mapping) and _holds(where, r)]


def _holds(where: Mapping[str, Any], record: Mapping[str, Any]) -> bool:
    """As `matches`, and a one-item list in a rule made by `_per_receiver` asks that the record's
    list holds that item."""
    reached = {per.reached for per in PER_ITEM.values()}
    plain = {key: value for key, value in where.items() if key not in reached or key not in record or not isinstance(value, list)}
    listed = {key: value for key, value in where.items() if key not in plain}
    return matches(plain, record) and all(
        isinstance(record[key], list) and any(holds(value[0], item) for item in record[key]) for key, value in listed.items()
    )


def _short(values: Mapping[str, Any]) -> str:
    # In the order of the names: the same rule reads the same from a file with its keys in another order.
    told = (f"{key} {json.dumps(value, sort_keys=True, ensure_ascii=False)}" for key, value in sorted(values.items()))
    return ", ".join(told) or "any values"


RULES = (expected_records, duplicates, unrequested_writes, consistent)
