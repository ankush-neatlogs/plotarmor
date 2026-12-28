"""Offline comparison of provider usage evidence with a persisted reserve and settle ledger.

The comparison uses list prices only. It does not contact a provider, prove a provider
invoice, change a ledger, release a hold, or permit spending.
"""

from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, localcontext
from fractions import Fraction
from pathlib import Path
from typing import Any, Sequence

PROVIDER_FIELDS = frozenset({"id", "reservation", "model", "input_tokens", "output_tokens"})
SCOPE = "offline list-price reconciliation; not a provider invoice; not permission to spend"


class _Invalid(ValueError):
    pass


def _reject_constant(token: str) -> Any:
    raise _Invalid(f"non-finite JSON number {token!r}")


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    record: dict[str, Any] = {}
    for key, value in pairs:
        if key in record:
            raise _Invalid("duplicate JSON key")
        record[key] = value
    return record


def _safe_text(text: str) -> str:
    return text.encode("utf-8", "backslashreplace").decode("utf-8")


def _validate_strings(value: Any) -> None:
    stack: list[Any] = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            try:
                item.encode("utf-8")
            except UnicodeEncodeError:
                raise _Invalid("record contains an invalid Unicode string") from None
        elif isinstance(item, dict):
            for key, child in item.items():
                try:
                    key.encode("utf-8")
                except UnicodeEncodeError:
                    raise _Invalid("record contains an invalid Unicode string") from None
                stack.append(child)
        elif isinstance(item, list):
            stack.extend(item)


def _lines(path: Path) -> list[str]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise _Invalid(str(exc)) from None
    if text and not text.endswith("\n"):
        raise _Invalid("file does not end with a newline")
    return text[:-1].split("\n") if text else []


def _record(line: str) -> dict[str, Any]:
    try:
        value = json.loads(line, parse_constant=_reject_constant, object_pairs_hook=_unique_object)
    except _Invalid:
        raise
    except RecursionError:
        raise _Invalid("JSON nesting is too deep") from None
    except ValueError as exc:
        raise _Invalid(_safe_text(str(exc))) from None
    if not isinstance(value, dict):
        raise _Invalid("record must be a JSON object")
    _validate_strings(value)
    return value


