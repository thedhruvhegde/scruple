"""One passing and one failing scenario for every clause of every pack."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from scruple.connect.packs import Clause, Pack, PackFacts
from scruple.connect.packs.nacha_entry import PACK as NACHA
from scruple.connect.packs.visa_agentic import CONSENTS, OFFERS
from scruple.connect.packs.visa_agentic import PACK as VISA
from scruple.pay import AUTHORITY, Facts, Intent, Line, Mandate, Scrumple, Term

CARD = Intent("pay_1", "buyer", "office", 4200, "USD", "shop.example",
              lines=(Line("chair-oak", 2, 2100),))  # fmt: skip
MONTHLY = replace(CARD, plan="monthly")
ACH = replace(CARD, rail="ach", account="ba_x")
GOOD: dict[str, Any] = {
    "consents": ("token", "instruction", "responsibility"), "offers": (),
    "instruction_expires_at": 1_800_000_000_000, "identity_verified": True,
    "card_present": False, "transactions": 1, "items": ("chair-oak",), "goods_shipped": True,
    "details_sent": ("name", "email", "billing_address", "shipping_address"),
    "credential": "token", "confirmation_days": 120,
    "confirmation_has": ("description", "merchant_contact", "total", "currency", "refund_policy"),
}  # fmt: skip
REPEAT = {**GOOD, "consents": (*GOOD["consents"], "repeat", "repeat_until_cancelled")}
WAGES = {"entry_class": "PPD", "direction": "credit", "wages": True,
         "entry_description": "PAYROLL"}  # fmt: skip
SHOP = {"entry_class": "WEB", "direction": "debit", "online_purchase": True,
        "entry_description": "PURCHASE"}  # fmt: skip

Case = tuple[Intent, dict[str, Any]]
# clause -> (passes, then each failure with the verdict it must lead to)
SCENARIOS: dict[str, tuple[Case, list[tuple[Case, str]]]] = {
    "remote": ((CARD, GOOD), [((CARD, {**GOOD, "card_present": True}), "stop"),
                              ((CARD, {**GOOD, "card_present": "no"}), "hold")]),
    "one_sale": ((CARD, GOOD), [((CARD, {**GOOD, "transactions": 3}), "stop"),
                                ((CARD, {**GOOD, "transactions": True}), "hold")]),
    **{f"consent_{n}": ((CARD, GOOD), [
        ((CARD, {**GOOD, "consents": tuple(c for c in GOOD["consents"] if c != n)}), "hold")])
       for n in CONSENTS if not n.startswith("repeat")},
    "expiry": ((CARD, GOOD), [((CARD, {**GOOD, "instruction_expires_at": 0}), "hold")]),
    "identity": ((CARD, GOOD), [((CARD, {**GOOD, "identity_verified": "yes"}), "hold")]),
    "criteria": ((CARD, GOOD), [
        ((replace(CARD, lines=(*CARD.lines, Line("gift-card"))), GOOD), "stop"),
        ((replace(CARD, lines=()), GOOD), "hold")]),
    "details": ((CARD, GOOD), [
        ((CARD, {**GOOD, "details_sent": ("name", "email", "billing_address")}), "hold")]),
    "credential": ((CARD, GOOD), [((CARD, {**GOOD, "credential": "stored_number"}), "stop"),
                                  ((CARD, {**GOOD, "credential": "?"}), "hold")]),
    "offers_known": ((CARD, GOOD), [((CARD, {**GOOD, "offers": ("installments",)}), "hold")]),
    **{f"offer_{n}": ((CARD, {**GOOD, "offers": (n,), "consents": (*GOOD["consents"], n)}),
                      [((CARD, {**GOOD, "offers": (n,)}), "hold")]) for n in OFFERS},
    "confirmation_days": ((CARD, GOOD), [((CARD, {**GOOD, "confirmation_days": 119}), "hold")]),
    "confirmation": ((CARD, GOOD), [((CARD, {**GOOD, "confirmation_has": ("total",)}), "hold")]),
    "consent_repeat": ((MONTHLY, REPEAT), [
        ((MONTHLY, {**REPEAT, "consents": (*GOOD["consents"], "repeat_until_cancelled")}),
         "hold")]),
    "consent_repeat_until_cancelled": ((MONTHLY, REPEAT), [
        ((MONTHLY, {**REPEAT, "consents": (*GOOD["consents"], "repeat")}), "hold")]),
    "entry_known": ((ACH, {"entry_class": "CCD", "direction": "credit"}), [
        ((ACH, {"entry_class": "CCD"}), "hold"), ((ACH, {"direction": "credit"}), "hold")]),
    "payroll": ((ACH, WAGES), [((ACH, {**WAGES, "entry_description": "SALARY"}), "stop"),
                               ((ACH, {**WAGES, "wages": None}), "hold")]),
    "purchase": ((ACH, SHOP), [((ACH, {**SHOP, "entry_description": "SHOP"}), "stop"),
                               ((ACH, {**SHOP, "online_purchase": None}), "hold")]),
}  # fmt: skip
CLAUSES = [(p, c) for p in (VISA, NACHA) for c in p.clauses]


class Records:
    def terms(self, intent: Intent) -> tuple[Term, ...]:
        return (Term("payee", "is", "shop.example", "record"),
                Term("account", "is", "ba_x", "record"),
                Term("amount", "is", 4200, "record"))[:: 1 if intent.account else 2]  # fmt: skip


def verdict(pack: Pack, case: Case) -> tuple[str, tuple[str, ...]]:
    intent, given = case
    m = Mandate("office", "acme", "buyer", "USD", 5000, 10_000, 0, 10, plans=("once", "monthly"))
    facts: list[Facts] = [
        Records(),
        PackFacts(pack, lambda _: {k: v for k, v in given.items() if v is not None}),
    ]
    d = Scrumple(m, facts=facts, now=lambda: 1).authorize(intent).decision
    return d.verdict, d.reasons


def test_no_clause_is_without_a_scenario() -> None:
    assert sorted(SCENARIOS) == sorted(c.id for _, c in CLAUSES)


@pytest.mark.parametrize(("pack", "clause"), CLAUSES, ids=[c.id for _, c in CLAUSES])
def test_clause(pack: Pack, clause: Clause) -> None:
    good, bad = SCENARIOS[clause.id]
    assert verdict(pack, good) == ("approve", ())
    for case, want in bad:
        (term,) = clause.check(*case)  # this clause objects, once
        assert term.source in AUTHORITY.get(term.about, {"policy"})
        got, reasons = verdict(pack, case)
        assert (got, reasons) == (want, (term.text,))  # and no other clause does


@pytest.mark.parametrize("pack", [VISA, NACHA], ids=lambda p: p.id)
def test_a_pack_claims_only_to_be_checks(pack: Pack) -> None:
    assert pack.title.startswith("Checks based on")
    assert pack.url.startswith("https://")
    assert pack.not_covered
    words = " ".join([pack.title, *pack.not_covered, *(c.says for c in pack.clauses)]).lower()
    assert not any(w in words for w in ("compliant", "compliance", "certified", "approved by"))


def test_nothing_known_is_never_a_pass() -> None:
    assert verdict(VISA, (CARD, {}))[0] == "hold"
    assert verdict(NACHA, (ACH, {}))[0] == "hold"


def test_packs_keep_to_their_own_rails() -> None:
    assert verdict(NACHA, (CARD, {}))[0] == "approve"
    assert PackFacts(VISA, lambda _: {}).terms(ACH) == ()


def test_extras_on_the_payment_count_as_offered() -> None:
    got, reasons = verdict(VISA, (replace(CARD, extras=("insurance",)), GOOD))
    assert got == "hold"
    assert "extras that the buyer must decline" in reasons[0]


def test_digital_goods_need_no_shipping_address() -> None:
    given = {**GOOD, "goods_shipped": False, "details_sent": ("name", "email", "billing_address")}
    assert verdict(VISA, (CARD, given))[0] == "approve"


def test_text_that_contains_a_consent_is_not_a_list_of_consents() -> None:
    given = {**GOOD, "consents": "token instruction responsibility"}
    assert len(verdict(VISA, (CARD, given))[1]) == 3


def test_a_yes_to_one_gap_is_not_a_yes_to_the_next() -> None:
    given = {**GOOD, "identity_verified": False}
    m = Mandate("office", "acme", "buyer", "USD", 5000, 10_000, 0, 10)
    pay = Scrumple(m, facts=[Records(), PackFacts(VISA, lambda _: given)], now=lambda: 1)
    pay.approve(pay.authorize(CARD), by="dana")
    given["consents"] = ("token", "instruction")
    later = pay.authorize(CARD).decision
    assert later.verdict == "hold"
    assert len(later.reasons) == 1
