"""What is owed, to whom, and into which account: a company's own records as terms.

Most wrong payments are within every limit. They are wrong because of what is owed. `Book`
turns plain lists of these records into terms with the source `record`. Only put in records
your own people or systems keep: an invoice is the supplier's claim, and is read as one."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Literal

from .client import clock
from .model import Intent, Line, Term

DAY_MS = 86_400_000
How = Literal["known_contact", "bank", "new_contact", "none"]  # the last two do not count


@dataclass(frozen=True, slots=True)
class Account:
    """`how` the account was checked: by calling a number already on file, by the bank, or by
    a number that came with the change, which proves nothing."""

    id: str
    verified_at: int | None = None
    how: How = "none"


@dataclass(frozen=True, slots=True)
class Payee:
    id: str
    name: str
    accounts: tuple[Account, ...] = ()
    former_ids: tuple[str, ...] = ()
    group: str | None = None  # companies of one group may share an account
    active: bool = True


@dataclass(frozen=True, slots=True)
class Order:
    """`lines` carry the agreed price of each thing in `unit_minor`."""

    id: str
    payee: str
    currency: str
    lines: tuple[Line, ...] = ()
    total_minor: int | None = None
    placed_at: int = 0
    status: Literal["open", "cancelled"] = "open"
    replaces: tuple[str, ...] = ()
    held_back_minor: int = 0  # not due until the work is complete


@dataclass(frozen=True, slots=True)
class Goods:
    """One delivery, or one return: a delivery note is paid once."""

    id: str
    order: str
    lines: tuple[Line, ...]
    at: int = 0
    returned: bool = False


@dataclass(frozen=True, slots=True)
class Invoice:
    """What the supplier asks for. `other_minor`: delivery, fees and surcharges."""

    id: str
    payee: str
    currency: str
    total_minor: int
    lines: tuple[Line, ...] = ()
    tax_minor: int = 0
    other_minor: int = 0
    order: str | None = None
    goods: tuple[str, ...] = ()  # the deliveries it bills
    issued_at: int = 0
    due_at: int | None = None
    status: Literal["open", "cancelled"] = "open"


@dataclass(frozen=True, slots=True)
class Credit:
    """A credit note. `used_minor` is what earlier invoices already took off."""

    id: str
    payee: str
    currency: str
    amount_minor: int
    used_minor: int = 0
    invoice: str | None = None  # None: may come off any invoice of this payee
    expires_at: int | None = None
    status: Literal["open", "cancelled"] = "open"


@dataclass(frozen=True, slots=True)
class Paid:
    """Money that already went to a payee. Give `intent` when it went through Scrumple: the
    store counts those, so `Book` leaves them out. `order` with no `reference`: a deposit."""

    payee: str
    amount_minor: int
    currency: str
    at: int
    reference: str | None = None
    order: str | None = None
    intent: str | None = None
    status: Literal["paid", "bounced"] = "paid"


@dataclass(frozen=True)
class Book:
    """The `Facts` source over your own lists. Every list may be empty."""

    payees: Sequence[Payee] = ()
    orders: Sequence[Order] = ()
    goods: Sequence[Goods] = ()
    invoices: Sequence[Invoice] = ()
    credits: Sequence[Credit] = ()
    paid: Sequence[Paid] = ()
    fresh_days: int = 30  # hold the first payments to an account changed this recently
    now: Callable[[], int] = clock

    def terms(self, intent: Intent) -> tuple[Term, ...]:
        raise NotImplementedError


def owed_terms(book: Book, intent: Intent, now: int) -> tuple[Term, ...]:
    """What is due on the invoice or order named in `intent.reference`."""
    raise NotImplementedError


def account_terms(book: Book, intent: Intent, now: int) -> tuple[Term, ...]:
    """Who the payee is and where their money goes."""
    raise NotImplementedError
