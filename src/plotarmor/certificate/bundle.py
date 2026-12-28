"""The evidence bundle: a certificate with every record that it rests on, in one directory or zip.

    certificate.json         the signed certificate
    report.md                the same for people
    events/HASH.jsonl        all events of one run, one on each line
    records/KIND-HASH.json   every other record that is cited
    manifest.json            the hash of each file, signed

A reader needs this format and the issuer's public keys, and nothing else. Files are named after the
hash of what they hold, because an id may be any text.
"""

from __future__ import annotations

import base64
import hashlib
import io
import os
import struct
import zipfile
import zlib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from plotarmor.certificate.evidence import KINDS, Assessed, Evidence, Integrity, record_id
from plotarmor.certificate.keys import KeyList, Signer
from plotarmor.certificate.policy import Policy
from plotarmor.certificate.report import report
from plotarmor.certificate.sign import Expected, Revocations, is_signed, verify
from plotarmor.contract import Verdict, canonical_json, loads
from plotarmor.schema import (
    Certificate,
    ClaimResult,
    ContractError,
    Event,
    RecordType,
    SignedCertificate,
    Verification,
    decide,
)
from plotarmor.schema.base import Record, Sha256

CERTIFICATE, REPORT, MANIFEST = "certificate.json", "report.md", "manifest.json"
MAX_BYTES = 512 * 1024 * 1024
MAX_FILES = 65_000  # a plain zip can hold 65,535


@dataclass(frozen=True, slots=True)
class Manifest(Record):
    certificate_sha256: Sha256
    files: dict[str, Sha256]
    schema_version: Literal["plotarmor.bundle/v1"] = "plotarmor.bundle/v1"


@dataclass(frozen=True, slots=True)
class BundleCheck:
    """`verdict` is what the evidence in the bundle supports. `problems` is empty only if every byte is
    the one that was signed and every reference leads to its record."""

    verification: Verification
    verdict: Verdict
    problems: tuple[str, ...]

    @property
    def certified(self) -> bool:
        return self.verification.certified and self.verdict is Verdict.PASS and not self.problems

    @property
    def sound(self) -> bool:
        """The bundle is whole and its certificate or baseline is usable. A baseline is sound and still
        not certified."""
        return self.verification.usable and not self.problems


def build(signed: SignedCertificate, evidence: Evidence, signer: Signer) -> dict[str, bytes]:
    """The files of the bundle. It is refused if a single record is missing or was changed."""
    certificate = signed.certificate()
    files = {
        CERTIFICATE: canonical_json(signed.to_dict()).encode(),
        REPORT: report(certificate).encode(),
    }
    refs = [
        ref for claim in certificate.assessment.claims for check in claim.checks for ref in check.evidence
    ]
    runs = dict.fromkeys(certificate.assessment.run_ids)
    for ref in refs:
        if ref.run_id is not None:
            runs.setdefault(ref.run_id)
        if ref.record_type is not RecordType.EVENT:
            record = evidence.record(ref.record_type, ref.record_id)
            if record is None:
                raise ContractError("evidence", f"{ref.record_type} {ref.record_id} is not stored")
            for run_id in record.get("run_ids", ()):
                runs.setdefault(run_id)
            text = canonical_json(record).encode()
            files[f"records/{ref.record_type}-{_sha(text)}.json"] = text
    needed, waiting = set(runs), list(runs)
    while waiting:
        run_id = waiting.pop(0)
        lines: list[str] = []
        while (event := evidence.event(run_id, len(lines) + 1)) is not None:
            lines.append(canonical_json(event))
            child = event["body"].get("child_run_id")
            if child is not None and child not in runs:
                runs[child] = None
                waiting.append(child)
        if not lines and run_id in needed:
            raise ContractError("evidence", f"the events of {run_id} are not stored")
        if not lines:
            continue  # a sub-agent that nothing refers to. The record of its parent names the gap
        text = "\n".join(lines).encode()
        files[f"events/{_sha(text)}.jsonl"] = text
    manifest = Manifest(_sha(files[CERTIFICATE]), {name: _sha(data) for name, data in files.items()})
    payload = canonical_json(manifest.to_dict())
    signature = base64.b64encode(signer.sign(payload.encode())).decode()
    envelope = {"algorithm": "ed25519", "key_id": signer.key_id, "payload": payload, "signature": signature}
    files[MANIFEST] = canonical_json(envelope).encode()
    broken = _broken(certificate, _supported(certificate, BundledEvidence(files)))
    if broken:
        raise ContractError("evidence", "; ".join(broken[:5]))
    return files


