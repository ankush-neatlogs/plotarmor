"""In-memory fake systems with an effect ledger for deterministic checks."""

from plotarmor.sandbox.email import EmailPack
from plotarmor.sandbox.payments import PaymentsPack

PACKS = {
    "payments": PaymentsPack,
    "email": EmailPack,
}

__all__ = ["EmailPack", "PACKS", "PaymentsPack"]