def _amount(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _Invalid(f"{name} must be a finite non-negative number")
    try:
        number = float(value)
    except OverflowError:
        raise _Invalid(f"{name} must be a finite non-negative number") from None
    if not math.isfinite(number) or number < 0:
        raise _Invalid(f"{name} must be a finite non-negative number")
    return number


def _count(value: Any, name: str, *, positive: bool = False) -> int:
    minimum = 1 if positive else 0
    if type(value) is not int or value < minimum:
        kind = "positive" if positive else "non-negative"
        raise _Invalid(f"{name} must be a {kind} integer")
    return value


def _identifier(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise _Invalid(f"{name} must be a non-empty string without surrounding spaces")
    return value


def _fraction(amount: float) -> Fraction:
    return Fraction(str(amount))


def _cost(inputs: int, outputs: int, price_in: float, price_out: float) -> float:
    exact = (inputs * Fraction(str(price_in)) + outputs * Fraction(str(price_out))) / 1_000_000
    try:
        amount = float(exact)
    except OverflowError:
        raise _Invalid("cost is outside the finite numeric range") from None
    if not math.isfinite(amount):
        raise _Invalid("cost is outside the finite numeric range")
    if Fraction(str(amount)) < exact:
        amount = math.nextafter(amount, math.inf)
        if not math.isfinite(amount):
            raise _Invalid("cost is outside the finite numeric range")
    return amount


def _money(value: Fraction) -> str:
    with localcontext() as context:
        context.prec = 1000
        amount = Decimal(value.numerator) / Decimal(value.denominator)
        if value == 0:
            return "0.000000000000"
        for places in range(12, 400):
            rounded = amount.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
            if rounded != 0:
                return format(rounded, "f")
        return format(amount, "f")


@dataclass(frozen=True)
class Budget:
    model: str
    cap: float
    price_in: float
    price_out: float
    max_output: int

    def key(self) -> tuple[Any, ...]:
        return (
            self.model,
            _fraction(self.cap),
            _fraction(self.price_in),
            _fraction(self.price_out),
            self.max_output,
        )


@dataclass(frozen=True)
class Reserve:
    line: int
    reservation: str
    usd: Fraction
    request_bytes: int
    budget: Budget


@dataclass(frozen=True)
class Settle:
    line: int
    reservation: str
    usd: Fraction
    known: bool
    input_tokens: int | None
    output_tokens: int | None


@dataclass(frozen=True)
class Usage:
    line: int
    id: str | None
    reservation: str | None
    model: str
    input_tokens: int
    output_tokens: int


def _budget(value: Any) -> Budget:
    if not isinstance(value, dict):
        raise _Invalid("budget must be an object")
    if set(value) != {"model", "cap", "in", "out", "max"}:
        raise _Invalid("budget must have exactly the fields model, cap, in, out, and max")
    return Budget(
        model=_identifier(value.get("model"), "budget model"),
        cap=_amount(value.get("cap"), "budget cap"),
        price_in=_amount(value.get("in"), "budget in"),
        price_out=_amount(value.get("out"), "budget out"),
        max_output=_count(value.get("max"), "budget max", positive=True),
    )


def _report(findings: list[dict[str, Any]], unknowns: list[dict[str, Any]], counts: dict[str, int]) -> dict[str, Any]:
    findings.sort(
        key=lambda item: (
            item.get("source", ""),
            item.get("line", 0),
            item["code"],
            item.get("reservation") or "",
            item["message"],
        )
    )
    unknowns.sort(
        key=lambda item: (
            item["kind"],
            item.get("line", 0),
            item.get("reservation") or "",
            item.get("field") or "",
        )
    )
    return {
        "scope": SCOPE,
        "ok": not findings,
        "counts": counts,
        "unknowns": unknowns,
        "findings": findings,
    }


def reconcile(ledger_path: Path, usage_path: Path) -> dict[str, Any]:
    findings: list[dict[str, Any]] = []
    unknowns: list[dict[str, Any]] = []
    counts = {
        "ledger_records": 0,
        "provider_records": 0,
        "reservations": 0,
        "settlements": 0,
        "matched": 0,
        "legacy_records": 0,
        "open_reservations": 0,
        "unknown_settlements": 0,
    }

    def fail(
        code: str,
        message: str,
        *,
        source: str,
        line: int | None = None,
        reservation: str | None = None,
        unknown: dict[str, Any] | None = None,
    ) -> None:
        finding: dict[str, Any] = {"code": code, "message": message, "source": source}
        if line is not None:
            finding["line"] = line
        if reservation is not None:
            finding["reservation"] = reservation
        findings.append(finding)
        if unknown is not None:
            unknowns.append(unknown)

    try:
        ledger_lines = _lines(ledger_path)
    except _Invalid as exc:
        ledger_lines = []
        fail("invalid_ledger_file", str(exc), source="ledger")
    try:
        usage_lines = _lines(usage_path)
    except _Invalid as exc:
        usage_lines = []
        fail("invalid_usage_file", str(exc), source="usage")
    if findings:
        return _report(findings, unknowns, counts)

    reserves: dict[str, Reserve] = {}
    settles: dict[str, Settle] = {}
    first_budget: Budget | None = None
    cap: Fraction | None = None
    spent = Fraction(0)
    held = Fraction(0)

    def check_cap(source: str, line: int, reservation: str | None) -> None:
        if cap is None:
            return
        committed = spent + held
        if committed > cap:
            fail(
                "cap_exceeded",
                f"committed cost {_money(committed)} exceeds the authorized cap {_money(cap)}",
                source=source,
                line=line,
                reservation=reservation,
            )

    for number, line in enumerate(ledger_lines, 1):
        try:
            if not line.strip():
                raise _Invalid("blank record")
            record = _record(line)
            if "at" in record:
                _amount(record["at"], "at")
            kind = record.get("kind")
            if kind is None:
                usd_amount = _amount(record.get("usd"), "usd")
                usd_fraction = _fraction(usd_amount)
                counts["ledger_records"] += 1
                counts["legacy_records"] += 1
                spent += usd_fraction
                fail(
                    "legacy_ledger_record",
                    "legacy ledger record has no reserve or settle identity",
                    source="ledger",
                    line=number,
                    unknown={"kind": "legacy_ledger_record", "line": number, "amount_usd": _money(usd_fraction)},
                )
                check_cap("ledger", number, None)
                continue
            if kind == "reserve":
                raw_reservation = record.get("reservation")
                if not isinstance(raw_reservation, str) or not raw_reservation or raw_reservation != raw_reservation.strip():
                    fail(
                        "missing_ledger_id",
                        "reserve record has no valid reservation ID",
                        source="ledger",
                        line=number,
                        unknown={"kind": "missing_ledger_id", "line": number, "field": "reservation"},
                    )
                    continue
                reservation = raw_reservation
                usd_amount = _amount(record.get("usd"), "usd")
                request_bytes = _count(record.get("request_bytes"), "request_bytes")
                budget = _budget(record.get("budget"))
                expected = _cost(request_bytes, budget.max_output, budget.price_in, budget.price_out)
                if reservation in reserves:
                    fail("duplicate_ledger_reserve", "reserve ID appears more than once", source="ledger", line=number, reservation=reservation)
                    continue
                if first_budget is None:
                    first_budget = budget
                    cap = _fraction(budget.cap)
                elif budget.key() != first_budget.key():
                    fail("budget_mismatch", "reserve budget differs from the first reserve budget", source="ledger", line=number, reservation=reservation)
                usd_fraction = _fraction(usd_amount)
                if usd_fraction != _fraction(expected):
                    fail(
                        "reserve_cost_mismatch",
                        f"reserve usd {usd_amount} does not match the budget cost {expected}",
                        source="ledger",
                        line=number,
                        reservation=reservation,
                    )
                reserves[reservation] = Reserve(number, reservation, usd_fraction, request_bytes, budget)
                held += usd_fraction
                counts["ledger_records"] += 1
                counts["reservations"] += 1
                check_cap("ledger", number, reservation)
                continue
            if kind == "settle":
                raw_reservation = record.get("reservation")
                if not isinstance(raw_reservation, str) or not raw_reservation or raw_reservation != raw_reservation.strip():
                    fail(
                        "missing_ledger_id",
                        "settle record has no valid reservation ID",
                        source="ledger",
                        line=number,
                        unknown={"kind": "missing_ledger_id", "line": number, "field": "reservation"},
                    )
                    continue
                reservation = raw_reservation
                usd_amount = _amount(record.get("usd"), "usd")
                known = record.get("known")
                if not isinstance(known, bool):
                    raise _Invalid("known must be a boolean")
                if "note" in record and not isinstance(record["note"], str):
                    raise _Invalid("note must be a string")
                if known:
                    input_tokens = _count(record.get("input_tokens"), "input_tokens")
                    output_tokens = _count(record.get("output_tokens"), "output_tokens")
                else:
                    if "input_tokens" in record or "output_tokens" in record:
                        raise _Invalid("unknown settlement must not contain token counts")
                    input_tokens = None
                    output_tokens = None
                if reservation not in reserves:
                    fail(
                        "unmatched_ledger_settlement",
                        "settlement has no reserve record",
                        source="ledger",
                        line=number,
                        reservation=reservation,
                    )
                    continue
                if reservation in settles:
                    fail("duplicate_ledger_settlement", "settle ID appears more than once", source="ledger", line=number, reservation=reservation)
                    continue
                reserve = reserves[reservation]
                settled_usd = _fraction(usd_amount)
                if settled_usd > reserve.usd:
                    fail(
                        "settlement_above_reserved",
                        f"settlement usd {_money(settled_usd)} exceeds the reserved maximum {_money(reserve.usd)}",
                        source="ledger",
                        line=number,
                        reservation=reservation,
                    )
                if known:
                    assert input_tokens is not None and output_tokens is not None
                    expected = _cost(input_tokens, output_tokens, reserve.budget.price_in, reserve.budget.price_out)
                    if settled_usd != _fraction(expected):
                        fail(
                            "settlement_cost_mismatch",
                            f"settlement usd {usd_amount} does not match the budget cost {expected}",
                            source="ledger",
                            line=number,
                            reservation=reservation,
                        )
                else:
                    if settled_usd != reserve.usd:
                        fail(
                            "settlement_cost_mismatch",
                            "unknown settlement does not keep the reserved amount",
                            source="ledger",
                            line=number,
                            reservation=reservation,
                        )
                    counts["unknown_settlements"] += 1
                    fail(
                        "unknown_settlement",
                        "settlement has no measured usage; the final charge is unknown",
                        source="ledger",
                        line=number,
                        reservation=reservation,
                        unknown={
                            "kind": "unknown_settlement",
                            "line": number,
                            "reservation": reservation,
                            "amount_usd": _money(settled_usd),
                        },
                    )
                settles[reservation] = Settle(
                    number,
                    reservation,
                    settled_usd,
                    known,
                    input_tokens,
                    output_tokens,
                )
                held -= reserve.usd
                spent += settled_usd
                counts["ledger_records"] += 1
                counts["settlements"] += 1
                check_cap("ledger", number, reservation)
                continue
            raise _Invalid("kind must be reserve or settle")
        except (_Invalid, json.JSONDecodeError) as exc:
            fail("invalid_ledger_record", str(exc), source="ledger", line=number)

    for reservation, reserve in reserves.items():
        if reservation not in settles:
            counts["open_reservations"] += 1
            fail(
                "open_reservation",
                "reserve has no settlement; the final charge is unknown",
                source="ledger",
                line=reserve.line,
                reservation=reservation,
                unknown={
                    "kind": "open_reservation",
                    "line": reserve.line,
                    "reservation": reservation,
                    "reserved_usd": _money(reserve.usd),
                },
            )

    provider_records: list[Usage] = []
    provider_ids: dict[str, int] = {}
    duplicate_ids: set[str] = set()
    by_reservation: dict[str, list[Usage]] = {}

    for number, line in enumerate(usage_lines, 1):
        try:
            if not line.strip():
                raise _Invalid("blank record")
            record = _record(line)
            unexpected = sorted(set(record) - PROVIDER_FIELDS)
            if unexpected:
                raise _Invalid(f"unexpected field(s): {', '.join(unexpected)}")
            model = _identifier(record.get("model"), "model")
            input_tokens = _count(record.get("input_tokens"), "input_tokens")
            output_tokens = _count(record.get("output_tokens"), "output_tokens")
        except (_Invalid, json.JSONDecodeError) as exc:
            fail("invalid_provider_record", str(exc), source="usage", line=number)
            continue

        raw_id = record.get("id")
        record_id: str | None
        if isinstance(raw_id, str) and raw_id and raw_id == raw_id.strip():
            record_id = raw_id
        else:
            record_id = None
            fail(
                "missing_provider_id",
                "provider record has no valid id",
                source="usage",
                line=number,
                unknown={"kind": "missing_provider_id", "line": number, "field": "id"},
            )
        raw_reservation = record.get("reservation")
        reservation: str | None
        if isinstance(raw_reservation, str) and raw_reservation and raw_reservation == raw_reservation.strip():
            reservation = raw_reservation
        else:
            reservation = None
            fail(
                "missing_reservation_id",
                "provider record has no valid reservation ID",
                source="usage",
                line=number,
                unknown={"kind": "missing_reservation_id", "line": number, "field": "reservation"},
            )
        if record_id is not None:
            if record_id in provider_ids:
                duplicate_ids.add(record_id)
                fail(
                    "duplicate_provider_id",
                    f"provider ID appears again after line {provider_ids[record_id]}",
                    source="usage",
                    line=number,
                    reservation=reservation,
                )
            else:
                provider_ids[record_id] = number
        item = Usage(number, record_id, reservation, model, input_tokens, output_tokens)
        provider_records.append(item)
        if reservation is not None:
            by_reservation.setdefault(reservation, []).append(item)

    counts["provider_records"] = len(provider_records)
    matched = 0
    for reservation, records in by_reservation.items():
        if len(records) > 1:
            fail(
                "duplicate_provider_reservation",
                f"{len(records)} provider records reference this reservation",
                source="usage",
                line=records[1].line,
                reservation=reservation,
            )
        reserve = reserves.get(reservation)
        if reserve is None:
            for item in records:
                fail(
                    "unmatched_provider_record",
                    "provider record references an unknown reservation",
                    source="usage",
                    line=item.line,
                    reservation=reservation,
                )
            continue
        settlement = settles.get(reservation)
        if settlement is None:
            for item in records:
                fail(
                    "unmatched_provider_record",
                    "provider record references a reservation without settlement",
                    source="usage",
                    line=item.line,
                    reservation=reservation,
                )
            continue
        for item in records:
            problems = len(records) != 1 or item.id is None or item.id in duplicate_ids
            if item.model != reserve.budget.model:
                fail(
                    "model_mismatch",
                    f"provider model {item.model!r} does not match budget model {reserve.budget.model!r}",
                    source="usage",
                    line=item.line,
                    reservation=reservation,
                )
                problems = True
            if settlement.known:
                if (item.input_tokens, item.output_tokens) != (settlement.input_tokens, settlement.output_tokens):
                    fail(
                        "usage_mismatch",
                        "provider token counts do not match the settlement",
                        source="usage",
                        line=item.line,
                        reservation=reservation,
                    )
                    problems = True
                try:
                    expected = _cost(
                        item.input_tokens,
                        item.output_tokens,
                        reserve.budget.price_in,
                        reserve.budget.price_out,
                    )
                except _Invalid as exc:
                    fail(
                        "invalid_provider_record",
                        str(exc),
                        source="usage",
                        line=item.line,
                        reservation=reservation,
                    )
                    problems = True
                else:
                    if _fraction(expected) != settlement.usd:
                        fail(
                            "cost_mismatch",
                            f"provider usage list cost {expected} does not match settled usd",
                            source="usage",
                            line=item.line,
                            reservation=reservation,
                        )
                        problems = True
            else:
                problems = True
            if not problems:
                matched += 1

    for reservation, settlement in settles.items():
        if reservation not in by_reservation:
            fail(
                "unmatched_settlement",
                "settlement has no provider usage record",
                source="ledger",
                line=settlement.line,
                reservation=reservation,
            )

    if not findings and counts["ledger_records"] == 0 and counts["provider_records"] == 0:
        fail(
            "empty_evidence",
            "both files contain no records; the result is not assessed",
            source="ledger",
            unknown={"kind": "empty_evidence"},
        )

    counts["matched"] = matched
    return _report(findings, unknowns, counts)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ledger", required=True, type=Path, help="persisted reserve and settle JSONL file")
    parser.add_argument("--usage", required=True, type=Path, help="provider usage evidence JSONL file")
    args = parser.parse_args(argv)
    report = reconcile(args.ledger, args.usage)
    print(json.dumps(report, indent=2, sort_keys=True, ensure_ascii=False))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
