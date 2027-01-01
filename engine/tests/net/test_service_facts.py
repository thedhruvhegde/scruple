"""Records: what the company knows decides, and reading a few of them is as good as all."""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from scruple.net.facts import RECORDS, Known, Records
from scruple.net.store import SqlTx
from scruple.pay import Book, Intent, decide, parse

from .test_service import refused
from .world import ACCOUNT, DAY, ERP, NOW, World, intent, line, why


def put(w: World, kind: Any, id: str, **body: Any) -> dict[str, Any]:
    return w.net.put_record(ERP, kind, id, body)


def order(w: World, id: str = "PO-1", n: int = 10, **k: Any) -> None:
    lines = [{"item": "chair", "quantity": n, "unit_minor": 1_000}]
    put(w, "order", id, **{"payee": "s1", "currency": "USD", "lines": lines, **k})


def invoice(w: World, id: str, n: int = 10, **k: Any) -> None:
    lines = [{"item": "chair", "quantity": n, "unit_minor": 1_000}]
    put(w, "invoice", id, **{"payee": "s1", "currency": "USD", "total_minor": n * 1_000,
                             "lines": lines, "order": "PO-1", **k})  # fmt: skip


def goods(w: World, id: str = "D-1", n: int = 10) -> None:
    put(w, "receipt_of_goods", id, order="PO-1", lines=[{"item": "chair", "quantity": n}], at=NOW)


def test_order_goods_and_invoice_agree(w: World) -> None:
    order(w)
    goods(w, n=6)
    invoice(w, "INV-7")
    short = w.ask("p1", 10_000, reference="INV-7")
    assert short["status"] == "stopped"
    assert any("6 received" in t for t in why(short))
    assert w.ask("p2", 6_000, reference="INV-7")["status"] == "approved"
    goods(w, "D-2", 4)
    assert w.ask("p3", 4_000, reference="INV-7")["status"] == "approved"  # the rest
    assert w.ask("p4", 1, reference="INV-7")["status"] == "stopped"


def test_the_same_goods_on_a_second_invoice(w: World) -> None:
    order(w)
    goods(w)
    invoice(w, "INV-7")
    w.at += DAY  # the one we got first has first claim
    invoice(w, "INV-8")
    assert w.ask("p1", 10_000, reference="INV-7")["status"] == "approved"
    assert w.ask("p2", 10_000, reference="INV-8")["status"] == "stopped"


def test_a_credit_note_comes_off(w: World) -> None:
    order(w)
    goods(w)
    invoice(w, "INV-7")
    put(w, "credit", "CN-1", payee="s1", currency="USD", amount_minor=2_500, invoice="INV-7")
    answer = w.ask("p1", 10_000, reference="INV-7")
    assert answer["decision"]["suggested_minor"] == 7_500


def test_an_invoice_paid_by_hand_last_week(w: World) -> None:
    order(w)
    goods(w)
    invoice(w, "INV-7")
    w.bank(line("b1", 10_000, reference="INV 7", payee="s1", at=NOW - 7 * DAY))
    answer = w.ask("p1", 10_000, reference="INV-7")
    assert answer["status"] == "stopped"
    assert any("paid" in t for t in why(answer))


def test_two_suppliers_may_use_one_invoice_number(w: World) -> None:
    w.payee("s2", "Birch Paper", "GB22BIRCH0000054321")
    for payee in ("s1", "s2"):
        put(w, "invoice", "INV-1", payee=payee, currency="USD", total_minor=5_000)
    first = w.ask("p1", 5_000, reference="INV-1")
    assert why(first) == ["INV-1 asks for 50.00 USD, and we have no order for it"]
    other = w.ask("p2", 5_000, reference="INV-9")
    assert why(other) == ["We have no invoice or order INV-9 on record"]


def test_an_unknown_supplier_with_a_known_name(w: World) -> None:
    answer = w.ask(payee="Oak Furnitura", reference=None)
    assert answer["status"] == "held"
    assert any("Did you mean Oak Furniture" in t for t in why(answer))


def test_a_first_payment_to_a_lookalike(w: World) -> None:
    w.ask("p1")
    w.bank(line("b1", 10_000, intent="p1"))
    w.payee("s2", "Oak Furniturre", "GB22")
    answer = w.ask("p2", payee="s2", account="GB22")
    assert any("was never paid before and looks like Oak" in t for t in why(answer))
    assert w.ask("p3")["status"] == "approved"


def test_an_agreed_price_in_a_contract(w: World) -> None:
    price = {"about": "amount", "relation": "at_most", "value": 9_000, "source": "agent",
             "text": "The contract says 90.00 a month"}  # fmt: skip
    put(w, "contract", "C-1", payee="s1", terms=[price])
    answer = w.ask()
    assert answer["status"] == "stopped"
    assert "The contract says 90.00 a month" in why(answer)


def test_a_record_is_read_strictly(w: World) -> None:
    with refused("bad_input"):
        put(w, "payee", "s9", name="Elm", acounts=[])
    assert put(w, "payee", "s9", name="Elm")["version"] == 1
    assert put(w, "payee", "s9", name="Elm Ltd")["version"] == 2


# --- a few records, or all of them ---------------------------------------------------------

NAME = {"order": "PO-{}", "invoice": "INV-{}", "payee": "s{}", "receipt_of_goods": "D-{}",
        "credit": "CN-{}"}  # fmt: skip
few = st.integers(0, 3)