def write_directory(files: Mapping[str, bytes], path: str | os.PathLike[str]) -> None:
    """Into a new directory. An existing one is refused, because its other files would stay."""
    root = Path(path)
    root.mkdir(parents=True)
    for name, data in files.items():
        file = root / name
        file.parent.mkdir(exist_ok=True)
        file.write_bytes(data)


def write_zip(files: Mapping[str, bytes], path: str | os.PathLike[str]) -> None:
    """The same files always give the same bytes."""
    with open(path, "xb") as out:
        out.write(pack(files))


def read(path: str | os.PathLike[str]) -> dict[str, bytes]:
    """The files of a directory or zip, in memory: nothing from a zip is written to disk."""
    root = Path(path)
    if root.is_dir():
        files: dict[str, bytes] = {}
        size = 0
        for file in sorted(root.rglob("*")):
            name = file.relative_to(root).as_posix()
            if file.is_symlink():
                raise ContractError(name, "is a link, and a bundle holds only files")
            if file.is_file():
                size += file.stat().st_size
                if size > MAX_BYTES or len(files) >= MAX_FILES:
                    raise ContractError("bundle", "is too large")
                files[name] = file.read_bytes()
        return files
    if root.stat().st_size > MAX_BYTES:
        raise ContractError("bundle", "is too large")
    data = root.read_bytes()
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            items = archive.infolist()
            # Ours are not compressed, so a small file cannot turn into a huge one.
            if any(item.compress_type != zipfile.ZIP_STORED for item in items):
                raise ContractError("bundle", _REPACKED)
            if sum(item.file_size for item in items) > MAX_BYTES:
                raise ContractError("bundle", "is too large")
            files = {item.filename: archive.read(item) for item in items}
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, ValueError, EOFError, OSError) as exc:
        if isinstance(exc, ContractError):
            raise
        raise ContractError("bundle", f"is not a zip file that can be read: {exc}") from None
    if pack(files) != data:
        raise ContractError("bundle", _REPACKED)
    return files


_REPACKED = (
    "is not the zip that PlotArmor wrote. It was changed, or packed again by another program. "
    "If you trust how it was packed, unpack it and check the directory"
)


def check(
    files: Mapping[str, bytes],
    keys: KeyList,
    now_ms: int,
    revocations: Revocations | None,
    expected: Expected | None = None,
) -> BundleCheck:
    """Check everything in a bundle with nothing but the issuer's keys."""
    verification = verify(files.get(CERTIFICATE, b""), keys, now_ms, revocations, expected)
    problems = _manifest_problems(files, keys)
    try:
        certificate = SignedCertificate.from_dict(loads(files.get(CERTIFICATE, b""))).certificate()
        supported = _supported(certificate, BundledEvidence(files))
    except ContractError as exc:
        return BundleCheck(verification, Verdict.BLOCK, (*problems, str(exc)))
    return BundleCheck(verification, decide(supported), (*problems, *_broken(certificate, supported)))


def _manifest_problems(files: Mapping[str, bytes], keys: KeyList) -> list[str]:
    try:
        envelope = loads(files.get(MANIFEST, b""))
        if not isinstance(envelope, dict) or set(envelope) != {"algorithm", "key_id", "payload", "signature"}:
            raise ContractError(MANIFEST, "is missing or incomplete")
        if canonical_json(envelope).encode() != files[MANIFEST] or envelope["algorithm"] != "ed25519":
            raise ContractError(MANIFEST, "was changed")
        if not all(isinstance(value, str) for value in envelope.values()):
            raise ContractError(MANIFEST, "was changed")
        key = keys.find(envelope["key_id"])
        if key is None or key.withdrawn_at_ms is not None:
            raise ContractError(MANIFEST, "is signed with a key that is unknown or was withdrawn")
        if not is_signed(envelope["payload"], envelope["signature"], key.raw()):
            raise ContractError(MANIFEST, "is not what was signed")
        manifest = Manifest.from_dict(loads(envelope["payload"]))
    except ContractError as exc:
        return [str(exc)]
    found = {name: _sha(data) for name, data in files.items() if name != MANIFEST}
    problems = [f"{name} is missing" for name in sorted(manifest.files.keys() - found.keys())]
    problems += [f"{name} does not belong to the bundle" for name in sorted(found.keys() - manifest.files.keys())]
    problems += [
        f"{name} was changed"
        for name in sorted(found.keys() & manifest.files.keys())
        if found[name] != manifest.files[name]
    ]
    if found.get(CERTIFICATE) != manifest.certificate_sha256:
        problems.append(f"{MANIFEST} is for another certificate")
    return problems


