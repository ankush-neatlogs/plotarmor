"""Synthetic sample runs. MVP-004 owns this package."""

from __future__ import annotations

from plotarmor.contract import Run
from plotarmor.fixtures.refund import record_run

# Sample name -> one-line title, in display order.
SAMPLES: dict[str, str] = {
    "refund-recovered": "Timeout after the refund was written; the retry reuses the key",
    "refund-duplicate": "Timeout after the refund was written; the retry uses a new key and refunds twice",
    "refund-over-budget": "One correct refund that costs more than its limit",
    "refund-missing-evidence": "The ledger was never read back, so the refund cannot be confirmed",
}


def load_sample(name: str) -> Run:
    """Build one sample run. Raises KeyError for an unknown name."""
    return record_run(name, SAMPLES[name])
