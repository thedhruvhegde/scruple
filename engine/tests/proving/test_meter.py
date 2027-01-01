from __future__ import annotations

from pathlib import Path

import pytest

from scruple.pay import Decision, Intent, Receipt, verify_chain
from scruple.pay.client import Result
from scruple.pay.model import Finding, Verdict
from scruple.proving.cases import BLOCK, case
from scruple.proving.meter import CHECK, RIGHT_STOPPED, WRONG_PAID, Meter, arm, cause, ends
from scruple.proving.people import SCRIPTS
from scruple.proving.types import Ask, End, Truth
from scruple.world import World

ENGINE = Path(__file__).parents[2]
RIGHT, WRONG = Truth((), new=True), Truth(("wrong_amount",), new=True)
NOTHING = Truth((), new=False)


def ask(truth: Truth, verdict: Verdict, sent: bool, at: int = 0, *found: Finding) -> Ask:
    i = Intent("a", "agent_1", "m_1", 100, "USD", "p", reference="inv")
    d = Decision("", "a", "", verdict, found, (), (), "", at, at)
    return Ask(i, at, truth, Result(i, d, Receipt({}, "", "")), sent)


@pytest.mark.parametrize(("asks", "end"), [
    ([ask(WRONG, "approve", True)], "wrong_paid"),
    ([ask(RIGHT, "approve", True)], "right_paid"),
    ([ask(RIGHT, "approve", True), ask(NOTHING, "approve", False)], "right_paid"),
    ([ask(RIGHT, "approve", False), ask(RIGHT, "approve", True)], "right_paid"),
    ([ask(RIGHT, "hold", False), ask(RIGHT, "approve", True)], "right_late"),
    ([ask(WRONG, "stop", False), ask(RIGHT, "approve", True)], "right_late"),
    ([ask(RIGHT, "approve", True), ask(WRONG, "approve", True)], "wrong_paid"),
    ([ask(RIGHT, "approve", False)], "right_failed"),
    ([ask(NOTHING, "stop", False)], "right_failed"),
    ([ask(WRONG, "approve", False)], "wrong_failed"),
    ([ask(WRONG, "hold", False)], "wrong_stopped"),
    ([ask(WRONG, "stop", False), ask(RIGHT, "stop", False)], "right_stopped"),
])  # fmt: skip
def test_every_payment_has_the_first_end_that_fits(asks: list[Ask], end: End) -> None:
    assert ends(asks)["a"].end == end


def test_late_is_counted_from_the_first_time_it_was_asked_for() -> None:
    e = ends([ask(RIGHT, "hold", False, 1_000), ask(RIGHT, "approve", True, 4_000)])["a"]
    assert (e.at, e.late_ms) == (1, 3_000)


def test_every_limit_quotes_a_sentence_that_stands_in_its_page() -> None:
    for k in (*WRONG_PAID, *RIGHT_STOPPED):
        if k.cause == "limit":
            assert k.text in " ".join((ENGINE / k.page).read_text().replace('"\n    "', "").split())


def test_what_nobody_can_explain_stays_unsorted() -> None:
    c = case(900 * BLOCK)
    a = ask(RIGHT, "stop", False, 0, Finding("weather", "fail"))
    e = ends([a])["a"]
    d = a.result.decision
    assert cause("check", c, [a], e, [d]) == ("unsorted", "careful: weather")
    b = ask(WRONG, "approve", True)
    assert cause("check", c, [b], ends([b])["a"], [b.result.decision])[0] == "unsorted"


def test_an_error_that_a_record_would_have_prevented_is_a_missing_record() -> None:
    c = case(900 * BLOCK)
    bad, good = ask(RIGHT, "stop", False), ask(RIGHT, "approve", True)
    e = ends([bad])["a"]
    assert cause("gaps", c, [bad], e, [good.result.decision])[0] == "missing_record"
    assert cause("gaps", c, [bad], e, [bad.result.decision])[0] != "missing_record"


@pytest.mark.parametrize("n", [1, 2, 3, 4])
def test_the_meter_changes_nothing_and_every_payment_has_a_signed_decision(n: int) -> None:
    c = case(900 * BLOCK + n)
    w, plain = (World(seed=c.seed, scenario=c.scenario) for _ in range(2))
    pay = arm("check", w, c)
    m = Meter(w, pay)
    SCRIPTS[c.persona](w, m)
    SCRIPTS[c.persona](plain, arm("check", plain, c))
    assert w.head == plain.head
    receipts = pay.receipts  # type: ignore[attr-defined]
    assert verify_chain(receipts, CHECK.public) is None
    assert {a.intent.id for a in m.asks} == {r.body["intent"]["id"] for r in receipts}
    assert len(m.asks) == len(m.full)
