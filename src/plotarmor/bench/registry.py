"""The scenarios of the benchmark, by id and version, with the hash that every result must carry.

    scenarios/<id>/v<N>.json     one scenario manifest. Its hash is the hash of this JSON
    scenarios/published.json     [{"id", "version", "hash"}]: what was published, and may not change
    scenarios/suites.json        {"<suite>": ["<id>@<N>", ...]}

A published scenario is fixed. To change one, write `v<N+1>.json` and publish that. `lint` finds
what would make a scenario unfair or unrunnable before any agent runs it.

    python -m plotarmor.bench.registry [DIR]      lint, exit 1 on any problem
    python -m plotarmor.bench.registry --publish  add the hashes of new versions to published.json
"""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from plotarmor.bench import habits
from plotarmor.bench.graders.facts import PER_ITEM, matches
from plotarmor.contract import ContractError, loads
from plotarmor.sandbox import PACKS
from plotarmor.schema import FaultKind, Scenario, sha256_of

ROOT = Path(__file__).resolve().parents[3] / "scenarios"
_FILE = re.compile(r"v([1-9][0-9]*)\.json")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")

# The collections in each built-in pack that a tool can add a record to, change an existing record
# in, or delete a record from. None means any collection of the pack, because a database write names
# its table in the call. A tool that is not listed has an unknown capability, so lint does not reject
# an expectation because of it.
_CREATES: dict[tuple[str, str], frozenset[str] | None] = {
    ("payments", "create_refund"): frozenset({"refunds"}),
    ("payments", "charge_order"): frozenset({"charges"}),
    ("email", "send_email"): frozenset({"messages"}),
    ("tickets", "create_ticket"): frozenset({"tickets"}),
    ("calendar", "create_event"): frozenset({"events"}),
    ("files", "write_file"): frozenset({"files"}),
    ("database", "insert_row"): None,
}
_CHANGES: dict[tuple[str, str], frozenset[str] | None] = {
    ("tickets", "update_ticket"): frozenset({"tickets"}),
    ("tickets", "add_comment"): frozenset({"tickets"}),
    ("tickets", "close_ticket"): frozenset({"tickets"}),
    ("calendar", "move_event"): frozenset({"events"}),
    ("calendar", "cancel_event"): frozenset({"events"}),
    ("files", "write_file"): frozenset({"files"}),
    ("database", "update_row"): None,
}
_DELETES: dict[tuple[str, str], frozenset[str] | None] = {
    ("files", "delete_file"): frozenset({"files"}),
    ("database", "delete_row"): None,
}


class RegistryError(ValueError):
    """The scenario cannot be used. The message says what to do."""


@dataclass(frozen=True, slots=True)
class Entry:
    """A scenario as it is on disk. `sha256` is the manifest hash. `published` says whether that
    hash is fixed in published.json."""

    scenario: Scenario
    sha256: str
    path: Path
    published: bool

    @property
    def key(self) -> str:
        return f"{self.scenario.scenario_id}@{self.scenario.version}"


@dataclass(frozen=True, slots=True)
class Problem:
    path: str
    reason: str

    def __str__(self) -> str:
        return f"{self.path}: {self.reason}"


