"""What is owed: a company's own records against the payment it is about to make."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from scruple.pay import (
    Account,
    Book,
    Decision,
    Goods,
    Intent,
    Invoice,
    Line,
    Mandate,
    MemoryStore,
    Order,
    Paid,
    Payee,
    PayError,
    Scrumple,
)
from tests.test_pay_mistakes import (
    BACK,
    BILL,
    BOOK,
    CN,
    DN,
    DN0,
    EARLY,
    INV,
    LAMP,
    NOW,
    PO,
    PO14,
    S1,
    bill,
    book,
    day,
    paid,
    pays,
)


def ask(b: Book, **change: object) -> Decision:
    return pays(b).authorize(replace(BILL, **change)).decision  # type: ignore[arg-type]


def says(d: Decision) -> str:
    return " | ".join(d.reasons)


def test_a_bill_that_agrees_with_the_order_and_the_goods_is_paid() -> None:
    d = ask(BOOK)
    assert d.approved
    assert {"payee", "account", "owed", "reference"} <= set(d.confirmed)


def test_the_reason_says_what_is_wrong_and_what_would_pass() -> None:
    d = ask(book(goods=[replace(DN, lines=(Line("lamp", 8),))], credits=[CN]))
    assert d.verdict == "stop" and d.suggested_minor == 38_200  # 8 at 50.00, 32.00 tax, less 50.00
    assert says(d) == (
        "Only 382.00 USD is due on INV-1: it bills 10 lamp; 10 ordered, 8 received and kept, "
        "0 on other invoices; credit note CN-1 takes off 50.00 USD"
    )
    assert "was paid on it on 20 January 2027" in says(
        ask(book(paid=[paid(54_000, reference="inv1")]))
    )
    dear = replace(INV, lines=(Line("lamp", 10, 6_000),), total_minor=64_000)
    assert "order PO-1 puts the goods at 500.00 USD, not 600.00 USD" in says(
        ask(book(invoices=[dear]), amount_minor=64_000)
    )
    other = replace(INV, lines=(Line("gift card", 1, 50_000),))
    assert "gift card is not on order PO-1" in says(ask(book(invoices=[other])))


def test_instalments_add_up_across_the_store_and_the_records() -> None:
    c = pays(book(paid=[paid(14_000, reference="INV-1")]))
    assert c.pay(replace(BILL, id="a", amount_minor=30_000)).paid
    d = c.pay(replace(BILL, id="b", amount_minor=20_000)).decision
    assert d.verdict == "stop" and "Only 100.00 USD" in says(d)
    assert c.pay(replace(BILL, id="c", amount_minor=10_000)).paid
    assert c.pay(replace(BILL, id="d", amount_minor=1)).decision.verdict == "stop"


def test_a_row_for_a_payment_the_store_knows_is_not_counted_twice() -> None:
    rows: list[Paid] = []
    c = pays(book(paid=rows))
    c.pay(replace(BILL, id="a", amount_minor=30_000))
    rows.append(paid(30_000, reference="INV-1", intent="a"))
    assert c.pay(replace(BILL, id="b", amount_minor=24_000)).paid


def test_a_deposit_paid_through_scrumple_comes_off_the_invoice() -> None:
    rows: list[Paid] = []
    c = pays(book(paid=rows, invoices=[]))
    assert c.pay(replace(BILL, id="dep", amount_minor=10_000, reference="PO-1")).paid
    rows.append(paid(10_000, order="PO-1", reference="PO-1", intent="dep"))
    c.facts = [book(paid=rows)]
    assert "440.00" in says(c.pay(BILL).decision)
    assert c.pay(replace(BILL, id="rest", amount_minor=44_000)).paid


def test_an_order_with_an_invoice_is_paid_on_the_invoice() -> None:
    assert ask(book(invoices=[]), reference="PO-1").approved
    d = ask(BOOK, reference="PO-1")
    assert d.verdict == "stop" and "billed on INV-1" in says(d)
    d = ask(book(invoices=[], orders=[replace(PO, total_minor=None, lines=())]), reference="PO-1")
    assert d.verdict == "hold" and "does not say what it costs" in says(d)


@pytest.mark.parametrize(
    ("change", "verdict", "words"),
    [
        ({"reference": None}, "hold", "does not say which invoice"),
        ({"reference": "INV-9"}, "hold", "no invoice or order INV-9"),
        ({"payee": "s2"}, "stop", "belongs to Birchway"),
        ({"payee": "s0"}, "stop", "Pay s1 instead"),
        ({"payee": "s3"}, "stop", "closed"),
        ({"payee": "birchwey"}, "stop", "Did you mean Birchway (s1)?"),
        ({"payee": "zzz"}, "stop", "zzz is not on our records"),
        ({"account": "US999"}, "stop", "not the account we verified for Birchway"),
        ({"account": None}, "hold", "does not say its account"),
        ({"facts": {"payee_name": "Birchway Trade"}}, "hold", "s1 is Birchway on our records"),
        ({"lines": (Line("lamp", 11),)}, "stop", "11 lamp; INV-1 is for 10"),
        ({"lines": (Line("vase"),)}, "stop", "1 vase; INV-1 is for 0"),
    ],
)
def test_who_and_what_the_payment_names(
    change: dict[str, object], verdict: str, words: str
) -> None:
    firms = [replace(S1, former_ids=("s0",)), Payee("s2", "Corvane", (Account("US2", 1, "bank"),)),
             Payee("s3", "Dunmere", active=False)]  # fmt: skip
    d = ask(book(payees=firms), **change)
    assert d.verdict == verdict and words in says(d)


@pytest.mark.parametrize(
    ("change", "verdict", "words"),
    [
        ({"orders": []}, "hold", "no order for it"),
        ({"goods": []}, "hold", "Nothing is recorded as received"),
        ({"goods": [replace(DN, id="DN-5")]}, "hold", "no record of delivery DN-1"),
        ({"goods": [replace(DN, at=NOW + 1)]}, "hold", "Nothing is recorded as received"),
        ({"orders": [replace(PO, total_minor=None)]}, "hold", "40.00 USD of tax and charges"),
        ({"orders": [replace(PO, status="cancelled")]}, "stop", "Order PO-1 was cancelled"),
        ({"orders": [replace(PO, payee="s2")]}, "stop", "placed with another company"),
        ({"orders": [replace(PO, currency="EUR")]}, "stop", "is in EUR, not USD"),
        ({"invoices": [replace(INV, currency="EUR")]}, "stop", "INV-1 is in EUR, not USD"),
        ({"invoices": [replace(INV, status="cancelled")]}, "stop", "INV-1 was cancelled"),
        ({"invoices": [INV, replace(INV, total_minor=53_000)]}, "hold", "two different records"),
        ({"orders": [PO, replace(PO, total_minor=99_000)]}, "hold", "two different records"),
        ({"paid": [Paid("s1", 100, "EUR", NOW, "INV-1")]}, "hold", "in another currency"),
    ],
)
def test_records_that_are_missing_or_disagree(
    change: dict[str, object], verdict: str, words: str
) -> None:
    d = ask(book(**change))
    assert d.verdict == verdict and words in says(d)


def test_a_person_can_accept_a_bill_with_no_goods_but_not_a_cent_more() -> None:
    c = pays(book(goods=[]))
    c.approve(c.pay(BILL), "dana")
    assert c.pay(BILL).paid
    dearer = pays(book(goods=[]))
    assert dearer.pay(replace(BILL, amount_minor=54_001)).decision.verdict == "stop"


def test_a_reissued_invoice_replaces_the_cancelled_one() -> None:
    assert ask(book(invoices=[replace(INV, total_minor=1, status="cancelled"), INV])).approved


def test_the_supplier_cannot_jump_the_queue_with_an_early_date() -> None:
    late = replace(INV, id="INV-2", goods=(), issued_at=1, received_at=day(20))
    both = book(invoices=[late, INV])
    assert ask(both).approved
    assert ask(both, reference="INV-2").verdict == "stop"
    # nobody wrote down which came first, so neither is paid until somebody does
    unclear = book(invoices=[replace(late, received_at=None), INV])
    assert ask(unclear).verdict == ask(unclear, reference="INV-2").verdict == "stop"
    # money already sent settles it, whatever the dates say
    was = book(invoices=[replace(late, received_at=day(1)), INV],
               paid=[paid(54_000, reference="INV-1", intent="x")])  # fmt: skip
    assert ask(was, reference="INV-2").verdict == "stop"


def test_two_suppliers_may_use_the_same_numbers() -> None:
    firms = [S1, Payee("s2", "Corvane", (Account("US2", 1, "bank"),))]
    theirs = [replace(INV, payee="s2", order="PO-2"), INV]
    assert ask(book(payees=firms, invoices=theirs)).approved


def test_an_order_that_replaces_another_takes_over_its_records() -> None:
    new = replace(PO, id="PO-9", replaces=("PO-1",))
    gone = replace(PO, status="cancelled")
    assert ask(book(orders=[gone, new])).approved
    d = ask(book(orders=[PO, new], invoices=[]), reference="PO-1")
    assert d.verdict == "stop" and "replaced by PO-9" in says(d)
    earlier = replace(INV, id="INV-0", payee="s0", goods=("dn 1",), received_at=day(1))
    firms = [replace(S1, former_ids=("s0",))]
    d = ask(book(payees=firms, orders=[gone, new], invoices=[earlier, INV]))
    assert d.verdict == "stop" and "Delivery DN-1 is also billed on INV-0" in says(d)


def test_charges_need_room_in_the_order() -> None:
    fee = replace(INV, other_minor=9_000, total_minor=63_000)
    d = ask(book(invoices=[fee]), amount_minor=63_000)
    assert d.suggested_minor == 54_000 and "40.00 USD left for tax and charges" in says(d)
    lump = replace(INV, lines=(), tax_minor=0)  # a bill with no lines
    assert ask(book(invoices=[lump])).approved
    short = book(invoices=[lump], goods=[replace(DN, lines=(Line("lamp", 5),))])
    assert ask(short).suggested_minor == 29_000


def test_a_credit_larger_than_the_bill_leaves_nothing_to_pay() -> None:
    d = ask(book(credits=[replace(CN, amount_minor=60_000)]), amount_minor=1)
    assert d.verdict == "stop" and "Nothing is due on INV-1" in says(d)
    unused = [replace(CN, invoice="INV-7"), replace(CN, payee="s2"), replace(CN, currency="EUR")]
    assert ask(book(credits=unused)).approved


def test_a_cent_of_rounding_does_not_stop_a_right_payment() -> None:
    odd = replace(INV, lines=(Line("lamp", 10, 3_333),), tax_minor=2_750, total_minor=36_080)
    order = replace(PO, lines=odd.lines, total_minor=36_080)
    seven = [replace(DN, lines=(Line("lamp", 7),))]
    assert ask(book(orders=[order], invoices=[odd], goods=seven), amount_minor=25_256).approved


def test_currencies_without_cents_and_a_different_scale() -> None:
    yen = book(orders=[replace(PO, currency="JPY")], invoices=[replace(INV, currency="JPY")],
               goods=[])  # fmt: skip
    m = Mandate("m1", "acme", "buyer", "JPY", 10**6, 10**6, 0, NOW + 1)
    i = replace(BILL, currency="JPY", amount_minor=60_000)
    d = Scrumple(m, facts=[yen], now=lambda: NOW).authorize(i).decision
    assert "Only 54,000 JPY" in says(d)
    d = Scrumple(replace(m, scale=2), facts=[yen], now=lambda: NOW).authorize(
        replace(i, scale=2)).decision  # fmt: skip
    assert d.verdict == "stop" and "different units" in says(d)


# --- accounts -----------------------------------------------------------------------------

MOVED = replace(S1, accounts=(*S1.accounts, Account("US200", day(25), "bank")))


def test_a_changed_account_holds_until_one_payment_went_through() -> None:
    d = ask(book(payees=[MOVED]), account="us 200")
    assert d.verdict == "hold" and "changed on 25 January 2027" in says(d)
    one = Paid("s1", 1_000, "USD", day(27), "INV-0")
    assert ask(book(payees=[MOVED], paid=[one]), account="US200").approved
    assert ask(book(payees=[MOVED], paid=[one])).verdict == "stop"  # the old account


def test_a_change_nobody_confirmed_holds_the_old_account_too() -> None:
    for new in (Account("US200"), Account("US200", day(25), "new_contact")):
        d = ask(book(payees=[replace(S1, accounts=(*S1.accounts, new))]))
        assert d.verdict == "hold" and "nobody confirmed" in says(d)
    old = replace(S1, accounts=(Account("US001"), *S1.accounts))  # replaced long ago
    assert ask(book(payees=[old])).approved


def test_two_accounts_verified_at_the_same_moment_disagree() -> None:
    two = replace(S1, accounts=(Account("US100", 1, "bank"), Account("US200", 1, "bank")))
    d = ask(book(payees=[two]))
    assert d.verdict == "hold" and "disagree about the account" in says(d)


def test_a_new_payee_that_looks_like_one_we_pay() -> None:
    fake = Payee("s8", "Birchvvay", (Account("US8", 1, "bank"),))
    bills = [replace(INV, payee="s8")]
    firms, orders = [S1, fake], [replace(PO, payee="s8")]
    old = [Paid("s1", 5_000, "USD", day(1), "INV-0")]
    b = book(payees=firms, orders=orders, invoices=bills, paid=old)
    d = ask(b, payee="s8", account="US8")
    assert d.verdict == "hold" and "looks like Birchway (s1)" in says(d)
    known = replace(b, paid=[*old, replace(old[0], payee="s8")])
    assert ask(known, payee="s8", account="US8").approved


def test_a_card_payment_needs_no_account_and_payees_alone_ask_for_no_invoice() -> None:
    d = ask(Book([S1], now=lambda: NOW), rail="card", account=None, reference=None)
    assert d.approved
    assert ask(Book(now=lambda: NOW)).verdict == "hold"  # no records: nobody confirms the payee


# --- the promise --------------------------------------------------------------------------

small = st.integers(0, 6)


@settings(max_examples=150, deadline=None)
@given(
    st.lists(st.tuples(small, small, st.booleans()), min_size=1, max_size=4),
    st.lists(st.tuples(st.integers(1, 6), st.integers(1, 200), small, st.none() | small),
             min_size=1, max_size=4),
    st.lists(st.tuples(st.integers(0, 4), st.integers(1, 1_500)), min_size=1, max_size=12),
    st.integers(0, 300),
)  # fmt: skip
def test_whatever_is_billed_no_more_is_paid_than_arrived(
    came: list[tuple[int, int, bool]],
    billed: list[tuple[int, int, int, int | None]],
    tries: list[tuple[int, int]],
    held: int,
) -> None:
    """Ten of a thing at 1.00, with 0.80 of tax agreed. Any deliveries, returns, bills and
    payments, some of them straight on the order. A new bill turns up after every try, and
    may claim to be the oldest."""
    order = Order("PO-1", "s1", "USD", (Line("x", 10, 100),), 1_080, held_back_minor=held)
    goods = [Goods(f"D{n}", "PO-1", (Line("x", q),), at, back)
             for n, (q, at, back) in enumerate(came) if q]  # fmt: skip
    bills = [Invoice(f"B-{n}", "s1", "USD", q * p + tax, (Line("x", q, p),), tax, order="PO-1",
                     received_at=at) for n, (q, p, tax, at) in enumerate(billed)]  # fmt: skip
    rows: list[Paid] = []
    here = bills[:1]
    c = pays(Book([S1], [order], goods, here, [], rows, now=lambda: NOW))
    for n, (which, amount) in enumerate(tries):
        ref = f"B-{which}" if which < len(bills) else "PO-1"
        if c.pay(replace(BILL, id=f"t{n}", amount_minor=amount, reference=ref)).paid:
            rows.append(Paid("s1", amount, "USD", n, ref, "PO-1", f"t{n}"))
        here += bills[len(here) : len(here) + 1]
    kept = sum(-g.lines[0].quantity if g.returned else g.lines[0].quantity for g in goods)
    assert sum(r.amount_minor for r in rows) <= max(0, 100 * min(10, max(kept, 0)) + 80 - held)


def test_bills_for_parts_of_one_order_are_each_paid() -> None:
    b = book(orders=[PO14], goods=[DN0, DN], invoices=[EARLY, INV])
    c = pays(b)
    assert c.pay(replace(BILL, id="0", reference="INV-0", amount_minor=20_000)).paid
    assert c.pay(BILL).paid
    assert bill(replace(b, goods=[DN0, DN, BACK])) == "stop"


def test_a_shop_order_is_checked_against_the_order_alone() -> None:
    one = Order("J-1", "s1", "USD", (Line("lamp", 1, 24_900),))
    c = pays(Book([S1], [one], now=lambda: NOW))
    assert c.pay(LAMP).paid
    with pytest.raises(PayError):
        c.pay(replace(LAMP, amount_minor=1))
    i: Intent = replace(LAMP, id="j2", amount_minor=25_000)
    assert pays(Book([S1], [one], now=lambda: NOW)).pay(i).decision.verdict == "stop"


def test_orders_that_do_not_price_each_thing() -> None:
    bare = replace(PO, lines=(Line("lamp", 10),))
    some = [replace(DN, lines=(Line("lamp", 4),))]
    assert ask(book(orders=[bare])).approved
    assert ask(book(orders=[replace(PO, lines=())])).approved
    short = ask(book(orders=[bare], goods=some))
    # the bill's own price, for the four that came; and nobody agreed to that price
    assert short.verdict == "stop" and "Only 216.00 USD is due" in says(short)
    five = [replace(INV, lines=(Line("lamp", 5, 10_000),))]  # half of it, at the price of all
    half = [replace(DN, lines=(Line("lamp", 5),))]
    d = ask(book(orders=[bare], goods=half, invoices=five))
    assert d.verdict == "hold" and "did not come in full" in says(d)
    lump = [replace(INV, lines=())]
    d = ask(book(orders=[bare], goods=some, invoices=lump))
    assert d.verdict == "hold" and "did not come in full" in says(d)
    unpriced = [replace(INV, lines=(Line("lamp", 10),))]
    assert ask(book(orders=[bare], goods=some, invoices=unpriced)).verdict == "stop"
    d = ask(book(orders=[replace(bare, total_minor=None)], invoices=unpriced))
    assert d.verdict == "hold" and "does not say what it costs" in says(d)


def test_an_order_paid_in_advance_comes_off_its_invoice_without_a_row() -> None:
    now = [book(invoices=[])]

    class Ours:
        def seeing(self, i: Intent, store: MemoryStore) -> object:
            return now[0].seeing(i, store)

        def terms(self, i: Intent) -> object:
            raise AssertionError("the store was not passed on")

    c = pays(Ours())  # type: ignore[arg-type]
    assert c.pay(replace(BILL, id="dep", amount_minor=10_000, reference="PO-1")).paid
    now[0] = BOOK
    d = c.pay(BILL).decision
    assert d.verdict == "stop" and "100.00 USD was paid or is being paid on the order" in says(d)
    assert c.pay(replace(BILL, id="rest", amount_minor=44_000)).paid
    c.refund("dep")
    assert c.pay(replace(BILL, id="again", amount_minor=10_000)).paid


def test_a_row_the_store_has_never_heard_of_counts() -> None:
    """A new store, after a restart without `SqliteStore`, does not wipe our own records."""
    row = paid(54_000, reference="INV-1", intent="long ago")
    assert ask(book(paid=[row])).verdict == "stop"
    assert all(t.relation != "deny" for t in book(paid=[row]).terms(BILL))  # no store: trusted


def test_a_supplier_with_a_new_number_is_not_paid_again() -> None:
    c = pays(BOOK)
    assert c.pay(BILL).paid
    c.facts = [book(payees=[replace(S1, id="s9", former_ids=("s1",))])]
    again = c.pay(replace(BILL, id="p2", payee="s9")).decision
    assert again.verdict == "stop" and "INV-1 is paid in full" in says(again)


def test_two_bills_for_the_same_goods_when_scrumple_paid_the_first() -> None:
    late = replace(INV, id="INV-2", goods=(), received_at=None)
    c = pays(BOOK)
    assert c.pay(BILL).paid
    c.facts = [book(invoices=[replace(INV, received_at=None), late])]
    assert c.pay(replace(BILL, id="p2", reference="INV-2")).decision.verdict == "stop"


def test_two_records_of_one_thing_give_the_same_answer_in_any_order() -> None:
    moved = replace(S1, accounts=(Account("US200", 2, "known_contact"),))
    dear = replace(INV, total_minor=90_000, lines=())
    for two in ([S1, moved], [moved, S1]):
        d = ask(book(payees=two))
        assert d.verdict == "hold" and "two different records of Birchway" in says(d)
    for bills in ([INV, dear], [dear, INV]):
        assert ask(book(invoices=bills, orders=[replace(PO, total_minor=90_000)])).verdict == "hold"
        assert ask(book(invoices=bills), amount_minor=90_001).verdict == "stop"


def test_an_account_whose_case_matters() -> None:
    sol, eth = "7VfCXTUXx5WJV5JADk17DUJ4ksgau7utNKj4b963voxs", "0xAbCdEf0123456789"
    firm = replace(S1, accounts=(Account(sol, 1, "bank"),))
    coin = {"rail": "stablecoin"}
    assert ask(book(payees=[firm]), account=sol, **coin).approved
    for rail in ("stablecoin", "ach"):
        assert ask(book(payees=[firm]), account=sol.lower(), rail=rail).verdict == "stop"
    firm = replace(S1, accounts=(Account(eth, 1, "bank"),))
    assert ask(book(payees=[firm]), account=eth.lower(), **coin).approved
    firm = replace(S1, accounts=(Account("DE89 3704 0044", 1, "bank"),))
    assert ask(book(payees=[firm]), account="de8937040044").approved


@pytest.mark.parametrize(
    "make",
    [
        lambda: replace(CN, currency="usd"),
        lambda: replace(CN, amount_minor=-5),
        lambda: replace(INV, total_minor=80.5),  # type: ignore[arg-type]
        lambda: replace(PO, held_back_minor=-1),
        lambda: replace(paid(1), amount_minor="1"),  # type: ignore[arg-type]
        lambda: Line("lamp", 1, 2.5),  # type: ignore[arg-type]
    ],
)
def test_a_record_that_would_count_for_nothing_is_refused(make: Callable[[], object]) -> None:
    with pytest.raises(PayError) as e:
        make()
    assert e.value.code in ("bad_record", "bad_amount")
    assert paid(-5).amount_minor == -5  # money that came back
