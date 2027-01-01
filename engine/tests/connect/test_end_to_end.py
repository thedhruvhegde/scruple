"""Written by the tester, who built none of this: whole flows through the public interface."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import replace

import pytest

from scruple.connect import Ask, Reading, Readings, books, issuing
from scruple.connect.bank import (
    FileRail,
    nacha,
    read_camt,
    read_pacs002,
    read_pain001,
    to_send,
    write_approved,
)
from scruple.connect.gateway import read_payment
from scruple.pay import (
    Book,
    Goods,
    Intent,
    Line,
    Mandate,
    Order,
    PayError,
    Scrumple,
    Term,
    reconcile,
)
from tests.connect import bank_files as files
from tests.connect.purchase import (
    ASK,
    MANDATE,
    NAMES,
    NOW,
    READERS,
    SHOP,
    Case,
    edited,
    purchase,
    read,
)

DAY = 86_400_000


class Records:
    """The payer's own order PO-7, and the account each rail shows is on file."""

    def terms(self, intent: Intent) -> tuple[Term, ...]:
        said = (("payee", SHOP), ("amount", 4200), ("item", "chair-oak"))
        account = (("account", intent.account),) if intent.account else ()
        return tuple(Term(a, "is", v, "record", "PO-7") for a, v in (*said, *account))


def _pain(cents: int, ask: Ask) -> Reading:
    amount = f"{cents / 100:.2f}"
    data = files.pain(files.batch([files.pay_tx(amount=amount)]), total=amount)
    return read_pain001(data, ask, key=files.KEY)[0].reading


def _nacha(cents: int, ask: Ask) -> Reading:
    return nacha.read(files.ach(files.ach_entry(cents=cents)), ask, key=files.KEY)[0].reading


def _gateway(cents: int, ask: Ask) -> Reading:
    body = {"payee": SHOP, "amount_minor": cents, "currency": "USD", "rail": "card"}
    return read_payment(json.dumps(body).encode(), ask)


FILES: dict[str, Callable[[int, Ask], Reading]] = {
    "pain.001": _pain, "nacha": _nacha, "gateway": _gateway,
}  # fmt: skip