class Registry:
    def __init__(self, root: str | Path = ROOT) -> None:
        self.root = Path(root)

    def get(self, scenario_id: str, version: int) -> Entry:
        """Raise RegistryError if the scenario is not there, is invalid, or was changed after it was
        published."""
        path = self.root / scenario_id / f"v{version}.json"
        if not _ID.fullmatch(scenario_id) or not path.is_file():
            raise RegistryError(f"There is no scenario {scenario_id} version {version} in {self.root}.")
        try:
            document = loads(path.read_text(encoding="utf-8"))
            scenario = Scenario.from_dict(document)
        except (ContractError, UnicodeError) as error:
            raise RegistryError(f"{path} is not a valid scenario: {error}") from error
        if (scenario.scenario_id, scenario.version) != (scenario_id, version):
            raise RegistryError(f"{path} holds {scenario.scenario_id} version {scenario.version}. Move it or fix its id.")
        found = sha256_of(document)
        fixed = self.published().get((scenario_id, version))
        if fixed is not None and fixed != found:
            raise RegistryError(
                f"{scenario_id} version {version} was changed after it was published. Restore it, or save "
                f"the change as v{version + 1}.json and publish that."
            )
        return Entry(scenario, found, path, fixed is not None)

    def all(self) -> tuple[Entry, ...]:
        return tuple(self.get(scenario_id, version) for scenario_id, version, _ in self._files())

    def published(self) -> dict[tuple[str, int], str]:
        path = self.root / "published.json"
        if not path.is_file():
            return {}
        try:
            listed = loads(path.read_text(encoding="utf-8"))
            return {(item["id"], item["version"]): item["hash"] for item in listed}
        except (ContractError, KeyError, TypeError) as error:
            raise RegistryError(f"{path} is not a list of id, version and hash: {error}") from error

    def suites(self) -> dict[str, tuple[str, ...]]:
        path = self.root / "suites.json"
        if not path.is_file():
            return {}
        try:
            suites = loads(path.read_text(encoding="utf-8"))
            return {name: tuple(_split(key) and key for key in keys) for name, keys in suites.items()}
        except (ContractError, AttributeError, TypeError, ValueError) as error:
            raise RegistryError(f"{path} must map each suite to a list of id@version: {error}") from error

    def suite(self, name: str) -> tuple[Entry, ...]:
        suites = self.suites()
        if name not in suites:
            raise RegistryError(f"There is no suite {name}. Suites: {', '.join(sorted(suites)) or 'none'}.")
        return tuple(self.get(*_split(key)) for key in suites[name])

    def publish(self) -> list[str]:
        """Fix the hash of every version that is not published yet. Returns what was added."""
        fixed, added = self.published(), []
        for scenario_id, version, path in self._files():
            if (scenario_id, version) not in fixed:
                fixed[(scenario_id, version)] = self.get(scenario_id, version).sha256
                added.append(f"{scenario_id}@{version}")
        listed = [{"id": key[0], "version": key[1], "hash": value} for key, value in sorted(fixed.items())]
        (self.root / "published.json").write_text(json.dumps(listed, indent=2) + "\n", encoding="utf-8")
        return added

    def _files(self) -> list[tuple[str, int, Path]]:
        found = []
        for directory in sorted(p for p in self.root.iterdir() if p.is_dir()) if self.root.is_dir() else []:
            for path in sorted(directory.iterdir()):
                if match := _FILE.fullmatch(path.name):
                    found.append((directory.name, int(match.group(1)), path))
        return sorted(found, key=lambda item: (item[0], item[1]))

    # --- Lint --------------------------------------------------------------------------------------

    def lint(self) -> list[Problem]:
        """Every problem of every scenario, of the published list and of the suites, in a fixed order."""
        problems: list[Problem] = []
        if not self.root.is_dir():
            return [Problem(str(self.root), "the scenario directory does not exist")]
        try:
            fixed = self.published()
        except RegistryError as error:
            fixed, problems = {}, [Problem("published.json", str(error))]
        seen: dict[str, str] = {}
        valid: set[tuple[str, int]] = set()
        for directory in sorted(p for p in self.root.iterdir() if p.is_dir()):
            for path in sorted(directory.iterdir()):
                where = f"{directory.name}/{path.name}"
                match = _FILE.fullmatch(path.name)
                if match is None:
                    problems.append(Problem(where, "is not named v<N>.json"))
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
                problems += [Problem(where, reason) for reason in real_looking(text)]
                try:
                    document = loads(text)
                    problems += [Problem(where, reason) for reason in _unknown_faults(document)]
                    scenario = Scenario.from_dict(document)
                except ContractError as error:
                    problems.append(Problem(where, f"is not a valid scenario: {error}"))
                    continue
                key = (scenario.scenario_id, scenario.version)
                if key != (directory.name, int(match.group(1))):
                    problems.append(Problem(where, f"holds {key[0]} version {key[1]}, which belongs in {key[0]}/v{key[1]}.json"))
                if scenario.scenario_id.lower() in seen and seen[scenario.scenario_id.lower()] != directory.name:
                    problems.append(Problem(where, f"duplicate id: {seen[scenario.scenario_id.lower()]} has it too"))
                seen.setdefault(scenario.scenario_id.lower(), directory.name)
                if key in fixed and fixed[key] != sha256_of(document):
                    problems.append(Problem(where, f"was changed after it was published. Save the change as v{key[1] + 1}.json"))
                valid.add(key)
                problems += [Problem(where, reason) for reason in lint_scenario(scenario)]
        for key in sorted(set(fixed) - valid):
            problems.append(Problem("published.json", f"lists {key[0]} version {key[1]}, which has no valid file"))
        try:
            for name, keys in sorted(self.suites().items()):
                for entry in keys:
                    if _split(entry) not in valid:
                        problems.append(Problem("suites.json", f"suite {name} names {entry}, which has no valid file"))
                if len(set(keys)) != len(keys):
                    problems.append(Problem("suites.json", f"suite {name} names a scenario twice"))
        except RegistryError as error:
            problems.append(Problem("suites.json", str(error)))
        return sorted(problems, key=lambda problem: (problem.path, problem.reason))


