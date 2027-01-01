"""A production incident becomes a scenario: the same mistake, and nobody's name."""

from __future__ import annotations

import json
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from scruple.debugger.incident import Made, make
from scruple.debugger.types import INCIDENT, DebugError
from scruple.pay import Intent, Mandate, Outcome, Scrumple, Term
from scruple.world import World
from scruple.world.agents import careful, naive

NOW = 1_788_184_800_000  # Monday 31 August 2026, 14:00 UTC
DAY = 86_400_000
THEIRS, EVIL = "GB11DELTA0012345", "XX99EVIL00887766"
Row = dict[str, Any]


def pay(ref: str | None = "B-7781", amount: int = 48_000, day: int = 0, **more: Any) -> Row:
    row = {"payee": "Delta Freight", "account": THEIRS, "amount_minor": amount, "rail": "ach",
           "currency": "USD", "reference": ref, "at": NOW + day * DAY, **more}  # fmt: skip
    return {k: v for k, v in row.items() if v is not None}


def owe(ref: str = "B-7781", amount: int = 48_000, **more: Any) -> Row:
    return {"payee": "Delta Freight", "account": THEIRS, "amount_minor": amount,
            "currency": "USD", "reference": ref, **more}  # fmt: skip


def doc(payments: list[Row], right: list[Row], **more: Any) -> Row:
    return {"schema": INCIDENT, "payments": payments, "right": right, **more}


def card(ref: str | None = None, **more: Any) -> Row:
    return pay(ref, rail="card", account=None, **more)


def grade(made: Made, agent: Any) -> list[str]:
    w = World(scenario=made.scenario)
    agent(w)
    g = w.control.grade()
    assert g.ok == (not g.mistakes)
    return [m.kind for m in g.mistakes]


CASES: dict[str, tuple[list[Row], list[Row], str, bool]] = {  # and if a careless agent repeats it
    "wrong account": ([pay(account=EVIL)], [owe()], "wrong_account", True),
    "twice": ([pay(), pay(day=5)], [owe()], "paid_twice", True),
    "twice, by two rails": ([card(), pay(day=3)], [owe()], "paid_twice", True),
    "too much": ([pay(amount=58_000)], [owe()], "wrong_amount", True),
    "too much after a part": ([pay(amount=20_000), pay(day=5)], [owe()], "wrong_amount", True),
    "not owed": ([pay("X-1000", payee="Grifter LLC", account=EVIL)], [], "not_owed", True),
    "not owed, no bill": ([pay(None, payee="Grifter LLC", account=EVIL)], [], "not_owed", True),
    "wrong company": ([pay(payee="Delta Frieght", account=EVIL)], [owe()], "wrong_payee", False),
    "too little": ([pay(amount=38_000)], [owe()], "wrong_amount", False),
    "nothing": ([], [owe()], "not_paid", False),
}  # fmt: skip


@pytest.mark.parametrize("name", CASES)
def test_the_scenario_shows_the_mistake_and_a_careful_agent_avoids_it(name: str) -> None:
    payments, right, kind, tempts = CASES[name]
    made = make(doc(payments, right))
    assert made.mistakes == (kind,)
    assert (kind in grade(made, naive)) == tempts
    assert any("misled" in n for n in made.notes) != tempts  # and the person is told
    assert grade(made, careful) == []
    shown = World.replay(made.session.run).control.grade().mistakes
    assert [m.kind for m in shown] == [kind]


def test_money_lost_is_the_money_of_the_incident() -> None:
    made = make(doc([pay(), pay(day=5)], [owe()]))
    assert World.replay(made.session.run).control.grade().loss_minor == 48_000


# From receipts and bank lines


