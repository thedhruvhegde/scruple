"""Supplier, invoice and payment lists from an accounting system's CSV export, as the records
`pay.Book` checks payments against.

What you import here becomes the truth a payment is compared with. Export it yourself from
your own system: never from a file a supplier or an agent sent."""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType

from ..pay import Account, Invoice, Paid, Payee
from ..pay.records import How
from .bank.common import bank_label, free_text, place
from .bank.table import Dates, Decimal, account, day, money, need, rows
from .model import ConnectError

# Headers read in the system's own public documentation, and where. Other systems: pass your
# own mapping. Not run against a real export.
PRESETS: Mapping[str, Mapping[str, str]] = MappingProxyType({
    # CSV export from Stripe, itemized balance report (balance_change_from_activity.itemized.7)
    # https://docs.stripe.com/reports/report-types/balance, read 2027-01-01. Money into the
    # Stripe balance is positive, so `bank.table.read` takes this with its default sign.
    "stripe_balance": MappingProxyType({
        "date": "created", "amount": "net", "currency": "currency",
        "bank_ref": "balance_transaction_id", "text": "description",
    }),
})  # fmt: skip

_SUPPLIER = ("id", "name", "account", "bank", "verified_at")
_INVOICE = ("id", "payee", "currency", "total", "line_amount", "tax", "order", "issued", "due")
_PAID = ("payee", "amount", "currency", "date", "reference", "order")


def suppliers(
    data: bytes,
    columns: Mapping[str, str],
    *,
    key: bytes,
    dates: Dates = "ymd",
    how: How = "none",
) -> tuple[Payee, ...]:
    """One supplier a row; a supplier with several accounts has several rows. `key` must be
    the one the payment reader uses, or no account will match.

    An account counts as verified only when a row has a `verified_at` date and you say `how`
    your people check them. Without both it is a number in a list, and the payment is held."""
    names: dict[str, str] = {}
    accounts: dict[str, list[Account]] = {}
    for line, row in rows(data, columns, _SUPPLIER):
        with place(f"line {line}"):
            who, name = _id(need(row, "id")), free_text(row.get("name", "")) or need(row, "id")
            if names.setdefault(who, name) != name:
                raise ConnectError("same_id_twice", "Two suppliers have one id")
            at = day(row["verified_at"], dates) if row.get("verified_at") else None
            known = accounts.setdefault(who, [])
            if (ref := account(row, key)) is not None:
                known.append(Account(ref, at, how if at is not None else "none"))
    return tuple(Payee(who, name, tuple(accounts[who])) for who, name in names.items())


def invoices(
    data: bytes,
    columns: Mapping[str, str],
    *,
    currency: str,
    dates: Dates,
    decimal: Decimal = ".",
) -> tuple[Invoice, ...]:
    """Map `total` when there is one row an invoice. Map `line_amount` when there is one row a
    line: lines with the same supplier and number are added up. `payee` must hold the same ids
    as the supplier list. Credit notes are refused: they belong in `pay.Credit`."""
    if ("total" in columns) == ("line_amount" in columns):
        raise ConnectError("bad_mapping", "Map total or line_amount, and not both")
    found: dict[tuple[str, str], Invoice] = {}
    for line, row in rows(data, columns, _INVOICE):
        with place(f"line {line}"):
            code = (row.get("currency") or currency).upper()
            field = "total" if "total" in columns else "line_amount"
            amount = money(need(row, field), code, decimal)
            tax = money(row.get("tax") or "0", code, decimal)
            new = Invoice(
                _id(need(row, "id")), _id(need(row, "payee")), code, amount, tax_minor=tax,
                order=_id(row["order"]) if row.get("order") else None,
                issued_at=day(row["issued"], dates) if row.get("issued") else 0,
                due_at=day(row["due"], dates) if row.get("due") else None,
            )  # fmt: skip
            where = (new.payee, new.id)
            found[where] = _add(found[where], new, field) if where in found else new
    if any(i.total_minor < 0 for i in found.values()):
        raise ConnectError("credit_note", "An invoice total is below zero",
                           "Take credit notes out and import them as pay.Credit")  # fmt: skip
    return tuple(found.values())


def _add(a: Invoice, b: Invoice, field: str) -> Invoice:
    if field == "total":
        raise ConnectError("same_id_twice", "The invoice is in the file twice",
                           "Map line_amount when the file has one row a line")  # fmt: skip
    if (a.currency, a.order, a.issued_at, a.due_at) != (b.currency, b.order, b.issued_at, b.due_at):
        raise ConnectError("same_id_twice", "Two lines of one invoice do not agree")
    return Invoice(a.id, a.payee, a.currency, a.total_minor + b.total_minor,
                   tax_minor=a.tax_minor + b.tax_minor, order=a.order, issued_at=a.issued_at,
                   due_at=a.due_at)  # fmt: skip


def payments(
    data: bytes,
    columns: Mapping[str, str],
    *,
    currency: str,
    dates: Dates,
    decimal: Decimal = ".",
) -> tuple[Paid, ...]:
    """Payments already made, all above zero, so an agent cannot pay the same invoice again.
    Leave out the ones that went through Scrumple: its store counts those."""
    out = []
    for line, row in rows(data, columns, _PAID):
        with place(f"line {line}"):
            code = (row.get("currency") or currency).upper()
            amount = money(need(row, "amount"), code, decimal)
            if amount < 1:
                raise ConnectError("amount", "A payment must be above zero",
                                   "Take refunds and voided payments out")  # fmt: skip
            out.append(Paid(
                _id(need(row, "payee")), amount, code, day(need(row, "date"), dates),
                reference=_id(row["reference"]) if row.get("reference") else None,
                order=_id(row["order"]) if row.get("order") else None,
            ))  # fmt: skip
    return tuple(out)


def _id(raw: str) -> str:
    """A number from your own books. One that looks like a card number is refused, because it
    would be compared, shown and signed."""
    clean = free_text(raw, limit=140)
    if bank_label(clean) != clean:
        raise ConnectError("bad_field", "An id in the file cannot be used")
    return clean