@st.composite
def books(draw: st.DrawFn) -> list[tuple[str, str, dict[str, Any]]]:
    out: list[tuple[str, str, dict[str, Any]]] = []
    for n in range(4):
        accounts = [{"id": f"ACC{draw(few)}", "verified_at": NOW - 90 * DAY, "how": "bank"}]
        name = draw(st.sampled_from(["Oak Ltd", "Oak Ltdd", "Elm Ltd", "Birch"]))
        former = draw(st.lists(st.sampled_from(["s8", "s9"]), max_size=1))
        if draw(st.booleans()):
            out.append(("payee", f"s{n}", {"name": name, "accounts": accounts,
                                           "former_ids": former}))  # fmt: skip
    for n in range(4):
        lines = [{"item": "chair", "quantity": 1 + draw(few), "unit_minor": 100}]
        base = {"payee": f"s{draw(st.integers(0, 1))}", "currency": "USD", "lines": lines}
        if draw(st.booleans()):
            replaces = [f"PO-{x}" for x in draw(st.lists(few, max_size=1)) if x != n]
            out.append(("order", f"PO-{n}", {**base, "replaces": replaces}))
        if draw(st.booleans()):
            bill = {**base, "total_minor": 100 * (1 + draw(few)), "order": f"PO-{draw(few)}",
                    "received_at": NOW - draw(few)}  # fmt: skip
            out.append(("invoice", f"INV-{n}", bill))
        if draw(st.booleans()):
            out.append(("receipt_of_goods", f"D-{n}",
                        {"order": f"PO-{draw(few)}", "lines": lines, "at": NOW - 1}))  # fmt: skip
        if draw(st.booleans()):
            out.append(("credit", f"CN-{n}", {"payee": base["payee"], "currency": "USD",
                                              "amount_minor": 50, "invoice": None}))  # fmt: skip
    return out


@settings(max_examples=150, deadline=None)
@given(
    books(),
    st.sampled_from(["s0", "s1", "s2", "s8", "oak ltd"]),
    st.sampled_from([None, "INV-0", "inv 1", "PO-0", "PO-1", "PO-2", "X"]),
    st.integers(1, 500),
    few,
)
def test_the_few_records_say_what_all_of_them_would(
    records: list[tuple[str, str, dict[str, Any]]],
    payee: str,
    reference: str | None,
    amount: int,
    account: int,
) -> None:
    w = World()
    w.net.put_record(ERP, "payee", "s1", {"name": "Oak Ltd"})
    i: Intent = intent(amount=amount, payee=payee, reference=reference, account=f"ACC{account}")
    rows: dict[str, dict[str, Any]] = {k: {} for k in NAME}
    rows["payee"]["s1"] = {"name": "Oak Ltd"}
    for kind, id, body in records:
        w.net.put_record(ERP, kind, id, body)  # type: ignore[arg-type]
        rows[kind][id] = body

    def all_of(kind: Any) -> tuple[Any, ...]:
        return tuple(parse(RECORDS[kind], {**b, "id": n}) for n, b in rows[kind].items())

    book = Book(all_of("payee"), all_of("order"), all_of("receipt_of_goods"), all_of("invoice"),
                all_of("credit"), now=lambda: NOW)  # fmt: skip
    with w.db.begin("acme", write=False) as tx:
        some = decide(i, Records(tx, NOW, Known()).terms(i), now=NOW)
    every = decide(i, book.terms(i), now=NOW)
    assert some.verdict == every.verdict
    assert {(f.about, f.result) for f in some.findings} == {
        (f.about, f.result) for f in every.findings}  # fmt: skip
    assert ACCOUNT not in str(some)


def test_a_contract_ends_by_our_clock_not_by_the_agents(w: World) -> None:
    end = {"about": "made_at", "relation": "at_most", "value": NOW + DAY, "source": "record",
           "text": "The contract has ended"}  # fmt: skip
    put(w, "contract", "C-1", payee="s1", terms=[end])
    assert w.ask()["status"] == "approved"
    w.at += 2 * DAY
    assert why(w.ask("p2")) == why(w.ask("p3", made_at=NOW)) == ["The contract has ended"]


def test_deliveries_and_returns_with_one_number_are_kept_apart(w: World) -> None:
    order(w)
    order(w, "PO-2")
    goods(w)
    invoice(w, "INV-7")
    for name, n in (("PO-1", 8), ("PO-2", 1)):  # both went back as D-1
        put(w, "receipt_of_goods", "D-1", order=name, returned=True,
            lines=[{"item": "chair", "quantity": n}], at=NOW)  # fmt: skip
    assert w.ask("p1", 10_000, reference="INV-7")["status"] == "stopped"
    assert w.ask("p2", 2_000, reference="INV-7")["status"] == "approved"


def test_all_payees_are_read_once_and_then_only_what_changed(
    w: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    w.payee("s2", "Elm Ltd", "GB22")
    w.ask()
    w.bank(line("b1", 10_000, intent="p1"))

    def ask(id: str, name: str) -> list[str]:
        return why(w.ask(id, payee=name, reference=None))

    assert "Did you mean Elm Ltd" in ask("p2", "elm ltd.")[0]
    read, docs = list[str](), SqlTx.docs

    def counted(tx: SqlTx, kind: Any, **k: Any) -> Any:
        found = docs(tx, kind, **k)
        read.extend(d.id for d in found if kind == "payee")
        return found

    monkeypatch.setattr(SqlTx, "docs", counted)
    w.payee("s2", "Birch Paper", "GB22")
    assert "Did you mean" not in ask("p3", "elm ltd.")[0]
    assert "Did you mean Birch Paper" in ask("p4", "birch papr")[0]
    assert read == ["s2"]


def test_names_in_our_reasons_are_short(w: World) -> None:
    for bad in ({"reference": ""}, {"reference": "x" * 101}, {"facts": {"payee_name": "x" * 101}}):
        with refused("bad_input"):
            w.ask(**bad)
