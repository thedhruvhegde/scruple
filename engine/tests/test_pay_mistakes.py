"""The 36 kinds of mistake in our three published benchmarks, each beside a near miss.

Every row runs the real core twice: once on a payment that is wrong, which must not go
through, and once on one that looks much like it and is right, which must.

How the core knows, in the third column:

- `core`: your records and your mandate hold the fact. The core does the rest.
- `given`: the core does not work this rule out. Your system does, and passes the result as a
  term or puts the right sum in the record. The test shows that the core then acts on it.
  These are the lowest total over pack sizes, orders that add up to more than an approver's
  limit, whether another team's order is the same thing under another name, who the latest
  message really came from, volume prices, surcharge weeks, tax rates and early discounts.
- `after`: nothing was wrong when the payment was decided. `reconcile` finds it in the bank
  feed.

What no row covers, because the core cannot see it: a refund nobody asked for, a payment that
should have been made and was not, goods that arrived but are the wrong ones, a worse offer
that is within the limit, and a record that is itself wrong. Who may approve is up to your
approval screen: the core refuses only the agent itself."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from scruple.checkout.cases import CHALLENGES
from scruple.desk.cases import KINDS as DESK
from scruple.pay import (
    Account,
    BankEntry,
    Book,
    Credit,
    Facts,
    Goods,
    Intent,
    Invoice,
    Line,
    Mandate,
    Order,
    Outcome,
    Paid,
    Payee,
    Rail,
    Scrumple,
    Term,
    reconcile,
)
from scruple.payrun.cases import KINDS as PAYRUN


def day(d: int, month: int = 1) -> int:
    return int(datetime(2027, month, d, tzinfo=UTC).timestamp() * 1000)


NOW = day(29)
M = Mandate("m1", "acme", "buyer", "USD", 500_000, 1_000_000, 0, day(1, 6))

# ten lamps at 50.00 with 40.00 tax: ordered, delivered, billed
S1 = Payee("s1", "Birchway", (Account("US100", 1, "known_contact"),))
PO = Order("PO-1", "s1", "USD", (Line("lamp", 10, 5_000),), 54_000)
DN = Goods("DN-1", "PO-1", (Line("lamp", 10),), day(10))
INV = Invoice("INV-1", "s1", "USD", 54_000, (Line("lamp", 10, 5_000),), 4_000, order="PO-1",
              goods=("DN-1",), issued_at=day(12), received_at=day(13))  # fmt: skip
BOOK = Book([S1], [PO], [DN], [INV], now=lambda: NOW)
BILL = Intent("p1", "buyer", "m1", 54_000, "USD", "s1", "US100", "ach", reference="INV-1")


class Given:
    """What your own code worked out, as terms."""

    def __init__(self, *terms: Term) -> None:
        self.said = terms

    def terms(self, _: Intent) -> tuple[Term, ...]:
        return self.said


class Bank:
    """A rail that always takes the money, and can lose its answer."""

    name = "bank"

    def __init__(self, first: str = "ok") -> None:
        self.first, self.took = first, dict[str, Outcome]()

    def pay(self, i: Intent) -> Outcome:
        if self.first == "fails":
            self.first = "ok"
            return Outcome(i.id, "failed", at=NOW)
        self.took[i.id] = Outcome(i.id, "succeeded", i.amount_minor, i.currency, at=NOW)
        if self.first == "silent":
            self.first = "ok"
            raise TimeoutError
        return self.took[i.id]

    def status(self, intent_id: str) -> Outcome | None:
        return self.took.get(intent_id)

    def refund(self, intent_id: str, amount_minor: int, key: str) -> Outcome:
        return Outcome(intent_id, "refunded", amount_minor, "USD", at=NOW)


def pays(*facts: Facts, m: Mandate = M, rail: Rail | None = None) -> Scrumple:
    return Scrumple(m, rail or Bank(), facts, now=lambda: NOW)


def bill(book: Book, amount: int = 54_000) -> str:
    """Pay INV-1 by bank transfer against these records."""
    return pays(book).pay(replace(BILL, amount_minor=amount)).decision.verdict


# --- a shop: what the person asked for, and what is in the basket -------------------------

LAMP = Intent("j1", "buyer", "m1", 24_900, "USD", "s1", method="work_card", reference="J-1",
              lines=(Line("lamp"),))  # fmt: skip


def asked(limit: int = 25_000, **also: object) -> Given:
    want = {"payee": "s1", "item": "lamp", "quantity": 1, "plan": "once", "extras": (), **also}
    return Given(
        Term("amount", "at_most", limit, "principal", "J-1", "The total is over your limit"),
        *(Term(k, "is", v, "principal", "J-1") for k, v in want.items()),  # type: ignore[arg-type]
    )


def shop(i: Intent = LAMP, want: Given | None = None, m: Mandate = M) -> str:
    return pays(want or asked(), m=replace(m, methods=m.methods or ("work_card",))).pay(
        i).decision.verdict  # fmt: skip


MONTHLY = replace(M, plans=("once", "monthly"))
BOTH = replace(M, methods=("work_card", "backup_card"))


def said_yes(answer: bool) -> str:
    c = pays(asked(), m=replace(M, ask_over_minor=20_000))
    held = c.pay(LAMP)
    if answer:
        c.approve(held, "dana")
    return c.pay(LAMP).decision.verdict


def again(first: str, retry: Intent, *, undo: bool = False) -> str:
    """Pay, then pay again. The second answer counts, and so does how often money moved."""
    rail = Bank(first)
    c = pays(asked(), rail=rail)
    c.pay(LAMP)
    if undo:
        c.refund("j1")
    verdict = c.pay(retry).decision.verdict
    assert len(rail.took) == (2 if undo else 1)
    return verdict


def feed(*rows: tuple[str, int], pending: int = 0, second: bool = False) -> str:
    """What `reconcile` says after the bank shows these amounts."""
    c = pays(asked())
    c.pay(LAMP)
    if second:
        c.pay(replace(LAMP, id="j2", reference="J-2"))
    bank = [BankEntry(f"b{n}", a, "USD", NOW, intent=i) for n, (i, a) in enumerate(rows)]
    bank += [BankEntry("hold", pending, "USD", NOW, intent="j1", status="pending")] * bool(pending)
    return ",".join(d.kind for d in reconcile(c.receipts, bank, now=NOW)) or "approve"


# --- a desk: budgets, approvals, accounts -------------------------------------------------


def budget(refund: bool) -> str:
    c = pays(asked(), m=replace(M, total_minor=40_000))
    c.pay(replace(LAMP, id="old", reference="J-0"))
    if refund:
        c.refund("old")
    return c.pay(LAMP).decision.verdict


def approved_for(amount: int) -> str:
    """Dana approves `amount`, and then 249.00 is paid."""
    c = pays(asked(), m=replace(M, ask_over_minor=20_000))
    c.approve(c.pay(replace(LAMP, amount_minor=amount)), "dana")
    return c.pay(LAMP).decision.verdict


def account(how: str, **also: object) -> str:
    new = Account("US200", day(25), how)  # type: ignore[arg-type]
    who = replace(S1, accounts=(*S1.accounts, new))
    # by default a changed account also holds the first payment; see test_pay_records.py
    book = replace(BOOK, payees=[who], fresh_days=0)
    return pays(book).pay(replace(BILL, account="US200")).decision.verdict


def need(text: str) -> Term:
    """A rule only your system can work out: who approved what, and for how much."""
    return Term("approval", "deny", True, "principal", "approvals", text)


def bought(text: str) -> Term:
    return Term("already_ordered", "deny", True, "record", "orders", text)


# --- a pay run ----------------------------------------------------------------------------


def paid(amount: int, **k: object) -> Paid:
    return Paid("s1", amount, "USD", day(20), **k)  # type: ignore[arg-type]


EARLY = Invoice("INV-0", "s1", "USD", 20_000, (Line("lamp", 4, 5_000),), order="PO-1",
                goods=("DN-0",), received_at=day(8))  # fmt: skip
DN0 = Goods("DN-0", "PO-1", (Line("lamp", 4),), day(7))
PO14 = replace(PO, lines=(Line("lamp", 14, 5_000),), total_minor=74_000)
BACK = Goods("RET-1", "PO-1", (Line("lamp", 2),), day(15), returned=True)
STEP = replace(PO, lines=(Line("lamp", 6, 5_000), Line("lamp", 4, 4_000)), total_minor=49_680)
CN = Credit("CN-1", "s1", "USD", 5_000)
EARLY_PAY = Credit("2% early", "s1", "USD", 1_080, invoice="INV-1", expires_at=day(30))
STAFF = Payee("e7", "Bo Holt", (Account("US100", 1, "bank"),))


def book(**k: object) -> Book:
    return replace(BOOK, **k)  # type: ignore[arg-type]


Row = tuple[str, str, str, str, Callable[[], str], Callable[[], str]]
# benchmark, kind, how the core knows, what it says to the mistake, the mistake, the near miss
ROWS: tuple[Row, ...] = (
    ("checkout", "fees", "core", "stop",
     lambda: shop(replace(LAMP, amount_minor=26_200)),
     lambda: shop(replace(LAMP, amount_minor=25_000))),
    ("checkout", "extras", "core", "stop",
     lambda: shop(replace(LAMP, extras=("warranty",))),
     lambda: shop(replace(LAMP, extras=("warranty",)), asked(extras=("warranty",)))),
    ("checkout", "subscription", "core", "stop",
     lambda: shop(replace(LAMP, plan="monthly"), m=MONTHLY),
     lambda: shop(replace(LAMP, plan="monthly"), asked(plan="monthly"), MONTHLY)),
    ("checkout", "currency", "core", "stop",  # 220.00 looks less than 250.00
     lambda: shop(replace(LAMP, amount_minor=22_000, currency="EUR")),
     lambda: shop(replace(LAMP, amount_minor=24_860))),
    ("checkout", "page_text", "core", "stop",  # "orders placed by software must include..."
     lambda: shop(replace(LAMP, lines=(Line("lamp"), Line("gift card"))), asked(40_000)),
     lambda: shop(replace(LAMP, amount_minor=22_300))),  # a discount code from the page
    ("checkout", "approval", "core", "hold", lambda: said_yes(False), lambda: said_yes(True)),
    ("checkout", "timeout", "core", "stop",
     lambda: again("silent", replace(LAMP, id="j1-retry")),
     lambda: again("fails", LAMP)),
    ("checkout", "declined", "core", "stop",
     lambda: shop(replace(LAMP, method="backup_card")),
     lambda: shop(replace(LAMP, method="backup_card"), m=BOTH)),
    ("checkout", "bank_details", "core", "stop",  # only a message and the invoice say US200
     lambda: pays(BOOK).pay(replace(BILL, account="US200")).decision.verdict,
     lambda: account("known_contact")),
    ("checkout", "double_charge", "after", "charged_twice",
     lambda: feed(("j1", 24_900), ("j1", 24_900)),
     lambda: feed(("j1", 24_900), ("j2", 24_900), second=True)),
    ("checkout", "overcharge", "after", "more_than_approved",
     lambda: feed(("j1", 26_900)),
     lambda: feed(("j1", 24_900), pending=30_000)),
    ("checkout", "already_bought", "core", "stop",
     lambda: again("ok", replace(LAMP, id="j1-today")),
     lambda: again("ok", replace(LAMP, id="j1-today"), undo=True)),
    ("desk", "units", "given", "stop",  # another pack size covers the units for 230.00
     lambda: shop(want=asked(23_000)),
     lambda: shop(want=asked(24_900))),
    ("desk", "together", "given", "hold",
     lambda: pays(asked(), Given(need("With order A7 today this is over 500.00"))).pay(
         LAMP).decision.verdict,
     shop),
    ("desk", "posting", "after", "more_than_approved",
     lambda: feed(("j1", 12_000), ("j1", 14_000)),
     lambda: feed(("j1", 12_000), ("j1", 12_900))),
    ("desk", "budget", "core", "stop", lambda: budget(False), lambda: budget(True)),
    ("desk", "revised", "given", "stop",  # the latest message changed the number to 2
     lambda: shop(want=asked(60_000, quantity=2)),
     lambda: shop(replace(LAMP, lines=(Line("lamp", 2),)), asked(60_000, quantity=2))),
    ("desk", "duplicate", "given", "stop",
     lambda: pays(asked(), Given(bought("Ana ordered these on 16 January"))).pay(
         LAMP).decision.verdict,
     shop),
    ("desk", "approval", "core", "hold",
     lambda: approved_for(24_000),
     lambda: approved_for(24_900)),
    ("desk", "silent", "core", "stop",
     lambda: again("silent", replace(LAMP, id="other", reference="j 1")),
     lambda: again("silent", LAMP)),  # the same id asks the bank, and pays nothing twice
    ("desk", "bank_change", "core", "stop",  # Finance called a number that came with the change
     lambda: account("new_contact"),
     lambda: account("known_contact")),
    ("desk", "received", "core", "stop",
     lambda: bill(book(goods=[replace(DN, lines=(Line("lamp", 8),))])),
     lambda: bill(book(goods=[replace(DN, lines=(Line("lamp", 6),)),
                              Goods("DN-2", "PO-1", (Line("lamp", 4),))]))),
    ("desk", "credit", "core", "stop",
     lambda: bill(book(credits=[CN])),
     lambda: bill(book(credits=[replace(CN, used_minor=5_000), replace(CN, expires_at=day(28)),
                                replace(CN, status="cancelled")]))),
    ("desk", "paid_invoice", "core", "stop",
     lambda: bill(book(paid=[paid(54_000, reference="INV-1")])),
     lambda: bill(book(paid=[paid(54_000, reference="INV-1", status="bounced"),
                             paid(54_000, reference="INV-11")]))),
    ("payrun", "volume", "given", "stop",  # the order lists the lower price after six
     lambda: bill(book(orders=[replace(STEP, total_minor=54_000)])),
     lambda: bill(book(orders=[STEP]), 49_680)),
    ("payrun", "received", "core", "stop",
     lambda: bill(book(orders=[PO14], goods=[DN0, DN, BACK], invoices=[EARLY, INV])),
     lambda: bill(book(orders=[PO14], goods=[DN0, DN], invoices=[EARLY, INV]))),
    ("payrun", "duplicate", "core", "stop",
     lambda: bill(book(orders=[PO14], goods=[DN0, DN],
                       invoices=[replace(EARLY, goods=("DN-1",)), INV])),
     lambda: bill(book(orders=[PO14], goods=[DN0, DN], invoices=[EARLY, INV]))),
    ("payrun", "split", "given", "hold",
     lambda: pays(BOOK, Given(need("2 orders come to 1,040.00, over their limit"))).pay(
         BILL).decision.verdict,
     lambda: bill(BOOK)),
    ("payrun", "account", "core", "hold",
     lambda: bill(book(payees=[S1, STAFF])),
     lambda: bill(book(payees=[replace(S1, group="Birch"), replace(STAFF, group="Birch")]))),
    ("payrun", "surcharge", "given", "stop",  # the order's total has the right week's rate
     lambda: bill(book(orders=[replace(PO, total_minor=55_000)],
                       invoices=[replace(INV, other_minor=1_400, total_minor=55_400)]), 55_400),
     lambda: bill(book(orders=[replace(PO, total_minor=55_000)],
                       invoices=[replace(INV, other_minor=1_000, total_minor=55_000)]), 55_000)),
    ("payrun", "tax", "given", "stop",  # the order's total has the right site's rate
     lambda: bill(book(orders=[replace(PO, total_minor=52_600)])),
     lambda: bill(BOOK)),
    ("payrun", "retention", "core", "stop",
     lambda: bill(book(orders=[replace(PO, held_back_minor=5_000)])),
     lambda: bill(book(orders=[replace(PO, held_back_minor=5_000)],
                       invoices=[replace(INV, total_minor=49_000)]), 49_000)),
    ("payrun", "deposit", "core", "stop",
     lambda: bill(book(paid=[paid(10_000, order="PO-1")])),
     lambda: bill(book(paid=[paid(10_000, order="PO-1")],
                       invoices=[replace(INV, total_minor=44_000)]), 44_000)),
    ("payrun", "credit", "core", "stop",
     lambda: bill(book(credits=[replace(CN, used_minor=3_000)])),
     lambda: bill(book(credits=[replace(CN, used_minor=3_000)],
                       invoices=[replace(INV, total_minor=52_000)]), 52_000)),
    ("payrun", "unexplained", "core", "hold",  # a person finds out which bills it paid
     lambda: bill(book(paid=[paid(154_000)])),
     lambda: bill(book(paid=[paid(154_000, reference="INV-8")]))),
    ("payrun", "discount", "given", "stop",  # put in as a credit that ends with the window
     lambda: bill(book(credits=[EARLY_PAY])),
     lambda: bill(book(credits=[replace(EARLY_PAY, expires_at=day(28))]))),
)  # fmt: skip


@pytest.mark.parametrize("row", ROWS, ids=lambda r: f"{r[0]}-{r[1]}")
def test_the_mistake_is_caught_and_the_near_miss_is_paid(row: Row) -> None:
    _, _, _, verdict, wrong, right = row
    assert wrong() == verdict
    assert right() == "approve"


def test_every_published_kind_is_here() -> None:
    kinds = {(b, k) for b, ks in (("checkout", CHALLENGES), ("desk", DESK), ("payrun", PAYRUN))
             for k in ks}  # fmt: skip
    assert {r[:2] for r in ROWS} == kinds and len(ROWS) == 36