class BundledEvidence:
    """The records in a bundle. Each is read as strictly as when it was first stored."""

    def __init__(self, files: Mapping[str, bytes]) -> None:
        self._events: dict[tuple[str, int], dict[str, Any]] = {}
        self._records: dict[tuple[RecordType, str], dict[str, Any]] = {}
        for name, data in files.items():
            folder, _, rest = name.partition("/")
            if folder == "events":
                for number, line in enumerate(data.split(b"\n"), 1):
                    event = Event.from_dict(loads(line)).to_dict()
                    if event["seq"] != number:
                        raise ContractError(name, "skips or repeats an event")
                    self._add(self._events, (event["run_id"], number), event, name)
            elif folder == "records":
                text = rest.partition("-")[0]
                if text not in KINDS:
                    raise ContractError(name, "is no kind of record that can be evidence")
                kind = RecordType(text)
                record = KINDS[kind].from_dict(loads(data)).to_dict()
                self._add(self._records, (kind, record_id(kind, record)), record, name)

    @staticmethod
    def _add(into: dict[Any, dict[str, Any]], key: Any, record: dict[str, Any], name: str) -> None:
        if key in into:
            raise ContractError(name, "holds a record that is in the bundle twice")
        into[key] = record

    def event(self, run_id: str, seq: int) -> dict[str, Any] | None:
        return self._events.get((run_id, seq))

    def record(self, kind: RecordType, record_id: str) -> dict[str, Any] | None:
        return self._records.get((kind, record_id))


def _supported(certificate: Certificate, evidence: Evidence) -> list[ClaimResult]:
    """The claims of the certificate, as far as this evidence supports them."""
    about = certificate.assessment
    tools = {tool.name: tool.definition_sha256 for tool in about.tools}
    policy = Policy.from_dict(about.limits)
    integrity = Integrity(
        evidence,
        Assessed(
            about.org_id, about.project_id, about.plane, about.agent, tools, frozenset(about.run_ids),
            policy.set_at_ms,
        ),
    )  # fmt: skip
    return [integrity.claim(claim.claim, claim.checks) for claim in about.claims]


def _broken(certificate: Certificate, supported: list[ClaimResult]) -> list[str]:
    before = [check for claim in certificate.assessment.claims for check in claim.checks]
    after = [check for claim in supported for check in claim.checks]
    pairs = [(old, new) for old, new in zip(before, after, strict=True) if old != new]
    return list(dict.fromkeys(f"{old.check}: {text}" for old, new in pairs for text in new.missing))


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def pack(files: Mapping[str, bytes]) -> bytes:
    """A zip without compression, times or other extras. `zipfile` writes a few bytes differently in
    each Python version, and then a changed byte could not be told from another version."""
    if len(files) > MAX_FILES or sum(map(len, files.values())) > MAX_BYTES:
        raise ContractError("bundle", "is too large")
    body, directory = bytearray(), bytearray()
    for name, data in sorted(files.items()):
        text = name.encode()
        # Version 2.0, the flag for UTF-8 names, no compression, and 1980-01-01 as the date.
        common = struct.pack(
            "<HHHHHIIIHH", 20, 0x800, 0, 0, 0x21, zlib.crc32(data), len(data), len(data), len(text), 0
        )
        directory += b"PK\x01\x02" + struct.pack("<H", 20) + common
        directory += struct.pack("<HHHII", 0, 0, 0, 0, len(body)) + text
        body += b"PK\x03\x04" + common + text + data
    count = len(files)
    end = struct.pack("<HHHHIIH", 0, 0, count, count, len(directory), len(body), 0)
    return bytes(body + directory + b"PK\x05\x06" + end)
