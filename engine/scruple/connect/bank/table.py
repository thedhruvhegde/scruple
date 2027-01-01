"""CSV files with a column mapping: statements here, and the plumbing `books.py` uses too.

`columns` maps our field names to the headers in the file. Nothing is guessed about dates
and amounts: 03/04 is March or April, and 1,234 is a thousand or a bit over one."""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable, Iterator, Mapping
from types import MappingProxyType
from typing import Literal

from ...pay import BankEntry
from ..model import ConnectError
from ..wire import account_ref, currency, major
from .common import (
    MAX_BYTES,
    MAX_ROWS,
    bank_label,
    destination,
    free_text,
    invoice_in,
    moment,
    place,
    with_ids,
)

Dates = Literal["ymd", "dmy", "mdy"]
Decimal = Literal[".", ","]
FIELDS = (
    "date", "amount", "debit", "credit", "currency", "reference", "bank_ref", "payee", "account",
    "bank", "own_account", "text",
)  # fmt: skip
# CSV export from Stripe, itemized balance report (balance_change_from_activity.itemized.7).
# https://docs.stripe.com/reports/report-types/balance, read 2027-01-01. Not run on a real one.
STRIPE_BALANCE: Mapping[str, str] = MappingProxyType({
    "date": "created", "amount": "net", "currency": "currency",
    "bank_ref": "balance_transaction_id", "text": "description",
})  # fmt: skip
_DATE = re.compile(r"([0-9]{1,4})[-/.]([0-9]{1,2})[-/.]([0-9]{1,4})(?:[T ][0-9:.]{4,15}Z?)?")
_AMOUNT = re.compile(r"(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.[0-9]+)?")


def rows(
    data: bytes, columns: Mapping[str, str], known: Iterable[str]
) -> Iterator[tuple[int, dict[str, str]]]:
    """Each row as our fields, with the line it ends on. Columns nobody mapped are dropped
    unread: an export often has more in it than we should hold."""
    if unknown := set(columns) - set(known):
        raise ConnectError("bad_mapping", f"There is no field called {min(unknown)}")
    if len(data) > MAX_BYTES:
        raise ConnectError("too_large", f"The file is over {MAX_BYTES} bytes")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ConnectError("bad_text", "The file is not UTF-8", "Save it as CSV UTF-8") from None
    top = text.split("\n", 1)[0]
    mark = max(",;\t", key=top.count)
    table = csv.reader(io.StringIO(text, newline=""), delimiter=mark, strict=True)
    try:
        header = [h.strip() for h in next(table, [])]
        if len(set(columns.values())) != len(columns):
            raise ConnectError("bad_mapping", "Two fields are mapped to one column")
        for ours, theirs in columns.items():
            if (n := header.count(theirs)) != 1:
                raise ConnectError("bad_header", f"The column for {ours} is "
                                   + ("not in the first line" if n == 0 else "there twice"),
                                   "The first line must hold the column names")  # fmt: skip
        where = {ours: header.index(theirs) for ours, theirs in columns.items()}
        for n, row in enumerate(table):
            if n >= MAX_ROWS:
                raise ConnectError("too_large", f"The file has over {MAX_ROWS} rows")
            if not any(cell.strip() for cell in row):
                continue
            if len(row) != len(header):
                raise ConnectError("bad_row", f"line {table.line_num}: The row has {len(row)} "
                                   f"cells and the first line has {len(header)}")  # fmt: skip
            yield table.line_num, {ours: row[i].strip() for ours, i in where.items()}
    except csv.Error:
        raise ConnectError("bad_csv", "The file is not valid CSV") from None


def need(row: Mapping[str, str], name: str) -> str:
    if not row.get(name):
        raise ConnectError("missing_field", f"The {name.replace('_', ' ')} is empty",
                           "Delete total and note rows before importing")  # fmt: skip
    return row[name]


def day(raw: str, order: Dates) -> int:
    m = _DATE.fullmatch(raw)
    if m is None or order not in ("ymd", "dmy", "mdy"):
        raise ConnectError("bad_date", "A date is not written in the order you gave")
    part = dict(zip(order, m.groups()[:3], strict=True))
    year = "20" + part["y"] if len(part["y"]) == 2 else part["y"]
    return moment(f"{year}-{part['m']:0>2}-{part['d']:0>2}")


def money(raw: str, code: str, decimal: Decimal = ".") -> int:
    """A spreadsheet amount to minor units, exactly. Minus or brackets make it negative."""
    plain = raw.replace(" ", "").replace("\u00a0", "")
    minus = plain[:1] in ("-", "(")
    if plain[:1] == "(" and plain[-1:] == ")":
        plain = plain[1:-1]
    elif plain[:1] in ("-", "+"):
        plain = plain[1:]
    if decimal == ",":
        plain = plain.translate({ord(","): ".", ord("."): ","})
    if not _AMOUNT.fullmatch(plain):
        raise ConnectError("amount", "An amount is not written the way you said",
                           "Say which mark is the decimal one")  # fmt: skip
    whole, _, part = plain.replace(",", "").partition(".")
    n = major((whole.lstrip("0") or "0") + (f".{part}" if part else ""), currency(code))
    return -n if minus else n


def account(row: Mapping[str, str], key: bytes) -> str | None:
    return destination(row["account"], key, row.get("bank", "")) if row.get("account") else None


def read(
    data: bytes,
    columns: Mapping[str, str],
    *,
    key: bytes,
    currency: str,
    dates: Dates,
    decimal: Decimal = ".",
    out: Literal["negative", "positive"] = "negative",
    payees: Mapping[str, str] | None = None,
) -> tuple[BankEntry, ...]:
    """A bank or card statement. Map `date` and either `amount` or both `debit` and `credit`.
    `out` says which sign money leaving has in the `amount` column: banks mostly write it as
    negative, card exports often as positive. `currency` is for rows with no currency column.

    `payee`, `account` and `bank` (its routing number or BIC) are the other side's."""
    if ("amount" in columns) == bool({"debit", "credit"} & set(columns)):
        raise ConnectError("bad_mapping", "Map amount, or debit and credit, and not both")
    found = []
    for line, row in rows(data, columns, FIELDS):
        with place(f"line {line}"):
            code = row.get("currency") or currency
            if "amount" in columns:
                n = money(need(row, "amount"), code, decimal)
                n = -n if out == "negative" else n
            else:
                debit, credit = (abs(money(row.get(x) or "0", code, decimal))
                                 for x in ("debit", "credit"))  # fmt: skip
                if bool(debit) == bool(credit):
                    raise ConnectError("amount", "A row needs a debit or a credit, not both")
                n = debit or -credit
            name, text = free_text(row.get("payee", "")), free_text(row.get("text", ""))
            own = account_ref(row["own_account"], key) if row.get("own_account") else ""
            found.append((own, BankEntry(
                id="",
                amount_minor=n,
                currency=code.upper(),
                at=day(need(row, "date"), dates),
                account=account(row, key),
                rail_ref=bank_label(row.get("bank_ref", "")),
                reference=bank_label(row.get("reference", "")) or invoice_in(text),
                payee=(payees or {}).get(name, name) or None,
                text=text,
            )))  # fmt: skip
    return with_ids(found)