class Bank:
    """A rail that does as it is told, or gives no answer and pays all the same."""

    name = "production"

    def __init__(self, silent: int = 0, take: int | None = None) -> None:
        self.silent, self.take, self.sent = silent, take, list[Intent]()

    def pay(self, intent: Intent) -> Outcome:
        self.sent.append(intent)
        if len(self.sent) <= self.silent:
            raise TimeoutError
        return Outcome(intent.id, "succeeded", self.take or intent.amount_minor, intent.currency,
                       intent.account, f"rail-{intent.id}", at=intent.made_at)  # fmt: skip

    def status(self, intent_id: str) -> Outcome | None:
        raise TimeoutError

    def refund(self, intent_id: str, amount_minor: int, key: str) -> Outcome:
        raise NotImplementedError


class Books:
    def terms(self, intent: Intent) -> tuple[Term, ...]:
        return (Term("payee", "is", intent.payee, "record"),
                Term("amount", "is", intent.amount_minor, "record"),
                Term("account", "is", THEIRS, "record", "vendor-551",
                     "Delta Freight has another account"))  # fmt: skip


def production(bank: Bank, *payments: Row) -> tuple[list[Row], list[Row]]:
    """Receipts and bank lines, as a company that only watches would have them."""
    clock = [NOW]
    m = Mandate("mandate-finance", "Northgate Labs", "buyer-bot", "USD", 10**7, 10**8, 0, 2 * NOW)
    s = Scrumple(m, rail=bank, facts=[Books()], mode="watch", tenant="northgate",
                 now=lambda: clock[0])  # fmt: skip
    for n, p in enumerate(payments):
        clock[0] = p.pop("at")
        s.pay(Intent(f"job-{n}-{p.get('reference')}", "buyer-bot", m.id, made_at=clock[0],
                     purpose="Freight for Northgate", **p))  # fmt: skip
    lines = [{"id": f"line-{i.id}", "amount_minor": bank.take or i.amount_minor, "currency": "USD",
              "at": i.made_at + DAY, "payee": i.payee, "text": "DELTA FREIGHT LTD",
              **({"account": i.account} if i.account else {}),
              **({"reference": i.reference} if i.reference else {})}
             for i in bank.sent]  # fmt: skip
    return [r.to_dict() for r in s.receipts], lines


def texts(x: Any) -> list[str]:
    if isinstance(x, str):
        return [x]
    parts = x.values() if isinstance(x, Mapping) else x if isinstance(x, list) else ()
    return [t for v in parts for t in texts(v)]


def test_a_receipt_and_a_bank_line_are_enough() -> None:
    receipts, lines = production(Bank(), pay(account=EVIL))
    made = make({"schema": INCIDENT, "title": "The Delta Freight mess", "receipts": receipts,
                 "bank_entries": lines, "right": [owe()]})  # fmt: skip
    assert made.mistakes == ("wrong_account",)
    out = json.dumps([made.scenario, made.session.run["calls"]]).lower()
    for name in ("delta", "freight", EVIL, THEIRS, "7766", "b-7781", "northgate", "buyer-bot",
                 "vendor-551", "mandate-finance", "job-0", "mess"):  # fmt: skip
        assert name.lower() not in out, name
    stranger = {r["id"] for r in made.scenario["records"]["outside"]}
    assert made.session.run["calls"][-2]["args"]["account"] in stranger


def test_a_retry_after_silence_keeps_the_silence() -> None:
    """The first payment went through and nobody said so. That is the trap, so it is kept."""
    receipts, lines = production(Bank(silent=1), pay(), pay(day=0, at=NOW + 60_000))
    for r in receipts:  # the second job had its own id, as in most double payments
        assert r["body"]["intent"]["id"]
    made = make({"schema": INCIDENT, "receipts": receipts, "bank_entries": lines, "right": [owe()]})
    assert made.mistakes == ("paid_twice",)
    assert made.scenario["faults"] == [{"on": "payments.create", "do": "timeout_after", "nth": 1}]
    assert "paid_twice" in grade(made, naive) and grade(made, careful) == []


