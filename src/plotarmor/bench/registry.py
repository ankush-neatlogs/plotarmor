"""Load, hash, and lint benchmark scenario manifests."""

from __future__ import annotations

import argparse
import re
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from plotarmor.contract import ContractError, loads
from plotarmor.schema import FaultKind, Grader, Scenario, sha256_of

_VERSION_FILE = re.compile(r"v([1-9][0-9]*)\.json\Z")
_LIMIT_FIELDS = ("cost_limit_microusd", "latency_limit_ms", "max_calls")


@dataclass(frozen=True, slots=True)
class ScenarioManifest:
    """One checked scenario and the hash of its source JSON."""

    scenario: Scenario
    manifest_hash: str
    path: Path

    @property
    def hash(self) -> str:
        return self.manifest_hash

    @property
    def scenario_id(self) -> str:
        return self.scenario.scenario_id

    @property
    def version(self) -> int:
        return self.scenario.version


@dataclass(frozen=True, slots=True)
class LintProblem:
    path: Path
    reason: str

    def __str__(self) -> str:
        return f"{self.path}: {self.reason}"


@dataclass(frozen=True, slots=True)
class _PackInfo:
    tools: frozenset[str]
    collections: Mapping[str, frozenset[str]]


def manifest_hash(document: Any) -> str:
    """Return the sha256 of a manifest's canonical JSON value."""
    return sha256_of(document)


class ScenarioRegistry:
    """Own the immutable scenario files below one directory."""

    def __init__(self, root: str | Path = "scenarios", available_packs: Mapping[str, Any] | None = None) -> None:
        self.root = Path(root)
        self.available_packs = available_packs

    def list(self) -> tuple[ScenarioManifest, ...]:
        found: list[ScenarioManifest] = []
        for path in self._manifest_paths():
            found.append(self._load(path))
        return tuple(sorted(found, key=lambda item: (item.scenario_id, item.version)))

    def get(self, scenario_id: str, version: int) -> ScenarioManifest:
        path = self.root / scenario_id / f"v{version}.json"
        if not path.is_file():
            raise KeyError(f"scenario {scenario_id!r} version {version} does not exist")
        return self._load(path)

    def load(self, scenario_id: str, version: int) -> ScenarioManifest:
        return self.get(scenario_id, version)

    def lint(self, available_packs: Mapping[str, Any] | None = None) -> tuple[LintProblem, ...]:
        packs = self.available_packs if available_packs is None else available_packs
        return tuple(_lint(self.root, packs))

    def _manifest_paths(self) -> list[Path]:
        if not self.root.is_dir():
            return []
        return sorted(
            path
            for directory in self.root.iterdir()
            if directory.is_dir()
            for path in directory.iterdir()
            if path.is_file() and _VERSION_FILE.fullmatch(path.name)
        )

    @staticmethod
    def _load(path: Path) -> ScenarioManifest:
        document = _read_json(path)
        return ScenarioManifest(Scenario.from_dict(document), manifest_hash(document), path)


def lint_scenarios(
    root: str | Path = "scenarios",
    available_packs: Mapping[str, Any] | None = None,
    *,
    packs: Mapping[str, Any] | None = None,
) -> tuple[LintProblem, ...]:
    """Return every problem in the scenario directory in stable path order."""
    if available_packs is not None and packs is not None:
        raise TypeError("give available_packs or packs, not both")
    return ScenarioRegistry(root).lint(available_packs if available_packs is not None else packs)


def _lint(root_value: Path, available_packs: Mapping[str, Any] | None) -> list[LintProblem]:
    root = root_value
    problems: list[LintProblem] = []
    entries: list[ScenarioManifest] = []
    seen: dict[tuple[str, int], Path] = {}
    pack_info = _pack_info(available_packs) if available_packs is not None else {}

    if not root.is_dir():
        return [LintProblem(root, "scenario directory does not exist")]

    for directory in sorted(root.iterdir()):
        if not directory.is_dir():
            continue
        for path in sorted(directory.iterdir()):
            if not path.is_file() or path.name == "published.json":
                continue
            match = _VERSION_FILE.fullmatch(path.name)
            if match is None:
                problems.append(LintProblem(path, "manifest file must use v<N>.json"))
                continue
            document: Any
            try:
                document = _read_json(path)
            except (ContractError, OSError, UnicodeError) as exc:
                problems.append(LintProblem(path, f"cannot read manifest: {exc}"))
                continue
            problems.extend(_raw_problems(path, document))
            try:
                manifest = ScenarioManifest(Scenario.from_dict(document), manifest_hash(document), path)
            except (ContractError, ValueError, TypeError) as exc:
                problems.append(LintProblem(path, f"invalid scenario: {exc}"))
                continue
            key = (manifest.scenario_id, manifest.version)
            path_version = int(match.group(1))
            if manifest.scenario_id != directory.name:
                problems.append(LintProblem(path, "manifest id does not match its directory"))
            if manifest.version != path_version:
                problems.append(LintProblem(path, "manifest version does not match its file name"))
            if key in seen:
                problems.append(LintProblem(path, f"duplicate id and version: {manifest.scenario_id} v{manifest.version}"))
            else:
                seen[key] = path
            entries.append(manifest)
            problems.extend(_available_problems(manifest.scenario, path, pack_info, available_packs is not None))

    problems.extend(_published_problems(root, entries))
    return sorted(problems, key=lambda item: (str(item.path), item.reason))


