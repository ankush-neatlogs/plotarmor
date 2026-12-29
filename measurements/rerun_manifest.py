"""Durable, offline evidence for benchmark reruns.

The manifest is written before a benchmark child starts. It binds a resume to the
same plan, code trees, selections, settings, caps, and ledger files.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import tempfile
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

SCHEMA = "plotarmor.bench-rerun/v1"
MANIFEST_ENV = "PLOTARMOR_BENCH_MANIFEST"
UNIT_ENV = "PLOTARMOR_BENCH_UNIT"
_HASH = 64
_COMMIT = 40
_STATES = frozenset(("planned", "pending", "running", "completed", "stopped"))


class ManifestError(ValueError):
    """The rerun evidence is absent, invalid, or conflicts with the saved run."""


class LegacyLedgerError(ManifestError):
    """A ledger predates durable reserve and settle records."""


def manifest_path(root: Path, name: str) -> Path:
    """Return the durable manifest path for one run name."""
    if not name or Path(name).name != name or name in (".", ".."):
        raise ManifestError("the rerun name must be one path component")
    return root.resolve() / "plotarmor.bench-rerun" / "v1" / f"{name}.json"


def sha256_json(value: Any) -> str:
    """Hash a JSON value with stable bytes."""
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(data).hexdigest()


def command_sha256(arguments: Sequence[Any]) -> str:
    """Hash one dispatch command after removing its temporary model config path."""
    normalized = list(arguments)
    if "--config" in normalized:
        index = normalized.index("--config")
        if index + 1 < len(normalized):
            normalized[index + 1] = "PINNED_MODEL_CONFIG"
    return hashlib.sha256(json.dumps(normalized, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).hexdigest()


def _required_text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ManifestError(f"missing immutable evidence: {name}")
    return value


def _hash(value: Any, name: str) -> str:
    value = _required_text(value, name)
    if len(value) != _HASH or any(char not in "0123456789abcdef" for char in value):
        raise ManifestError(f"invalid immutable evidence: {name}")
    return value


def _commit(value: Any, name: str) -> str:
    value = _required_text(value, name)
    if len(value) != _COMMIT or any(char not in "0123456789abcdef" for char in value):
        raise ManifestError(f"invalid immutable evidence: {name}")
    return value


def _immutable(value: Mapping[str, Any]) -> dict[str, Any]:
    required = ("plan_sha256", "external", "plotarmor", "selection", "declarations", "model", "provider", "caps", "ledgers")
    if any(name not in value for name in required):
        missing = next(name for name in required if name not in value)
        raise ManifestError(f"missing immutable evidence: {missing}")
    external = value["external"]
    if not isinstance(external, Mapping):
        raise ManifestError("missing immutable evidence: external")
    external = dict(external)
    external["benchmark_commit"] = _commit(external.get("benchmark_commit"), "external.benchmark_commit")
    for name in ("benchmark_tree_sha256", "tasks_sha256", "declarations_sha256"):
        if name in external and external[name] is not None:
            external[name] = _hash(external[name], f"external.{name}")
    product = value["plotarmor"]
    if not isinstance(product, Mapping):
        raise ManifestError("missing immutable evidence: plotarmor")
    trees = product.get("trees")
    if not isinstance(trees, Mapping) or not trees:
        raise ManifestError("missing immutable evidence: plotarmor.trees")
    frozen_trees = {str(name): _hash(tree, f"plotarmor.trees.{name}") for name, tree in trees.items()}
    product = {"commit": _commit(product.get("commit"), "plotarmor.commit"), "trees": frozen_trees}
    if "src/plotarmor/shield" not in frozen_trees:
        raise ManifestError("missing immutable evidence: plotarmor Shield tree")
    selection = value["selection"]
    if not isinstance(selection, Mapping) or not selection:
        raise ManifestError("missing immutable evidence: selection")
    selection = json.loads(json.dumps(selection, sort_keys=True))
    selection_hash = value.get("selection_sha256", sha256_json(selection))
    _hash(selection_hash, "selection_sha256")
    declarations = value["declarations"]
    if not isinstance(declarations, Mapping) or not declarations:
        raise ManifestError("missing immutable evidence: declarations")
    declarations = json.loads(json.dumps(declarations, sort_keys=True))
    for name, declaration in declarations.items():
        if not isinstance(declaration, Mapping):
            raise ManifestError(f"invalid immutable evidence: declarations.{name}")
        _required_text(declaration.get("version"), f"declarations.{name}.version")
        _hash(declaration.get("sha256"), f"declarations.{name}.sha256")
    model = value["model"]
    provider = value["provider"]
    if not isinstance(model, Mapping) or not model:
        raise ManifestError("missing immutable evidence: model")
    if not isinstance(provider, Mapping) or not provider:
        raise ManifestError("missing immutable evidence: provider")
    caps = value["caps"]
    if not isinstance(caps, Mapping) or not caps:
        raise ManifestError("missing immutable evidence: caps")
    for name, cap in caps.items():
        if isinstance(cap, bool) or not isinstance(cap, (int, float)) or not math.isfinite(float(cap)) or cap < 0:
            raise ManifestError(f"invalid immutable evidence: caps.{name}")
    ledgers = value["ledgers"]
    if not isinstance(ledgers, Mapping) or not ledgers:
        raise ManifestError("missing immutable evidence: ledgers")
    ledgers = {str(name): str(Path(_required_text(path, f"ledgers.{name}")).resolve()) for name, path in ledgers.items()}
    return {
        "plan_sha256": _hash(value["plan_sha256"], "plan_sha256"),
        "external": external,
        "plotarmor": product,
        "selection": selection,
        "selection_sha256": selection_hash,
        "declarations": declarations,
        "model": json.loads(json.dumps(model, sort_keys=True)),
        "provider": json.loads(json.dumps(provider, sort_keys=True)),
        "caps": json.loads(json.dumps(caps, sort_keys=True)),
        "ledgers": ledgers,
    }


def _binding_units(units: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [{"id": unit["id"], "command_sha256": unit["command_sha256"], "status": "pending"} for unit in units]


def _read(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError) as error:
        raise ManifestError(f"cannot read rerun manifest {path}: {error}") from error
    if not isinstance(data, dict) or data.get("schema_version") != SCHEMA:
        raise ManifestError(f"{path} is not a {SCHEMA} manifest")
    lifecycle = data.get("lifecycle")
    if not isinstance(lifecycle, dict) or lifecycle.get("state") not in _STATES:
        raise ManifestError(f"{path} has an invalid lifecycle state")
    units = data.get("units")
    if not isinstance(units, list) or not units or any(
        not isinstance(unit, dict)
        or unit.get("status") not in {"pending", "running", "completed", "stopped"}
        or not isinstance(unit.get("id"), str)
        or not isinstance(unit.get("command_sha256"), str)
        or len(unit["command_sha256"]) != _HASH
        or any(char not in "0123456789abcdef" for char in unit["command_sha256"])
        for unit in units
    ):
        raise ManifestError(f"{path} has invalid dispatch units")
    immutable = data.get("immutable")
    if not isinstance(immutable, Mapping):
        raise ManifestError(f"{path} has invalid immutable evidence")
    try:
        _immutable(immutable)
    except ManifestError as error:
        raise ManifestError(f"{path} has invalid immutable evidence: {error}") from error
    resume_binding = data.get("resume_binding")
    if resume_binding != sha256_json({"immutable": immutable, "units": _binding_units(units)}):
        raise ManifestError(f"{path} has an invalid resume binding")
    return data


def _atomic_write(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
            temporary = Path(file.name)
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    except OSError as error:
        try:
            temporary.unlink(missing_ok=True)
        except UnboundLocalError:
            pass
        raise ManifestError(f"cannot write rerun manifest {path}: {error}") from error


def _units(commands: Mapping[str, Sequence[Any]]) -> list[dict[str, Any]]:
    found = []
    for side in sorted(commands):
        for number, command in enumerate(commands[side]):
            arguments = list(getattr(command, "arguments", command))
            if "--config" in arguments:
                index = arguments.index("--config")
                if index + 1 < len(arguments):
                    arguments[index + 1] = "PINNED_MODEL_CONFIG"
            found.append(
                {
                    "id": f"{side}:{number}",
                    "command_sha256": command_sha256(arguments),
                    "status": "pending",
                }
            )
    if not found:
        raise ManifestError("missing immutable evidence: dispatch units")
    return found


class Manifest:
    """Own one atomic manifest and its lifecycle transitions."""

    def __init__(self, path: Path, data: dict[str, Any]) -> None:
        self.path, self.data, self._lock = path, data, threading.RLock()

    @classmethod
    def prepare(cls, path: Path, immutable: Mapping[str, Any], commands: Mapping[str, Sequence[Any]]) -> Manifest:
        frozen = _immutable(immutable)
        units = _units(commands)
        binding = sha256_json({"immutable": frozen, "units": _binding_units(units)})
        if path.exists():
            data = _read(path)
            saved = data.get("immutable")
            if not isinstance(saved, Mapping) or sha256_json(saved) != sha256_json(frozen):
                raise ManifestError("resume refused: immutable rerun evidence changed")
            if data.get("resume_binding") != binding:
                raise ManifestError("resume refused: plan or dispatch units changed")
            saved_units = data.get("units")
            if not isinstance(saved_units, list) or [item.get("id") for item in saved_units] != [item["id"] for item in units]:
                raise ManifestError("resume refused: dispatch units changed")
            return cls(path, data)
        data = {
            "schema_version": SCHEMA,
            "immutable": frozen,
            "resume_binding": binding,
            "units": units,
            "resume_units": [unit["id"] for unit in units],
            "lifecycle": {"state": "planned", "stop_reason": None},
            "reconciliation": {"status": "not_assessed", "reason": "missing usage or charge evidence"},
            "reservations": [],
        }
        _atomic_write(path, data)
        return cls(path, data)

    def _save(self) -> None:
        _atomic_write(self.path, self.data)

    def state(self) -> str:
        return str(self.data["lifecycle"]["state"])

    def begin(self, unit_id: str) -> None:
        with self._lock:
            unit = self._unit(unit_id)
            if unit["status"] == "completed":
                return
            unit["status"] = "running"
            self.data["lifecycle"] = {"state": "running", "stop_reason": None}
            self._save()

    def finish(self, unit_id: str, code: int) -> None:
        with self._lock:
            unit = self._unit(unit_id)
            if code == 0:
                unit["status"] = "completed"
            else:
                unit["status"] = "stopped"
            self._refresh()

    def stop(self, reason: str) -> None:
        with self._lock:
            for unit in self.data["units"]:
                if unit["status"] == "running":
                    unit["status"] = "stopped"
            self.data["lifecycle"] = {"state": "stopped", "stop_reason": _required_text(reason, "stop_reason")}
            self.data["resume_units"] = [unit["id"] for unit in self.data["units"] if unit["status"] != "completed"]
            self._save()

    def _refresh(self) -> None:
        if all(unit["status"] == "completed" for unit in self.data["units"]):
            self.data["lifecycle"] = {"state": "completed", "stop_reason": None}
            self.data["resume_units"] = []
        else:
            self.data["lifecycle"] = {"state": "running", "stop_reason": None}
            self.data["resume_units"] = [unit["id"] for unit in self.data["units"] if unit["status"] != "completed"]
        self._save()

    def _unit(self, unit_id: str) -> dict[str, Any]:
        for unit in self.data["units"]:
            if unit["id"] == unit_id:
                return unit
        raise ManifestError(f"unknown rerun unit: {unit_id}")

    def pending(self) -> set[str]:
        return {unit["id"] for unit in self.data["units"] if unit["status"] != "completed"}

    def record_reservation(self, reservation_id: str) -> None:
        """Persist one provider reservation identity without inventing provider data."""
        reservation_id = _required_text(reservation_id, "reservation_id")
        with self._lock:
            reservations = self.data.setdefault("reservations", [])
            if reservation_id in reservations:
                raise ManifestError("reservation ID already recorded")
            reservations.append(reservation_id)
            self._save()



    def reconcile(self, usage_paths: Mapping[str, Path] | None = None) -> dict[str, Any]:
        """Reconcile stored charge and provider usage evidence without any provider call."""
        if not usage_paths:
            result = {"status": "not_assessed", "reason": "missing usage or charge evidence"}
        else:
            from measurements.reconcile_usage import reconcile

            findings: list[dict[str, Any]] = []
            for name, ledger in self.data["immutable"]["ledgers"].items():
                usage = usage_paths.get(name)
                if usage is None or not Path(usage).is_file() or not Path(ledger).is_file():
                    result = {"status": "not_assessed", "reason": "missing usage or charge evidence"}
                    break
                report = reconcile(Path(ledger), Path(usage))
                findings.extend(report["findings"])
            else:
                result = {"status": "accepted" if not findings else "not_assessed", "findings": findings}
                if findings:
                    codes = sorted({str(finding.get("code", "unknown")) for finding in findings})
                    result["reason"] = f"offline reconciliation: {', '.join(codes)}"
        with self._lock:
            self.data["reconciliation"] = result
            self._save()
        return result


def validate_ledgers(paths: Mapping[str, Path], *, resume: bool) -> None:
    """Refuse legacy or conflicting ledger records before a resumed dispatch."""
    seen: dict[str, str] = {}
    for name, path in paths.items():
        if not path.exists():
            if resume:
                raise ManifestError(f"resume refused: missing ledger {path}")
            continue
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeError) as error:
            raise ManifestError(f"cannot read ledger {path}: {error}") from error
        for number, line in enumerate(lines, 1):
            try:
                record = json.loads(line)
            except ValueError as error:
                raise ManifestError(f"invalid ledger {path} line {number}") from error
            if not isinstance(record, Mapping) or "kind" not in record:
                raise LegacyLedgerError(f"legacy ledger {path} line {number}; reconcile before reuse")
            kind, reservation = record.get("kind"), record.get("reservation")
            if kind not in ("reserve", "settle") or not isinstance(reservation, str) or not reservation.strip():
                raise ManifestError(f"conflicting ledger evidence {path} line {number}")
            previous = seen.setdefault(reservation, name)
            if previous != name:
                raise ManifestError(f"reservation {reservation} appears in conflicting ledgers")


def accept_result(path: Path, usage_paths: Mapping[str, Path] | None = None) -> dict[str, Any]:
    """Accept only a completed run with complete offline usage and charge evidence."""
    if not path.is_file():
        return {"status": "not_assessed", "reason": "missing rerun manifest"}
    manifest = Manifest(path, _read(path))
    if manifest.state() != "completed":
        result = {"status": "not_assessed", "reason": "rerun did not complete"}
        manifest.data["reconciliation"] = result
        manifest._save()
        return result
    return manifest.reconcile(usage_paths)


def bound_environment(manifest: Manifest, unit_id: str) -> dict[str, str]:
    """Bind a child process to the manifest unit that measurements.start opened."""
    manifest._unit(unit_id)
    return {MANIFEST_ENV: str(manifest.path.resolve()), UNIT_ENV: unit_id}


def require_bound(benchmark: str, command: Sequence[Any] | None = None) -> Manifest:
    """Refuse a benchmark run that did not come through measurements.start."""
    raw_path = os.environ.get(MANIFEST_ENV)
    unit_id = os.environ.get(UNIT_ENV)
    if not raw_path or not unit_id:
        raise ManifestError(f"{benchmark} must start through measurements.start with a bound rerun manifest")
    manifest = Manifest(Path(raw_path), _read(Path(raw_path)))
    immutable = manifest.data.get("immutable")
    selection = immutable.get("selection") if isinstance(immutable, Mapping) else None
    if not isinstance(selection, Mapping) or selection.get("benchmark") != benchmark:
        raise ManifestError(f"bound rerun manifest is not for {benchmark}")
    unit = manifest._unit(unit_id)
    if command is not None and command_sha256(command) != unit.get("command_sha256"):
        raise ManifestError(f"bound rerun manifest unit {unit_id} does not match the started command")
    if manifest.state() != "running" or unit.get("status") != "running":
        raise ManifestError(f"bound rerun manifest unit {unit_id} is not running")
    return manifest


def find_manifest(root: Path, benchmark: str, name: str | None = None) -> Path | None:
    """Find one matching durable manifest in the run folder or its parents."""
    found: list[Path] = []
    for parent in (root.resolve(), *root.resolve().parents):
        folder = parent / "plotarmor.bench-rerun" / "v1"
        if not folder.is_dir():
            continue
        for path in sorted(folder.glob("*.json")):
            try:
                data = _read(path)
                immutable = data.get("immutable")
                selection = immutable.get("selection") if isinstance(immutable, Mapping) else None
            except ManifestError as error:
                raise ManifestError(f"invalid rerun manifest {path}: {error}") from error
            if not isinstance(selection, Mapping) or selection.get("benchmark") != benchmark:
                continue
            if name is not None and selection.get("model") != name and path.stem != name:
                continue
            found.append(path)
    unique = list(dict.fromkeys(found))
    if len(unique) > 1:
        raise ManifestError(f"conflicting rerun manifests for {benchmark}: {', '.join(map(str, unique))}")
    return unique[0] if unique else None


def accept_report(
    root: Path,
    benchmark: str,
    name: str | None = None,
    usage_paths: Mapping[str, Path] | None = None,
) -> dict[str, Any]:
    """Reconcile a report's durable manifest before a live result is accepted."""
    path = find_manifest(root, benchmark, name)
    if path is None:
        return {"status": "not_assessed", "reason": "missing rerun manifest"}
    result = accept_result(path, usage_paths)
    if result.get("reason") == "rerun did not complete":
        raise ManifestError(str(result["reason"]))
    return result


def spend_note(result: Mapping[str, Any]) -> str | None:
    """Describe why spend evidence cannot support a number."""
    if result.get("status") == "accepted":
        return None
    return f"spend not assessed: {result.get('reason', 'missing usage or charge evidence')}"


reconcile_result = accept_result