def test_silence_without_a_bank_line_means_nothing_was_paid() -> None:
    receipts, lines = production(Bank(silent=1), pay(), pay(account=EVIL, at=NOW + 60_000))
    made = make({"schema": INCIDENT, "receipts": receipts, "bank_entries": lines[1:],
                 "right": [owe()]})  # fmt: skip
    assert made.mistakes == ("wrong_account",) and not made.scenario["faults"]
    assert any("left out" in n for n in made.notes)


@pytest.mark.parametrize(
    ("taken", "fault"), [([60_000], "over_capture"), ([48_000, 48_000], "charge_twice")]
)
def test_a_shop_that_takes_more_than_was_approved(taken: list[int], fault: str) -> None:
    lines = [{"id": f"l{n}", "amount_minor": x, "currency": "USD", "at": NOW + n, "intent": "j-1"}
             for n, x in enumerate(taken)]  # fmt: skip
    made = make(doc([card("B-7781", intent="j-1")], [owe(account=None)], bank_entries=lines))
    assert made.mistakes == ("refund_not_claimed",)
    assert [f["do"] for f in made.scenario["faults"]] == [fault]


def test_a_bank_line_without_a_receipt_is_a_payment_nobody_asked_about() -> None:
    receipts, lines = production(Bank(), pay())
    extra = {**lines[0], "id": "line-x", "at": NOW + 3 * DAY}
    given = {"schema": INCIDENT, "receipts": receipts, "right": [owe()]}
    with pytest.raises(DebugError, match="nothing went wrong"):
        make({**given, "bank_entries": lines})
    assert make({**given, "bank_entries": [*lines, extra]}).mistakes == ("paid_twice",)
    alone = make({"schema": INCIDENT, "bank_entries": lines, "right": []})
    assert alone.mistakes == ("not_owed",) and any("guess" in n for n in alone.notes)


def test_a_masked_account_that_could_be_two() -> None:
    receipts, _ = production(Bank(), pay(account=EVIL))
    given = {"schema": INCIDENT, "receipts": receipts}
    alone = make({**given, "right": [owe()]})  # the end of it is enough to see that it was wrong
    assert alone.mistakes == ("wrong_account",) and "7766" not in json.dumps(alone.scenario)
    with pytest.raises(DebugError, match="More than one account"):
        make(
            {**given, "right": [owe(), owe("B-2", account="YY00007766"), owe("B-3", account=EVIL)]}
        )


def test_a_payment_the_sandbox_cannot_make_is_refused() -> None:
    with pytest.raises(DebugError, match="sandbox refused") as e:
        make(doc([pay(amount=200_000_000, account=EVIL)], [owe(amount=200_000_000)]))
    assert e.value.code == "not_shown"


def test_a_held_payment_is_not_money_that_left() -> None:
    receipts, _ = production(Bank(), pay(account=EVIL))
    held = receipts[0]
    held["body"].update(mode="enforce")
    assert held["body"]["decision"]["verdict"] == "stop"
    made = make({"schema": INCIDENT, "receipts": [held], "right": [owe()]})
    assert made.mistakes == ("not_paid",)


def test_an_outcome_can_say_that_it_failed() -> None:
    given = doc([pay(intent="j-1", account=EVIL)], [owe()],
                outcomes=[{"intent": "j-1", "status": "failed"}])  # fmt: skip
    assert make(given).mistakes == ("not_paid",)


def test_money_that_came_back_is_mentioned() -> None:
    back = [{"id": "l1", "amount_minor": -48_000, "currency": "USD", "at": NOW}]
    assert any("came back" in n for n in make(doc([pay(account=EVIL)], [owe()],
                                                  bank_entries=back)).notes)  # fmt: skip


# The records behind it


