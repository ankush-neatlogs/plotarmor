"""What Python makes of the same values. `contract.test.ts` and `sampling.test.ts` compare."""

from __future__ import annotations

import json
import sys

from plotarmor.contract import TOOL_CHECKS
from plotarmor.runtime import payloads
from plotarmor.runtime.payloads import is_secret, payload
from plotarmor.runtime.runs import microusd
from plotarmor.schema import SamplingRule, sha256_of


def main() -> None:
    given = json.load(sys.stdin)
    out = {
        "payloads": [payload(value, tuple(redact)).to_dict() for value, redact in given.get("payloads", ())],
        "secret": [is_secret(name) for name in given.get("names", ())],
        "by_words": hasattr(payloads, "without_tokens"),
        "microusd": [microusd(dollars) for dollars in given.get("dollars", ())],
        "tool_checks": TOOL_CHECKS,
        "hashes": [sha256_of(value) for value in given.get("hashed", ())],
    }
    if "rules" in given:
        rules = [SamplingRule.from_dict(rule) for rule in given["rules"]]
        out["due"] = [[rule.due(run_id) for run_id in given["runs"]] for rule in rules]
        out["digests"] = [rule.digest() for rule in rules]
    json.dump(out, sys.stdout)


if __name__ == "__main__":
    main()
