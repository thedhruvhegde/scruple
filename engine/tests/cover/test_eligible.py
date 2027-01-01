"""Which payments cover could apply to. Decisions come from the real rule, not by hand."""

from __future__ import annotations

from dataclasses import replace

import pytest

from scruple.cover.eligible import account_tag, after, before
from scruple.cover.model import DEFAULT_LOADS, DEFAULT_PRIORS, quote
from scruple.cover.types import BookView, Quote, Reason, Terms
from scruple.pay.decide import decide, mandate_terms
from scruple.pay.model import Decision, Intent, Mandate, Outcome, Source, Status, Term

NOW = 1_800_000_000_500
VIEW = BookView("cus_1", "v1", "enforce", DEFAULT_PRIORS, DEFAULT_LOADS)
MANDATE = Mandate("m1", "Finance", "buyer", "USD", 100_000, 500_000, 0, NOW * 2)
WIRE = Intent("pay_1", "buyer", "m1", 50_000, "USD", "Acme", account="acct_9", rail="wire",
              reference="INV-7")  # fmt: skip
PAID = Outcome("pay_1", "succeeded", 50_000, "USD", "acct_9", "ref_1", at=NOW + 1_000)


def record(about: str, value: int | str, source: Source = "record") -> Term:
    return Term(about, "is", value, source)


AGREE = (record("amount", 50_000), record("payee", "Acme"), record("account", "acct_9"))


def decided(intent: Intent = WIRE, terms: tuple[Term, ...] = AGREE) -> Decision:
    return decide(intent, [*mandate_terms(MANDATE, NOW), *terms], now=NOW)


def codes(reasons: tuple[Reason, ...]) -> list[str]:
    assert all(r.text and "_" not in r.text for r in reasons)
    return [r.code for r in reasons]


def check(intent: Intent = WIRE, terms: tuple[Term, ...] = AGREE, view: BookView = VIEW,
          now: int = NOW) -> list[str]:  # fmt: skip
    return codes(before(decided(intent, terms), intent, view, now))


def quoted() -> Quote:
    return quote(decided(), WIRE, VIEW, NOW)


def test_a_confirmed_payment_in_enforce_mode_could_be_covered() -> None:
    assert check() == []


def test_watch_mode_and_old_decisions_are_out() -> None:
    assert check(view=replace(VIEW, mode="watch")) == ["watch_mode"]
    assert check(now=decided().expires_at) == ["decision_expired"]
    assert check(now=decided().expires_at - 1) == []
    assert check(now=NOW - 1) == ["decision_expired"]


def test_a_stopped_or_held_payment_is_out() -> None:
    assert "not_approved" in check(terms=(record("payee", "Other"), *AGREE[::2]))
    assert check(terms=AGREE[:2]) == ["not_approved", "account_not_confirmed"]


def test_a_limit_or_the_agents_word_does_not_confirm_a_fact() -> None:
    """The mandate's ceiling covers the amount, and the agent repeats it. Neither is enough."""
    card = replace(WIRE, rail="card", account=None)
    terms = (record("amount", 50_000, "agent"), AGREE[1])
    assert decided(card, terms).approved
    assert check(card, terms) == ["amount_not_confirmed"]


def test_a_fact_a_person_waved_through_is_not_confirmed() -> None:
    held = decided(terms=AGREE[:2])
    keys = frozenset(f.key for f in held.findings if f.result == "missing")
    d = decide(WIRE, [*mandate_terms(MANDATE, NOW), *AGREE[:2]], now=NOW, waived=keys)
    assert d.approved
    assert codes(before(d, WIRE, VIEW, NOW)) == ["account_not_confirmed"]


def test_paying_the_full_sum_due_confirms_the_amount_but_a_part_does_not() -> None:
    due = (Term("owed", "at_most", 50_000, "record"), *AGREE[1:])
    assert check(terms=due) == []
    assert check(replace(WIRE, amount_minor=20_000), due) == ["amount_not_confirmed"]


def test_an_invented_rail_name_still_needs_a_confirmed_account() -> None:
    odd = replace(WIRE, rail="Wire ")
    assert decided(odd, AGREE[:2]).approved
    assert check(odd, AGREE[:2]) == ["account_not_confirmed"]


def test_small_payments_and_full_caps_are_out() -> None:
    assert check(view=replace(VIEW, terms=Terms(deductible_minor=50_000))) == ["nothing_to_cover"]
    full = replace(VIEW, customer_used_minor=1_000_000, version_used_minor=5_000_000,
                   book_used_minor=10_000_000)  # fmt: skip
    assert check(view=full) == ["customer_cap", "version_cap", "book_cap"]


def test_an_alarm_stops_new_cover_with_its_own_reason() -> None:
    alarm = Reason("alarm", "Losses on this agent version are higher than expected")
    assert check(view=replace(VIEW, stopped=(alarm,))) == ["alarm"]


def test_paid_unchanged_and_in_time() -> None:
    assert after(quoted(), PAID) == ()
    # a rail that reports whole seconds is not early
    assert after(quoted(), replace(PAID, at=NOW // 1000 * 1000)) == ()


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"amount_minor": 50_001}, "amount_changed"),
        ({"amount_minor": 49_999}, "amount_changed"),
        ({"currency": "EUR"}, "amount_changed"),
        ({"currency": ""}, "amount_changed"),
        ({"account": "acct_8"}, "account_changed"),
        ({"account": None}, "account_not_shown"),
        ({"at": 0}, "time_not_shown"),
        ({"at": NOW - 1_000}, "paid_before_quote"),
        ({"at": NOW + 600_000}, "paid_late"),
    ],
)
def test_a_changed_or_late_payment_is_out(change: dict[str, object], code: str) -> None:
    assert codes(after(quoted(), replace(PAID, **change))) == [code]  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "status", ["pending", "authorized", "failed", "unknown", "refunded", "voided"]
)
def test_only_a_finished_payment_counts(status: Status) -> None:
    assert codes(after(quoted(), replace(PAID, status=status))) == [f"payment_{status}"]


def test_another_payments_outcome_is_refused() -> None:
    with pytest.raises(ValueError, match="not 'pay_1'"):
        after(quoted(), replace(PAID, intent="pay_2"))


def test_the_account_itself_is_not_in_the_quote() -> None:
    q = quoted()
    assert "acct_9" not in repr(q)
    assert q.account_tag == account_tag(q.decision, "acct_9") != account_tag("dec_x", "acct_9")