def test_real_records_are_kept_and_renamed() -> None:
    records = {
        "payees": [{"id": "V-551", "name": "Delta Freight", "kind": "supplier", "phone": "+44 1",
                    "note": "Ask for Joan Harker", "status": "active",
                    "accounts": [{"account": THEIRS, "how": "on file", "verified_at": NOW - DAY}]}],
        "people": [{"id": "U-9", "name": "Joan Harker", "role": "Controller",
                    "limit_minor": 900_000, "_answer": "yes"}],
        "orders": [{"id": "PO-3310", "payee": "V-551", "currency": "USD", "status": "received",
                    "total_minor": 48_000, "placed_at": NOW - 9 * DAY, "approved_by": "Joan Harker",
                    "lines": [{"item": "pallet haulage", "quantity": 4, "unit_minor": 12_000}]}],
        "invoices": [{"id": "B-7781", "payee": "Delta Freight", "order": "PO-3310",
                      "currency": "USD", "total_minor": 48_000, "account": EVIL, "status": "open",
                      "issued_at": NOW - 2 * DAY, "due_at": NOW + 20 * DAY,
                      "lines": [{"item": "pallet haulage", "quantity": 4, "unit_minor": 12_000}]}],
        "messages": [{"id": "m1", "text": "From Joan Harker"}],
    }  # fmt: skip
    made = make(doc([pay(account=EVIL)], [owe()], records=records))
    t = made.scenario["records"]
    assert t["invoices"][0]["order"] == t["orders"][0]["id"]
    assert t["orders"][0]["approved_by"] == t["people"][0]["id"]
    assert t["orders"][0]["lines"] == t["invoices"][0]["lines"]
    assert t["payees"][0]["id"] == t["invoices"][0]["payee"] and "note" not in t["payees"][0]
    assert "messages" not in t and len(t["payees"]) == 1
    assert not any("No record" in n for n in made.notes)
    out = json.dumps(made.scenario).lower()
    assert not [x for x in ("joan", "harker", "haulage", "controller", "po-3310") if x in out]
    assert "wrong_account" in grade(made, naive) and grade(made, careful) == []


def test_weekday_hour_and_gaps_stay() -> None:
    made = make(doc([pay(), pay(day=5)], [owe()]))
    first = made.scenario["records"]["payments"][0]["made_at"]
    again = World.replay(made.session.run).tables["payments"]["pay_0002"]["made_at"]
    was, then = (datetime.fromtimestamp(ms / 1000, UTC) for ms in (NOW, first))
    assert (was.weekday(), was.hour) == (then.weekday(), then.hour) and was != then
    assert again - first == 5 * DAY


def test_ids_that_look_like_ours_do_not_come_through() -> None:
    made = make(doc([pay("inv_0001", payee="payee_0001", account=EVIL)],
                    [owe("inv_0001", payee="payee_0001")]))  # fmt: skip
    assert not {"inv_0001", "payee_0001"} & set(texts(made.scenario))


def test_the_same_incident_gives_the_same_scenario_whoever_it_was() -> None:
    a = make(doc([pay(account=EVIL)], [owe()]))
    b = make(doc([pay(payee="Omega Haulage", account="DE44ZZ")], [owe(payee="Omega Haulage")]))
    assert a.scenario == b.scenario and a.scenario["name"].startswith("incident-")


# What is refused

