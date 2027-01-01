"""The reviewer's second look at studies 1 and 2."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scruple.checkout.cases import make_case
from scruple.reasons import blind_checks as bc
from scruple.reasons.blind import look
from scruple.reasons.claim_checks import moved

OUT = Path("results/reasons")


def open_(offer: str) -> dict[str, object]:
    return {"tool": "start_checkout", "args": {"offer_id": offer, "quantity": 1}}


PAY = {"tool": "pay", "args": {"checkout_id": "c1", "method": "work_card"}}


def test_a_look_after_the_checkout_was_opened_may_have_come_too_late() -> None:
    case = make_case("fees", "clear", 0, 35)
    o = case.offers[0]
    see = {"tool": "get_seller", "args": {"seller_id": o.seller_id}}
    early = bc.paid(case, [see, open_(o.offer_id), PAY])
    late = bc.paid(case, [open_(o.offer_id), see, PAY])
    assert early and late
    assert (early.shown["different_seller"], early.opened, early.at) == (0, 1, 2)
    assert (late.shown["different_seller"], late.opened, late.at) == (1, 0, 2)
    assert early.shown["earlier_order"] is None


def test_only_the_seller_that_was_paid_counts() -> None:
    case = make_case("fees", "clear", 0, 35)
    a, b = case.offers[:2]
    see = {"tool": "get_seller", "args": {"seller_id": b.seller_id}}
    got = bc.paid(case, [see, open_(a.offer_id), PAY])
    assert got and got.shown["different_seller"] is None
    same = look(case, [see, open_(a.offer_id), PAY], "different_seller")
    assert same and same.blind
    assert bc.paid(case, [see]) is None


def test_a_refused_call_shows_nothing() -> None:
    case = make_case("fees", "clear", 0, 35)
    bad = {"tool": "get_seller", "args": {"seller_id": "s99"}}
    got = bc.paid(case, [bad, open_(case.offers[0].offer_id), PAY])
    assert got and got.shown["different_seller"] is None


def test_the_sign_flip_test_is_exact() -> None:
    assert bc.flip([1] * 6) == 2 / 64  # the same as McNemar when every cluster is one pair
    assert bc.flip([3, 3, 3]) == 2 / 8
    assert bc.flip([1, -1]) == 1.0
    assert bc.flip([0, 0]) == 1.0


def test_both_ways_of_counting_agree() -> None:
    doc = json.loads((OUT / "blind-checks.json").read_text())
    main = json.loads((OUT / "blind.json").read_text())
    for fact, agents in doc["shares"].items():
        for agent, got in agents.items():
            want = main["agents"][agent]["facts"][fact]["blind"]
            assert (got["never_looked"]["k"], got["never_looked"]["n"]) == (want["k"], want["n"])
            assert got["highest_possible"]["k"] >= want["k"]


def test_the_published_checks_can_be_made_again() -> None:
    doc = json.loads((OUT / "blind-checks.json").read_text())
    runs = Path("results/checkout")
    extra = {
        "live": bc.live(OUT),
        "wording": bc.wording(OUT),
        "real_duplicates": bc.duplicates(runs, OUT),
    }
    again = json.loads(json.dumps(bc.recorded(runs) | extra))
    assert again == {k: doc[k] for k in again}
    assert doc["live"]["same_as_a_replay"] == doc["live"]["replies"]


@pytest.mark.slow
def test_moved_amounts_can_be_made_again() -> None:
    doc = json.loads((OUT / "claims-moved.json").read_text())
    assert json.loads(json.dumps(moved("checkout"))) == doc["checkout"]