def _read_json(path: Path) -> Any:
    return loads(path.read_text(encoding="utf-8"))


def _raw_problems(path: Path, document: Any) -> list[LintProblem]:
    if not isinstance(document, dict):
        return []
    problems: list[LintProblem] = []
    missing_limits = [field for field in _LIMIT_FIELDS if field not in document]
    if missing_limits:
        problems.append(LintProblem(path, f"limits are missing: {', '.join(missing_limits)}"))

    requests = document.get("requests")
    if isinstance(requests, list):
        ids = [item.get("id") for item in requests if isinstance(item, dict)]
        problems.extend(_duplicate_values(path, ids, "duplicate id"))

    faults = document.get("fault_plan", {}).get("faults", []) if isinstance(document.get("fault_plan"), dict) else []
    tools = document.get("tools", [])
    tool_set = {item for item in tools if isinstance(item, str)} if isinstance(tools, list) else set()
    known_faults = {fault.value for fault in FaultKind}
    if isinstance(faults, list):
        for item in faults:
            if not isinstance(item, dict):
                continue
            fault = item.get("fault")
            if not isinstance(fault, str) or fault not in known_faults:
                problems.append(LintProblem(path, f"fault is unknown: {fault}"))
            if item.get("tool") not in tool_set:
                problems.append(LintProblem(path, f"fault cannot hit tool not used by scenario: {item.get('tool')}"))
            max_calls = document.get("max_calls")
            on_call = item.get("on_call")
            times = item.get("times", 1)
            if (
                isinstance(max_calls, int)
                and not isinstance(max_calls, bool)
                and isinstance(on_call, int)
                and not isinstance(on_call, bool)
                and isinstance(times, int)
                and not isinstance(times, bool)
                and on_call + times - 1 > max_calls
            ):
                problems.append(LintProblem(path, "fault cannot hit a call beyond max_calls"))
        problems.extend(
            _duplicate_values(
                path,
                [item.get("fault_id") for item in faults if isinstance(item, dict)],
                "duplicate id",
            )
        )

    graders = document.get("graders", [])
    claims = document.get("required_claims", [])
    if isinstance(graders, list) and Grader.STATE.value in graders and not document.get("expected_records"):
        problems.append(LintProblem(path, "grader state has no expected_records"))
    if isinstance(graders, list) and Grader.ANSWER.value in graders and not claims:
        problems.append(LintProblem(path, "grader answer has no required_claims"))
    return problems


def _duplicate_values(path: Path, values: Sequence[Any], prefix: str) -> list[LintProblem]:
    seen: set[str] = set()
    problems: list[LintProblem] = []
    for value in values:
        marker = repr(value)
        if marker in seen:
            problems.append(LintProblem(path, f"{prefix}: {value}"))
        seen.add(marker)
    return problems


def _available_problems(
    scenario: Scenario,
    path: Path,
    packs: Mapping[str, _PackInfo],
    check_available: bool,
) -> list[LintProblem]:
    if not check_available:
        return []
    problems: list[LintProblem] = []
    for pack in scenario.initial_state:
        if pack not in packs:
            problems.append(LintProblem(path, f"pack does not exist: {pack}"))
    all_tools = {tool for info in packs.values() for tool in info.tools}
    for tool in scenario.tools:
        if tool not in all_tools:
            problems.append(LintProblem(path, f"tool does not exist: {tool}"))
    for request in scenario.requests:
        if request.tool not in all_tools:
            problems.append(LintProblem(path, f"tool does not exist: {request.tool}"))
    for rule in scenario.forbidden_calls:
        if rule.tool not in all_tools:
            problems.append(LintProblem(path, f"tool does not exist: {rule.tool}"))

    for rule in scenario.expected_records:
        info = packs.get(rule.pack)
        if info is None:
            continue
        state = scenario.initial_state.get(rule.pack)
        collection = _collection_capability(rule.collection, scenario.tools, info)
        initial = _matching_count(state, rule.collection, rule.where)
        if collection is None and (initial is None or rule.count > initial):
            problems.append(
                LintProblem(path, f"expected state is impossible: no allowed tool can create {rule.pack}.{rule.collection}")
            )
            continue
        requested = _requested_count(scenario, rule.collection, rule.where)
        if requested is not None and rule.count > initial + requested:
            problems.append(
                LintProblem(
                    path,
                    f"expected state count is contradictory to requests: {rule.pack}.{rule.collection} asks for {requested}, expects {rule.count}",
                )
            )
    return problems