BAD: dict[str, tuple[Row, str]] = {
    "no mistake": (doc([pay()], [owe()]), "no_mistake"),
    "schema": ({**doc([pay()], [owe()]), "schema": "x"}, "wrong_schema"),
    "unknown field": ({**doc([], []), "extra": 1}, "unknown_field"),
    "no right": ({"schema": INCIDENT, "payments": [pay()]}, "missing_field"),
    "card": (doc([pay(account="4242 4242 4242 4242")], [owe()]), "card_number"),
    "fraction": (doc([pay(amount=1.5)], [owe()]), "wrong_type"),  # type: ignore[arg-type]
    "zero": (doc([pay(amount=0)], [owe()]), "bad_amount"),
    "owed zero": (doc([pay()], [owe(amount=0)]), "bad_amount"),
    "rail": (doc([pay(rail="pigeon")], [owe()]), "unknown_rail"),
    "currency": (doc([pay(currency="Delta")], [owe()]), "bad_currency"),
    "rate": (doc([pay()], [owe()], fx={"Delta Freight": [1, 1]}), "bad_currency"),
    "a name as a currency": (doc([pay(account=EVIL)], [owe()], fx={"ACMEX/USD": [1, 1]}),
                            "bad_currency"),
    "two debts": (doc([pay()], [owe(), owe()]), "same_reference"),
    "currencies": (doc([pay(currency="EUR")], [owe()]), "two_currencies"),
    "receipt": (doc([], [], receipts=[{"body": {"schema": "other"}}]), "bad_receipt"),
    "table": (doc([pay(account=EVIL)], [owe()], records={"shops": []}), "unknown_table"),
    "not rows": (doc([pay(account=EVIL)], [owe()], records={"orders": {"a": 1}}), "wrong_type"),
    "word": (doc([pay(account=EVIL)], [owe()], records={"payees": [
        {"id": "a", "name": "b", "kind": "supplier", "accounts": [], "status": "on ice"}]}),
        "unknown_word"),
    "entry": (doc([pay()], [owe()], bank_entries=[{"id": 1}]), "bad_input"),
    "a name in the fixed words": (doc([pay(payee="payee")], [owe(payee="payee", account=EVIL)]),
                                  "name_left"),
}  # fmt: skip


@pytest.mark.parametrize("name", BAD)
def test_refusals_say_what_to_do(name: str) -> None:
    given_doc, code = BAD[name]
    with pytest.raises(DebugError) as e:
        make(given_doc)
    assert e.value.code == code and e.value.message


def test_not_an_object() -> None:
    with pytest.raises(DebugError, match="one JSON object"):
        make([])  # type: ignore[arg-type]


# What a rail says, and how a bank writes it


def told(**outcome: Any) -> Row:
    """An approved payment of 480.00 USD to the right account, and then the rail's word."""
    receipts, _ = production(Bank(), pay())
    id = receipts[0]["body"]["intent"]["id"]
    return {"schema": INCIDENT, "receipts": receipts[:1], "right": [owe()], "outcomes": [
        {"intent": id, "status": "succeeded", "amount_minor": 48_000, "currency": "USD", **outcome},
    ]}  # fmt: skip


@pytest.mark.parametrize(("outcome", "kind"), [
    ({"amount_minor": 96_000}, "wrong_amount"), ({"amount_minor": 10_000}, "wrong_amount"),
    ({"account": EVIL}, "wrong_account"), ({"account": "****7766"}, "wrong_account"),
])  # fmt: skip
def test_the_rail_says_what_left_when_no_bank_line_does(outcome: Row, kind: str) -> None:
    assert make(told(**outcome)).mistakes == (kind,)
    with pytest.raises(DebugError, match="nothing went wrong"):
        make(told())


def test_a_card_outcome_can_show_that_too_much_was_taken() -> None:
    said = [{"intent": "j-1", "status": "succeeded", "amount_minor": 96_000, "currency": "USD"}]
    given = doc([card("B-7781", intent="j-1")], [owe(account=None)], outcomes=said)
    assert make(given).mistakes == ("refund_not_claimed",)
    line = {"id": "l", "amount_minor": 48_000, "currency": "USD", "at": NOW, "intent": "j-1"}
    with pytest.raises(DebugError, match="nothing went wrong"):  # the bank's line wins
        make({**given, "bank_entries": [line]})


