from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest

from scruple.connect import ConnectError, books
from scruple.connect.bank import (
    FileRail,
    destination,
    read_pain001,
    table,
    to_send,
    write_approved,
)
from scruple.pay import Account, Book, Goods, Mandate, Order, Scrumple

from .bank_files import ASK, CARD, IBAN, KEY, NOW, OTHER, ROUTING, batch, pain, pay_tx

DAY = 1_799_020_800_000  # 2027-01-04

SUPPLIERS = f"""Vendor ID,Vendor,IBAN or number,Routing,Checked on,Phone
V-1,Shop Example,{IBAN},,2027-01-04,1
V-1,Shop Example,0012345678,{ROUTING},,1
V-2,"Oak, Inc.",,,,2
""".encode()
COLUMNS = {
    "id": "Vendor ID", "name": "Vendor", "account": "IBAN or number", "bank": "Routing",
    "verified_at": "Checked on",
}  # fmt: skip
BILLS = b"""Bill no,Vendor,Date,Due,Amount,Tax,PO
7,V-1,01/04/2027,02/03/2027,30.00,1.00,PO-7
7,V-1,01/04/2027,02/03/2027,12.00,1.00,PO-7
7,V-2,01/04/2027,,5.00,,
"""
BILL = {
    "id": "Bill no",
    "payee": "Vendor",
    "issued": "Date",
    "due": "Due",
    "tax": "Tax",
    "order": "PO",
}


def code(f: Callable[..., Any], *args: Any, **kw: Any) -> str:
    with pytest.raises(ConnectError) as e:
        f(*args, **kw)
    assert CARD not in str(e.value)
    return e.value.code


def test_suppliers_and_their_accounts() -> None:
    shop, oak = books.suppliers(SUPPLIERS, COLUMNS, key=KEY, how="known_contact")
    assert shop.accounts == (
        Account(destination(IBAN, KEY), DAY, "known_contact"),
        Account(destination("0012345678", KEY, ROUTING), None, "none"),
    )
    assert (oak.name, oak.accounts) == ("Oak, Inc.", ())


def test_an_account_is_not_verified_by_being_in_a_list() -> None:
    shop, _ = books.suppliers(SUPPLIERS, COLUMNS, key=KEY)
    assert {a.how for a in shop.accounts} == {"none"}


def test_two_names_for_one_id_are_refused() -> None:
    bad = SUPPLIERS + b"V-1,Someone Else,,,,\n"
    assert code(books.suppliers, bad, COLUMNS, key=KEY) == "same_id_twice"


def test_invoice_lines_are_added_up_by_supplier() -> None:
    a, b = books.invoices(BILLS, {**BILL, "line_amount": "Amount"}, currency="USD", dates="mdy")
    assert (a.id, a.payee, a.total_minor, a.tax_minor, a.order) == ("7", "V-1", 4200, 200, "PO-7")
    assert a.issued_at == DAY and a.due_at is not None
    assert (b.payee, b.total_minor, b.due_at, b.order) == ("V-2", 500, None, None)


def test_a_discount_line_comes_off_the_invoice() -> None:
    data = BILLS.replace(b"12.00,1.00", b"-12.00,-1.00")
    a, _ = books.invoices(data, {**BILL, "line_amount": "Amount"}, currency="USD", dates="mdy")
    assert (a.total_minor, a.tax_minor) == (1800, 0)


def test_an_invoice_list_we_might_misread_is_refused() -> None:
    def go(data: bytes, **columns: str) -> str:
        return code(books.invoices, data, {**BILL, **columns}, currency="USD", dates="mdy")

    assert go(BILLS) == go(BILLS, total="Amount", line_amount="Tax") == "bad_mapping"
    assert go(BILLS, total="Amount") == "same_id_twice"
    assert (
        go(BILLS.replace(b"PO-7\n7,V-2", b"PO-8\n7,V-2"), line_amount="Amount") == "same_id_twice"
    )
    assert go(BILLS.replace(b"12.00", b"-50.00"), line_amount="Amount") == "credit_note"
    assert go(BILLS.replace(b"\n7,V-2", b"\n" + CARD.encode() + b",V-2"), line_amount="Amount") == (
        "card_number")  # fmt: skip


