"""In-memory fake systems with an effect ledger for deterministic checks."""

from plotarmor.sandbox.database import DatabasePack
from plotarmor.sandbox.email import EmailPack
from plotarmor.sandbox.payments import PaymentsPack
from plotarmor.sandbox.tickets import TicketsPack

PACKS = {
    "payments": PaymentsPack,
    "email": EmailPack,
    "tickets": TicketsPack,
    "database": DatabasePack,
}

__all__ = ["DatabasePack", "EmailPack", "PACKS", "PaymentsPack", "TicketsPack"]