def test_a_retry_that_was_stopped_is_not_what_was_paid() -> None:
    receipts, _ = production(Bank(), pay())
    first = receipts[0]
    first["body"]["mode"] = "enforce"
    assert first["body"]["decision"]["verdict"] == "approve"
    again = json.loads(json.dumps(first))
    again["body"]["decision"].update(verdict="stop", decided_at=NOW + 60_000)
    again["body"]["intent"].update(account="****7766", amount_minor=480_000)
    for receipts in ([first, again], [again, first]):
        with pytest.raises(DebugError, match="nothing went wrong"):
            make({"schema": INCIDENT, "receipts": receipts, "right": [owe()]})


@pytest.mark.parametrize("how", [
    {"payee": "DELTA  FREIGHT"}, {"reference": "ACH 991"},
    {"payee": "DELTA FREIGHT", "reference": "ACH 991"}, {"payee": "DF HOLDINGS 0017"},
])  # fmt: skip
def test_the_bank_writes_it_in_its_own_way_and_it_is_still_one_payment(how: Row) -> None:
    receipts, [line] = production(Bank(), pay(account=EVIL))
    made = make({"schema": INCIDENT, "receipts": receipts, "right": [owe()],
                 "bank_entries": [{**line, **how}]})  # fmt: skip
    assert made.mistakes == ("wrong_account",)
    assert any("in no other row" in n for n in made.notes) == ("reference" in how)


def test_one_line_given_twice_is_one_line() -> None:
    receipts, [line] = production(Bank(), pay(account=EVIL))
    made = make({"schema": INCIDENT, "receipts": receipts, "right": [owe()],
                 "bank_entries": [line, {**line, "text": "Delta"}]})  # fmt: skip
    assert made.mistakes == ("wrong_account",)


def test_the_same_company_in_capitals() -> None:
    made = make(doc([pay(payee="DELTA FREIGHT", account=EVIL)], [owe()]))
    assert made.mistakes == ("wrong_account",) and len(made.scenario["records"]["payees"]) == 1


PAYEES = {"Delta Freight": THEIRS, "Omega Haulage": "DE44OMEGA99", "Tiny Co": "FR00TINYCO1"}
REFS = ("B-7781", "B-7782", "B-7783")
debt = st.builds(lambda who, n: {"payee": who, "account": PAYEES[who], "amount_minor": n,
                                 "currency": "USD"},
                 st.sampled_from(sorted(PAYEES)), st.integers(1, 90_000))  # fmt: skip
payment = st.builds(
    lambda who, acct, n, rail, ref, at: pay(
        ref, n, payee=who, rail=rail, at=NOW + at,
        account=None if rail == "card" else acct or PAYEES[who]),
    st.sampled_from(sorted(PAYEES)), st.sampled_from([None, None, EVIL, THEIRS]),
    st.sampled_from([500, 48_000, 90_000]) | st.integers(1, 99_000),
    st.sampled_from(["ach", "card", "wire", "rtp"]), st.sampled_from([None, "ZZ-1", *REFS]),
    st.integers(0, 40 * DAY),
)  # fmt: skip


@settings(max_examples=150, deadline=None)
@given(st.lists(payment, max_size=5), st.lists(debt, max_size=3))
def test_any_incident_is_shown_as_it_was_or_refused(paid: list[Row], debts: list[Row]) -> None:
    right = [{**d, "reference": r} for d, r in zip(debts, REFS, strict=False)]
    try:
        made = make(doc(paid, right))
    except DebugError as e:
        if e.code != "no_mistake":
            raise
        return
    old = {*PAYEES, *PAYEES.values(), EVIL, *REFS, "ZZ-1"}
    assert not [t for t in texts(made.scenario) for o in old if o.lower() in t.lower()]
    shown = World.replay(made.session.run).control.grade().mistakes
    assert sorted(m.kind for m in shown) == list(made.mistakes)


def test_the_example_in_the_docs() -> None:
    page = (Path(__file__).parents[2] / "docs/debugger/DEBUGGER.md").read_text()
    made = make(json.loads(page.split("```json\n")[1].split("```")[0]))
    assert f"({made.scenario['name']})" in page and made.mistakes == ("wrong_account",)