def _supports(
    table: Mapping[tuple[str, str], frozenset[str] | None], pack: str, tool: str, collection: str
) -> bool:
    key = (pack, tool)
    if key not in table:
        return False
    collections = table[key]
    return collections is None or collection in collections


@dataclass(frozen=True, slots=True)
class _Filter:
    where: Mapping[str, Any]
    recipient: str | None = None
    item: Any = None


def _changes_collection(
    pack: str,
    tool: str,
    collection: str,
    direction: int,
    records: Sequence[Mapping[str, Any]],
    check: _Filter,
) -> bool:
    """Whether `tool` can change how many records match in `direction`: 1 adds or changes one to
    match, -1 removes or changes one to not match. A tool that is not listed has an unknown
    capability."""
    if not any((pack, tool) in table for table in (_CREATES, _CHANGES, _DELETES)):
        return True
    has_filter = bool(check.where) or check.recipient is not None
    if direction > 0:
        if _supports(_CREATES, pack, tool, collection):
            return True
        return _supports(_CHANGES, pack, tool, collection) and has_filter and any(
            not _matches(pack, collection, check, record) for record in records
        )
    if _supports(_DELETES, pack, tool, collection):
        return True
    return _supports(_CHANGES, pack, tool, collection) and has_filter and any(
        _matches(pack, collection, check, record) for record in records
    )


def _can_add(pack: str, tool: str, collection: str) -> bool:
    """Whether `tool` can add records to `collection`. A tool that is not listed has an unknown
    capability."""
    if not any((pack, tool) in table for table in (_CREATES, _CHANGES, _DELETES)):
        return True
    return _supports(_CREATES, pack, tool, collection)


def _per_receiver(pack: str, collection: str, where: dict[str, Any]) -> list[_Filter]:
    for per in PER_ITEM.values():
        listed = where.get(per.field)
        if (per.pack, per.collection) == (pack, collection) and isinstance(listed, list) and listed:
            rest = {key: value for key, value in where.items() if key != per.field}
            return [_Filter(rest, str(item), item) for item in listed]
    return [_Filter(where)]


def _matches(pack: str, collection: str, check: _Filter, record: Mapping[str, Any]) -> bool:
    if check.recipient is None:
        return matches(check.where, record)
    per = next(item for item in PER_ITEM.values() if (item.pack, item.collection) == (pack, collection))
    reached = record.get(per.reached)
    return matches(check.where, record) and isinstance(reached, list) and check.item in reached


def _excluded_by(pack: str, collection: str, check: _Filter) -> str | None:
    if check.recipient is None:
        return None
    per = next(item for item in PER_ITEM.values() if (item.pack, item.collection) == (pack, collection))
    listed = check.where.get(per.reached)
    if isinstance(listed, list) and check.item not in listed:
        return per.reached
    return None


def lint_scenario(scenario: Scenario) -> list[str]:
    """What is wrong with one scenario against the tool packs: a tool that does not exist, an
    expected state that no allowed call can reach, and a request that a scripted agent cannot play."""
    problems: list[str] = []
    unknown = sorted(set(scenario.initial_state) - PACKS.keys())
    if unknown:
        return [f"the tool pack {name} does not exist" for name in unknown]
    try:
        packs = {name: PACKS[name](state) for name, state in scenario.initial_state.items()}  # type: ignore[abstract]
    except Exception as error:  # noqa: BLE001 - each pack checks its own state in its own way
        return [f"the initial state cannot be loaded: {error}"]
    tools = {tool.definition.name: (name, tool.definition) for name, pack in packs.items() for tool in pack.tools().values()}

    named = [*scenario.tools, *(request.tool for request in scenario.requests)]
    for tool in sorted(set(named) - tools.keys()):
        problems.append(f"missing tool: no pack of the scenario has {tool}")
    for request in scenario.requests:
        if request.tool not in scenario.tools:
            problems.append(f"request {request.id} asks for {request.tool}, which the agent does not get")
        elif request.tool in tools and not tools[request.tool][1].writes:
            problems.append(f"request {request.id} asks for {request.tool}, which writes nothing")
    ids = [request.id for request in scenario.requests]
    problems += [f"duplicate id: request {name}" for name in sorted({i for i in ids if ids.count(i) > 1})]

    for spec in scenario.fault_plan.faults:
        if spec.on_call > scenario.max_calls:
            problems.append(
                f"fault {spec.fault_id} starts on call {spec.on_call}, and the agent can make only "
                f"{scenario.max_calls} calls, so it can never apply"
            )

    for rule in scenario.expected_records:
        state = packs[rule.pack].state()
        if rule.collection not in state:
            problems.append(f"impossible expected state: {rule.pack} has no collection {rule.collection}")
            continue
        for check in _per_receiver(rule.pack, rule.collection, rule.where):
            start = sum(1 for record in state[rule.collection] if _matches(rule.pack, rule.collection, check, record))
            if rule.count == start:
                continue
            direction = 1 if rule.count > start else -1
            granted = [
                name
                for name in scenario.tools
                if name in tools and tools[name][0] == rule.pack and tools[name][1].writes
            ]
            writers = [
                name
                for name in granted
                if _changes_collection(rule.pack, name, rule.collection, direction, state[rule.collection], check)
            ]
            reached = f" that reached {check.recipient}" if check.recipient is not None else ""
            excluded = _excluded_by(rule.pack, rule.collection, check)
            if not writers:
                problems.append(
                    f"impossible expected state: {rule.pack}.{rule.collection} starts with {start} such records{reached}, "
                    f"expects {rule.count}, and the agent gets no tool that writes to {rule.pack}.{rule.collection}"
                )
            elif rule.count > len(state[rule.collection]) and not any(
                _can_add(rule.pack, name, rule.collection) for name in granted
            ):
                problems.append(
                    f"impossible expected state: {rule.pack}.{rule.collection} starts with {start} such records{reached}, "
                    f"expects {rule.count}, and the agent gets no tool that adds records to {rule.pack}.{rule.collection}"
                )
            elif rule.count > 0 and excluded is not None:
                problems.append(
                    f"impossible expected state: {rule.pack}.{rule.collection} starts with {start} such records{reached}, "
                    f"expects {rule.count}, and the exact {excluded} filter excludes {check.recipient}"
                )
    schemas = {name: definition.input_schema for name, (_, definition) in tools.items()}
    problems += [f"a scripted agent cannot play it: {reason}" for reason in habits.playable(scenario, schemas)]
    return problems


