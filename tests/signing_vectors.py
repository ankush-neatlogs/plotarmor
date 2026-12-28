"""Writes tests/contracts/signing.json, which the TypeScript tests read too.

    .venv/bin/python -m tests.signing_vectors

The keys are made from known numbers. They sign nothing but these tests.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

from plotarmor import certificate as c
from plotarmor import schema as s
from plotarmor.contract import Verdict
from tests.certificate_support import DAY, ORG, PROJECT, START, Project, key

PATH = Path(__file__).parent / "contracts" / "signing.json"
NOW = START + 2 * DAY


def flipped(text: str, at: int = 10) -> str:
    return text[:at] + ("B" if text[at] == "A" else "A") + text[at + 1 :]


def vectors() -> dict[str, Any]:
    project = Project()
    good, warned = project.certificate(), project.certificate(Verdict.WARN)
    signed, baseline = project.sign(good, key()), project.sign(warned, key())
    keys = c.KeyList((key().public,))
    asked = c.Revocations(ORG, PROJECT, NOW).to_dict()
    revoked = s.Revocation(ORG, PROJECT, good.assessment.assessment_id, None, NOW, "user-1", "Wrong tool.")
    last = signed.signature[-3]
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
    twin = signed.signature[:-3] + letters[letters.index(last) + 1] + "=="
    cases: list[tuple[str, dict[str, Any]]] = [
        ("a good certificate", {}),
        ("a baseline from a WARN", {"signed": "baseline"}),
        ("one letter of the content was changed", {"set": {"payload": signed.payload.replace("1.4.0", "1.4.1", 1)}}),
        ("a space was added to the content", {"set": {"payload": signed.payload + " "}}),
        ("the signature was changed", {"set": {"signature": flipped(signed.signature)}}),
        ("the last letter of the signature was changed, and base64 gives the same bytes", {"set": {"signature": twin}}),
        ("another id than in the content", {"set": {"certificate_id": "certificate-2"}}),
        ("another algorithm", {"set": {"algorithm": "none"}}),
        ("a key that the reader does not have", {"keys": c.KeyList((key(2).public,)).to_dict()}),
        ("signed by another key under this key id", {"set": {"signature": project.sign(good, key(2)).signature}}),
        ("the key was withdrawn", {"keys": keys.withdraw(key().key_id, NOW, "It leaked.").to_dict()}),
        ("it was revoked", {"revocations": {**asked, "items": [revoked.to_dict()]}}),
        ("another project names it in a revocation",
         {"revocations": {**asked, "items": [{**revoked.to_dict(), "org_id": "org-other"}]}}),
        ("nobody could be asked about revocations", {"revocations": None}),
        ("the answer about revocations is of another project", {"revocations": {**asked, "org_id": "org-other"}}),
        ("the answer about revocations is over a day old", {"revocations": {**asked, "at_ms": NOW - DAY - 1}}),
        ("the last millisecond", {"now_ms": good.expires_at_ms - 1}),
        ("the first millisecond after it", {"now_ms": good.expires_at_ms}),
        ("dated in the future", {"now_ms": good.issued_at_ms - 5 * 60 * 1000 - 1}),
    ]  # fmt: skip
    out = []
    for why, change in cases:
        base = baseline if change.get("signed") == "baseline" else signed
        now = change.get("now_ms", NOW)
        given = change.get("revocations", {**asked, "at_ms": now})
        answer = c.verify(
            {**base.to_dict(), **change.get("set", {})},
            c.KeyList.from_dict(change.get("keys", keys.to_dict())),
            now,
            None if given is None else c.Revocations.from_dict(given),
        )
        case = {"why": why, "signed": change.get("signed", "certificate"), "set": change.get("set", {}), "now_ms": now,
                "keys": change.get("keys"), "revocations": given, "state": answer.state.value}  # fmt: skip
        out.append(case)
    return {
        "about": "Take `signed` from `certificate` or `baseline`, put in the fields of `set`, and verify it with "
        "`keys` (null: those at the top), `now_ms` and `revocations` (null: nobody could be asked). "
        "The signature covers the UTF-8 bytes of `payload`.",
        "keys": keys.to_dict(),
        "certificate": signed.to_dict(),
        "baseline": baseline.to_dict(),
        "signature_hex": base64.b64decode(signed.signature).hex(),
        "cases": out,
    }


if __name__ == "__main__":
    PATH.write_text(json.dumps(vectors(), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