def test_payments_already_made() -> None:
    data = b"Vendor,Amount,Date,Bill\nV-1,42.00,2027-01-04,7\n"
    columns = {"payee": "Vendor", "amount": "Amount", "date": "Date", "reference": "Bill"}
    (p,) = books.payments(data, columns, currency="USD", dates="ymd")
    assert (p.payee, p.amount_minor, p.currency, p.at, p.reference) == (
        "V-1",
        4200,
        "USD",
        DAY,
        "7",
    )
    bad = data.replace(b"42.00", b"-42.00")
    assert code(books.payments, bad, columns, currency="USD", dates="ymd") == "amount"


def test_the_stripe_preset_reads_the_documented_columns() -> None:
    data = (b"balance_transaction_id,created,available_on,currency,gross,fee,net,"
            b"reporting_category,source_id,description\n"
            b"txn_1,2027-01-04 10:00:00,2027-01-06,usd,42.00,1.52,40.48,charge,ch_1,Order 7\n"
            b"txn_2,2027-01-04 11:00:00,2027-01-06,usd,-42.00,0.00,-42.00,refund,re_1,Order 7\n"
            )  # fmt: skip
    a, b = table.read(data, table.STRIPE_BALANCE, key=KEY, currency="USD", dates="ymd")
    assert (a.amount_minor, a.currency, a.rail_ref, a.at) == (-4048, "USD", "txn_1", DAY)
    assert b.amount_minor == 4200


def test_an_accounts_payable_run_from_exports_to_the_bank_file() -> None:
    """Suppliers and invoices come from CSV, payments from the system's own bank file. One
    supplier's account was changed in the file, and one amount grew a zero."""
    lines = ["E1", "E2", "E3"]
    people = "id,name,iban,checked\n" + "".join(
        f"V-{e},Shop {e},{OTHER},2026-01-04\n" for e in lines)  # fmt: skip
    bills = "no,vendor,total,date,po\n" + "".join(
        f"INV-{e},V-{e},42.00,2026-12-20,PO-{e}\n" for e in lines)  # fmt: skip
    payees = books.suppliers(
        people.encode(), {"id": "id", "name": "name", "account": "iban", "verified_at": "checked"},
        key=KEY, how="known_contact")  # fmt: skip
    invoices = books.invoices(
        bills.encode(), {"id": "no", "payee": "vendor", "total": "total", "issued": "date",
                         "order": "po"}, currency="USD", dates="ymd")  # fmt: skip
    book = Book(
        payees=[replace(p, group="one") for p in payees],
        invoices=invoices,
        orders=[Order(f"PO-{e}", f"V-{e}", "USD", total_minor=4200) for e in lines],
        goods=[Goods(f"G-{e}", f"PO-{e}", ()) for e in lines],
        now=lambda: NOW,
    )
    data = pain(batch([
        pay_tx("E1", name="Shop E1", words="INV-E1"),
        pay_tx("E2", name="Shop E2", words="INV-E2", iban=IBAN),
        pay_tx("E3", "420.00", name="Shop E3", words="INV-E3"),
    ]), count=3, total="504.00")  # fmt: skip
    ask = replace(ASK, payees={p.name: p.id for p in payees})
    mandate = Mandate("m-1", "Us", "agent-1", "USD", 10**6, 10**7, NOW - 1, NOW + 1)
    pay = Scrumple(mandate, rail=FileRail(), facts=[book], now=lambda: NOW)
    results = [pay.pay(p.reading.intent) for p in read_pain001(data, ask, key=KEY)]
    assert [r.decision.verdict for r in results] == ["approve", "stop", "stop"]
    assert "account" in results[1].decision.reasons[0]
    out = write_approved(data, to_send(results), ask, key=KEY, now=NOW)
    (only,) = read_pain001(out, ask, key=KEY)
    assert only.reading.intent == results[0].intent