def _read(name: str, cents: int) -> Reading:
    if name in READERS:
        return read(name, Case(unit=cents // 2))
    lines = (Line("chair-oak", 2, cents // 2),)
    return FILES[name](cents, replace(ASK, lines=lines, payees={**NAMES, "Shop Example": SHOP}))


@pytest.mark.parametrize(("cents", "verdict"), [(4200, "approve"), (5200, "stop")])
def test_one_purchase_is_one_decision_in_every_format(cents: int, verdict: str) -> None:
    """The bank files and the gateway too, not only the payment protocols."""
    seen = set()
    for name in (*READERS, *FILES):
        readings = Readings()
        pay = Scrumple(MANDATE, facts=[Records(), readings], now=lambda: NOW)
        intent = readings.add(_read(name, cents))
        seen.add((pay.authorize(intent).decision.verdict, purchase(intent), intent.id))
    assert len(seen) == 1
    assert next(iter(seen))[0] == verdict


def test_one_debt_is_paid_through_one_format_only() -> None:
    readings = Readings()
    pay = Scrumple(replace(MANDATE, max_payments=None, total_minor=10**6),
                   facts=[Records(), readings], now=lambda: NOW)  # fmt: skip
    first = pay.authorize(readings.add(_read("ucp", 4200)))
    assert first.decision.approved
    for name in ("mpp", "x402 v2", "stripe token", "stripe issuing", "pain.001", "nacha"):
        with pytest.raises(PayError) as e:
            pay.authorize(readings.add(_read(name, 4200)))
        assert e.value.code == "intent_reused", name


def _iban(k: int) -> str:
    """A German account number with a right check digit."""
    account = f"37040044{k:010d}"
    return f"DE{98 - int(account + '131400') % 97:02d}{account}"


def test_a_payment_run_from_the_accounting_system_to_the_bank_statement() -> None:
    """Simulated, in a European export's own style. One account was changed, one amount grew a
    zero and one invoice was paid in December. Then the bank refuses one payment."""
    shops = ("Ardmore", "Brimlow", "Cottesloe", "Dunmarra", "Eskdale", "Farnholme")
    people = "No;Name;IBAN;Checked\n" + "".join(
        f"V-{k};{x};{_iban(k)};04.01.2026\n" for k, x in enumerate(shops))  # fmt: skip
    bills = "No;Who;Gross;Date;PO\n" + "".join(
        f"INV-{k};V-{k};1.042,0{k};20.12.2026;PO-{k}\n" for k in range(6))  # fmt: skip
    key, now = b"one key for records and files", files.NOW
    payees = books.suppliers(
        people.encode(), {"id": "No", "name": "Name", "account": "IBAN", "verified_at": "Checked"},
        key=key, dates="dmy", how="known_contact")  # fmt: skip
    invoices = books.invoices(
        bills.encode(), {"id": "No", "payee": "Who", "total": "Gross", "issued": "Date",
                         "order": "PO"}, currency="EUR", dates="dmy", decimal=",")  # fmt: skip
    paid = books.payments(
        b"who,amount,when,ref\nV-5,1042.05,2026-12-28,INV-5\n",
        {"payee": "who", "amount": "amount", "date": "when", "reference": "ref"},
        currency="EUR", dates="ymd")  # fmt: skip
    book = Book(
        payees=payees, invoices=invoices, paid=paid, now=lambda: now,
        orders=[Order(f"PO-{k}", f"V-{k}", "EUR", total_minor=104200 + k) for k in range(6)],
        goods=[Goods(f"G-{k}", f"PO-{k}", ()) for k in range(6)],
    )  # fmt: skip

    accounts = {**{k: _iban(k) for k in range(6)}, 1: _iban(999)}
    amounts = {**{k: f"1042.0{k}" for k in range(6)}, 2: "10420.02"}
    txs = [files.pay_tx(f"E{k}", amounts[k], "EUR", shops[k], accounts[k], f"INV-{k}")
           for k in range(6)]  # fmt: skip
    data = files.pain(files.batch(txs), count=6, total="15630.15")
    ask = Ask("buyer", "office", now, payees={p.name: p.id for p in payees})
    mandate = Mandate("office", "acme", "buyer", "EUR", 2 * 10**6, 10**8, now - 1, now + DAY)
    pay = Scrumple(mandate, rail=FileRail(), facts=[book], now=lambda: now)
    results = [pay.pay(p.reading.intent) for p in read_pain001(data, ask, key=key)]
    assert [r.decision.verdict for r in results] == [
        "approve", "stop", "stop", "approve", "approve", "stop"]  # fmt: skip

    sent = read_pain001(write_approved(data, to_send(results), ask, key=key, now=now), ask, key=key)
    assert [p.reading.intent.payee for p in sent] == ["V-0", "V-3", "V-4"]
    assert to_send(pay.pay(p.reading.intent) for p in read_pain001(data, ask, key=key)) == {}

    said = "".join(
        f"<TxInfAndSts><OrgnlEndToEndId>E{k}</OrgnlEndToEndId><TxSts>{x}</TxSts></TxInfAndSts>"
        for k, x in ((0, "ACSC"), (3, "RJCT"), (4, "ACSC")))  # fmt: skip
    body = f"<OrgnlPmtInfAndSts><OrgnlPmtInfId>B-1</OrgnlPmtInfId>{said}</OrgnlPmtInfAndSts>"
    for outcome in read_pacs002(files.status(body), sent):
        pay.settle(outcome)

    def line(k: int, amount: str) -> str:
        entry = files.ntry(amount, details=files.detail(f"E{k}"), ref=f"BANK-{k}")
        return entry.replace('"USD"', '"EUR"').replace(files.OTHER, _iban(k)).replace(
            "Shop Example", shops[k])  # fmt: skip

    def found(*entries: str) -> list[str]:
        booked = read_camt(files.camt(*entries), key=key, sent=sent, payees=ask.payees)
        return [d.kind for d in reconcile(pay.receipts, booked, now=now + 9 * DAY)]

    assert found(line(0, "1042.00"), line(4, "1042.04")) == []
    assert found(line(0, "1042.00"), line(4, "1142.04")) == ["more_than_approved"]


def test_a_person_can_approve_a_held_card_payment_for_the_next_try() -> None:
    """The network never waits, so the shop tries the card again: a new authorization id."""

    def event(id: str) -> Reading:
        return issuing.read_stripe(edited(issuing.EXAMPLE, "data.object.id", id), ASK)

    pay = Scrumple(replace(MANDATE, ask_over_minor=1000), facts=[Records()], now=lambda: NOW)
    first = event("iauth_7")
    assert issuing.answer(pay, first) == {"approved": False}
    pay.approve(pay.authorize(first.intent), by="Dana")
    assert issuing.answer(pay, event("iauth_8"))["approved"]
