"""In-memory fake systems with an effect ledger for deterministic checks."""

from plotarmor.sandbox.calendar import CalendarPack
from plotarmor.sandbox.database import DatabasePack
from plotarmor.sandbox.email import EmailPack
from plotarmor.sandbox.files import FilesPack
from plotarmor.sandbox.payments import PaymentsPack
from plotarmor.sandbox.search import SearchPack
from plotarmor.sandbox.tickets import TicketsPack

PACKS = {
    "payments": PaymentsPack,
    "email": EmailPack,
    "tickets": TicketsPack,
    "database": DatabasePack,
    "search": SearchPack,
    "calendar": CalendarPack,
    "files": FilesPack,
}

__all__ = [
    "CalendarPack",
    "DatabasePack",
    "EmailPack",
    "FilesPack",
    "PACKS",
    "PaymentsPack",
    "SearchPack",
    "TicketsPack",
]
