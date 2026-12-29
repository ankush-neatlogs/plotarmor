"""Fixtures and tests for plotarmor.ingest."""

from __future__ import annotations

import json
from pathlib import Path

from plotarmor.ingest import ImportContext, ImportResult, read
from plotarmor.schema import AgentVersion, Mode, Plane, RunContext

FIXTURES = Path(__file__).parent / "fixtures"
RUN_CONTEXT = RunContext(
    "org-demo",
    "project-demo",
    "run-1",
    AgentVersion("synthetic-support", "1.0"),
    Plane.PRODUCTION,
    Mode.OBSERVE,
)


def context(name: str, mapping: dict[str, str] | None = None) -> ImportContext:
    return ImportContext(RUN_CONTEXT, name, mapping=mapping)


def fixture_bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def fixture_mapping(name: str) -> dict[str, str]:
    return json.loads((FIXTURES / name.replace(".json", ".mapping.json")).read_text(encoding="utf-8"))


def read_fixture(name: str) -> ImportResult:
    mapping = fixture_mapping(name) if name.startswith("custom_") else None
    return read(fixture_bytes(name), context(name, mapping))


def expected_fixture(name: str) -> dict:
    return json.loads(fixture_text(name.replace(".jsonl", ".json").replace(".json", ".expected.json")))


def ref_dict(ref) -> dict:
    return {
        "source": ref.source,
        "line": ref.position.line,
        "column": ref.position.column,
        "path": ref.position.path,
        "sha256": ref.sha256,
    }


def problem_dict(problem) -> dict:
    return {
        "code": problem.code,
        "line": problem.place.line,
        "column": problem.place.column,
        "path": problem.place.path,
        "sha256": problem.sha256,
    }