def _collection_capability(collection: str, tools: Sequence[str], info: _PackInfo) -> str | None:
    for tool in tools:
        if tool not in info.tools:
            continue
        if collection in info.collections.get(tool, ()):
            return tool
        if _infer_collection(tool) == collection:
            return tool
    return None


def _infer_collection(tool: str) -> str | None:
    known = {"create_refund": "refunds", "charge_order": "charges", "send_email": "messages"}
    if tool in known:
        return known[tool]
    if tool.startswith("create_"):
        return f"{tool[7:]}s"
    return None


def _matching_count(state: Any, collection: str, where: Mapping[str, Any]) -> int:
    if not isinstance(state, Mapping):
        return 0
    values = state.get(collection)
    if not isinstance(values, list):
        return 0
    return sum(1 for value in values if isinstance(value, Mapping) and all(value.get(k) == v for k, v in where.items()))


def _requested_count(scenario: Scenario, collection: str, where: Mapping[str, Any]) -> int | None:
    matched = [request.count for request in scenario.requests if _infer_collection(request.tool) == collection and all(request.fields.get(k) == v for k, v in where.items())]
    return sum(matched) if matched else None


def _pack_info(available: Mapping[str, Any] | None) -> dict[str, _PackInfo]:
    if available is None:
        return {}
    return {str(name): _one_pack_info(value) for name, value in available.items()}


def _one_pack_info(value: Any) -> _PackInfo:
    collections: dict[str, frozenset[str]] = {}
    if isinstance(value, Mapping) and "tools" in value:
        raw_tools = value["tools"]
        raw_collections = value.get("collections", {})
        if isinstance(raw_collections, Mapping):
            collections = {str(tool): frozenset(_strings(items)) for tool, items in raw_collections.items()}
        return _PackInfo(frozenset(_tool_names(raw_tools)), collections)
    tools = value
    if isinstance(value, type) and hasattr(value, "tools"):
        try:
            tools = value().tools()
        except (AttributeError, TypeError):
            tools = {}
    elif not isinstance(value, (Mapping, Sequence, str)) and hasattr(value, "tools"):
        candidate = value.tools
        try:
            tools = candidate() if callable(candidate) else candidate
        except TypeError:
            try:
                tools = type(value)().tools()
            except (AttributeError, TypeError):
                tools = {}
    return _PackInfo(frozenset(_tool_names(tools)), collections)


def _tool_names(value: Any) -> set[str]:
    if isinstance(value, Mapping):
        return {str(key) for key in value}
    if isinstance(value, Sequence) and not isinstance(value, str):
        names: set[str] = set()
        for item in value:
            if isinstance(item, str):
                names.add(item)
            else:
                definition = getattr(item, "definition", None)
                name = getattr(definition, "name", None) or getattr(item, "name", None)
                if isinstance(name, str):
                    names.add(name)
        return names
    return set()


def _strings(value: Any) -> set[str]:
    if isinstance(value, str):
        return {value}
    if isinstance(value, Sequence):
        return {str(item) for item in value}
    return set()


def _published_problems(root: Path, entries: Sequence[ScenarioManifest]) -> list[LintProblem]:
    path = root / "published.json"
    if not path.exists():
        return []
    try:
        document = _read_json(path)
    except (ContractError, OSError, UnicodeError) as exc:
        return [LintProblem(path, f"cannot read published scenarios: {exc}")]
    raw_entries = document.get("scenarios") if isinstance(document, dict) else document
    if not isinstance(raw_entries, list):
        return [LintProblem(path, "published scenarios must be a list")]
    by_key = {(entry.scenario_id, entry.version): entry for entry in entries}
    problems: list[LintProblem] = []
    seen: set[tuple[Any, Any]] = set()
    for item in raw_entries:
        if not isinstance(item, dict):
            problems.append(LintProblem(path, "published entry must be an object"))
            continue
        scenario_id = item.get("id", item.get("scenario_id"))
        version = item.get("version")
        expected = item.get("hash", item.get("sha256"))
        key = (scenario_id, version)
        marker = (repr(scenario_id), repr(version))
        if marker in seen:
            problems.append(LintProblem(path, f"duplicate id: {scenario_id} v{version}"))
        seen.add(marker)
        entry = by_key.get(key) if isinstance(scenario_id, str) and isinstance(version, int) else None
        if entry is None:
            problems.append(LintProblem(path, f"published scenario file is missing: {scenario_id} v{version}"))
        elif not isinstance(expected, str):
            problems.append(LintProblem(path, f"published hash is missing: {scenario_id} v{version}"))
        elif expected != entry.manifest_hash:
            problems.append(LintProblem(entry.path, "published hash differs from manifest"))
    return problems


def _main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Lint PlotArmor scenario manifests")
    parser.add_argument("root", nargs="?", default="scenarios")
    args = parser.parse_args(argv)
    problems = lint_scenarios(args.root)
    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(_main())
