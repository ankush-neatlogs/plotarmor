"""In-memory fake systems with an effect ledger for deterministic checks."""

from plotarmor.sandbox.payments import PaymentsPack

PACKS = {
    "payments": PaymentsPack,
}

__all__ = ["PACKS", "PaymentsPack"]