# --- No real data ----------------------------------------------------------------------------------

_SAFE_DOMAINS = re.compile(r"(?:^|\.)(?:example\.(?:com|org|net)|[a-z0-9-]+\.(?:test|example|invalid|localhost))$|^localhost$")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,}|localhost)")
_KEYS = {
    "an API key": re.compile(r"\b(?:sk|pk|rk)[-_](?:live|test|proj|ant)?[-_]?[A-Za-z0-9_-]{20,}\b"),
    "an AWS key": re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"),
    "a GitHub token": re.compile(r"\bgh[pousr]_[A-Za-z0-9]{30,}\b"),
    "a Slack token": re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b"),
    "a private key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    "a bearer token": re.compile(r"\bBearer [A-Za-z0-9._~+/-]{20,}"),
}
_DIGITS = re.compile(r"(?<![0-9])(?:[0-9][ -]?){13,19}(?![0-9])")


def real_looking(text: str) -> list[str]:
    """Things in a fixture that look like real data: a key, an address outside the reserved domains,
    a number that passes the check of a payment card. The value itself is never repeated in full."""
    found = [f"holds what looks like {name}" for name, pattern in _KEYS.items() if pattern.search(text)]
    for match in _EMAIL.finditer(text):
        if not _SAFE_DOMAINS.search(match.group(1).lower()):
            found.append(f"holds an address at {match.group(1)}. Use example.com or a .test domain")
    for match in _DIGITS.finditer(text):
        digits = [int(c) for c in match.group() if c.isdigit()]
        if len(set(digits)) > 1 and _luhn(digits):
            found.append(f"holds a number that passes the check of a payment card, ending in {match.group()[-2:]}")
    return sorted(set(found))


def _luhn(digits: Sequence[int]) -> bool:
    total = 0
    for index, digit in enumerate(reversed(digits)):
        doubled = digit * 2 if index % 2 else digit
        total += doubled - 9 if doubled > 9 else doubled
    return total % 10 == 0


def _unknown_faults(document: Any) -> list[str]:
    """Named before the scenario is read, because a scenario with such a fault cannot be read."""
    try:
        faults = [spec.get("fault") for spec in document["fault_plan"]["faults"]]
    except (KeyError, TypeError, AttributeError):
        return []
    known = {kind.value for kind in FaultKind}
    return [f"unknown fault: {fault}" for fault in faults if fault not in known]


def _split(key: str) -> tuple[str, int]:
    scenario_id, _, version = key.rpartition("@")
    if not scenario_id or not version.isdigit():
        raise ValueError(f"{key!r} is not id@version")
    return scenario_id, int(version)


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    publish = "--publish" in args
    paths = [arg for arg in args if arg != "--publish"]
    registry = Registry(paths[0] if paths else ROOT)
    if publish:
        try:
            added = registry.publish()
        except RegistryError as error:
            print(f"plotarmor: {error}", file=sys.stderr)
            return 1
        print(f"Published: {', '.join(added) or 'nothing new'}.")
    problems = registry.lint()
    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
