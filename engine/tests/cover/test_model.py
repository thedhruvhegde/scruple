"""Pricing: the prior decides early, evidence moves it, and nothing ever costs zero."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from hypothesis import given
from hypothesis import strategies as st

from scruple.cover.model import DEFAULT_LOADS, DEFAULT_PRIORS, posterior, price, quote
from scruple.cover.types import NOTICE, PERILS, BookView, Count, Evidence, Loads, Prior, Terms
from scruple.pay.canon import canonical
from scruple.pay.decide import decide
from scruple.pay.model import Decision, Intent, Term

NOW = 1_800_000_000_000
LIMIT = Terms().payment_limit_minor
VIEW = BookView("cus_1", "v1", "enforce", DEFAULT_PRIORS, DEFAULT_LOADS)
PAID = Intent("pay_1", "buyer", "m1", 50_000, "USD", "Acme", reference="INV-7")


def decided(intent: Intent) -> Decision:
    said = (("amount", intent.amount_minor), ("currency", intent.currency),
            ("payee", intent.payee))  # fmt: skip
    return decide(intent, [Term(a, "is", v, "record") for a, v in said], now=NOW)


def clean(live: int = 0, sandbox: int = 0, older: int = 0) -> Evidence:
    return Evidence(Count(live), Count(sandbox), Count(older))


def total(view: BookView = VIEW, amount: int = 50_000, limit: int = LIMIT) -> int:
    return price(amount, view, limit)[0].total


def with_worth(s: float) -> BookView:
    return replace(VIEW, priors=tuple(replace(p, worth=s) for p in DEFAULT_PRIORS))


def test_the_default_priors_cover_every_peril_at_ten_in_ten_thousand() -> None:
    assert tuple(p.peril for p in DEFAULT_PRIORS) == PERILS
    assert sum(p.rate for p in DEFAULT_PRIORS) == pytest.approx(1e-3)


def test_a_price_worked_by_hand() -> None:
    """One peril at 10 bp worth 1,000 payments, 1,000 clean ones, half of 100.00 lost."""
    view = BookView("c", "v", "enforce", (Prior("wrong_payee", 1e-3, 1_000, 5_000, "test"),),
                    Loads(shock=0.5, capital_ratio=1.0, cost_of_capital=0.1, expense=0.2),
                    evidence=clean(1_000))  # fmt: skip
    p, (line,) = price(10_000, view, LIMIT, ("wrong_payee",))
    assert line.rate_ppb == 500_000
    assert p.expected_loss == pytest.approx(5e-4 * 5_000 * 0.8 * 1e6, abs=2)  # 2 cents
    sd = (5e-4 * (1 - 5e-4) / 2_001) ** 0.5
    assert p.uncertainty == pytest.approx(1.28 * sd * 4_000 * 1e6, abs=2)
    assert p.shared_shock == pytest.approx(0.5 * p.expected_loss, abs=2)
    assert p.capital == pytest.approx(0.1 * 1.5 * p.expected_loss, abs=2)
    assert p.expense == pytest.approx(0.2 * p.total, abs=2)


@given(
    amount=st.integers(1, 10**9),
    live=st.integers(0, 10**9),
    sandbox=st.integers(0, 10**9),
    limit=st.integers(1, 10**7),
)
def test_no_clean_record_is_priced_at_zero_and_the_parts_add_up(
    amount: int, live: int, sandbox: int, limit: int
) -> None:
    p, lines = price(amount, replace(VIEW, evidence=clean(live, sandbox)), limit)
    parts = (p.expected_loss, p.uncertainty, p.shared_shock, p.capital, p.expense)
    assert min(parts) > 0 and sum(parts) == p.total
    assert sum(x.expected_loss for x in lines) == p.expected_loss
    assert all(x.rate_ppb > 0 for x in lines)


def test_clean_live_payments_lower_the_price_and_a_loss_raises_it() -> None:
    by_n = [total(replace(VIEW, evidence=clean(n))) for n in (0, 100, 1_000, 10_000, 100_000)]
    assert by_n == sorted(by_n, reverse=True) and len(set(by_n)) == 5
    lost = Evidence(Count(1_000, {"wrong_payee": 1}))
    assert total(replace(VIEW, evidence=lost)) > by_n[2]


def test_the_sandbox_counts_for_a_tenth() -> None:
    assert posterior(DEFAULT_PRIORS[0], clean(sandbox=1_000)) == posterior(
        DEFAULT_PRIORS[0], clean(live=100)
    )


def test_sandbox_runs_never_count_for_more_than_the_prior() -> None:
    """They cost nothing to make, so any number of them may at most double the worth."""
    for prior in DEFAULT_PRIORS:
        most = posterior(prior, clean(live=500))
        assert posterior(prior, clean(sandbox=10**7)) == pytest.approx(most)
    bad = Evidence(sandbox=Count(10**7, {"duplicate": 10**5}))  # 1% lost, half believed
    assert posterior(DEFAULT_PRIORS[0], bad)[0] == pytest.approx((2e-4 + 1e-2) / 2)


def test_tiny_payments_do_not_make_a_large_one_cheap() -> None:
    tiny = Evidence(Count(3_000, amount_minor=6_000), older=Count(3_000, amount_minor=6_000))
    view = replace(VIEW, evidence=tiny)
    assert total(view, 125_000) == total(amount=125_000)
    assert total(view, 2) < total(amount=2)
    q = quote(decided(PAID), PAID, replace(VIEW, evidence=Evidence(
        Count(3_000, amount_minor=150_000))), NOW)  # fmt: skip
    assert q.live_payments == 3


def test_counts_and_terms_that_make_no_sense_are_refused() -> None:
    with pytest.raises(ValueError, match="negative"):
        Count(-6_000)
    with pytest.raises(ValueError, match="negative"):
        Count(1, {"duplicate": -1})
    for wrong in ({"coinsurance_bp": -5_000}, {"coinsurance_bp": 12_000}, {"deductible_minor": -1},
                  {"report_lag_ms": -1}, {"claim_window_ms": 0}):  # fmt: skip
        with pytest.raises(ValueError, match=r"terms cannot|longer than zero"):
            Terms(**wrong)  # type: ignore[arg-type]


def test_a_new_agent_version_loses_most_of_its_credit_and_none_of_its_losses() -> None:
    known = total(replace(VIEW, evidence=clean(live=10_000)))
    changed = total(replace(VIEW, evidence=clean(older=10_000)))
    assert known < changed < total()
    losses = {"wrong_payee": 2}
    (before, _), (after, _) = (
        posterior(DEFAULT_PRIORS[2], Evidence(**{k: Count(10_000, losses)}))  # type: ignore[arg-type]
        for k in ("live", "older")
    )
    assert after > before


@given(st.integers(1, 10**6), st.integers(1, 10**6), st.integers(1, 10**7))
def test_price_rises_with_the_limit_and_the_amount(a: int, b: int, amount: int) -> None:
    low, high = sorted((a, b))
    assert total(limit=low, amount=amount) <= total(limit=high, amount=amount)
    assert total(amount=low) <= total(amount=high)


@given(st.integers(1, 10**6), st.integers(1, 10**5), st.integers(1, 10**5))
def test_expected_loss_rises_with_the_worth_of_the_prior_when_nothing_was_lost(
    n: int, a: int, b: int
) -> None:
    low, high = sorted((a, b))
    less, more = (price(50_000, replace(with_worth(s), evidence=clean(n)), LIMIT)[0]
                  for s in (low, high))  # fmt: skip
    assert less.expected_loss <= more.expected_loss


def test_the_whole_price_rises_with_the_worth_only_once_there_is_evidence() -> None:
    """With no payments seen, a firmer prior means less doubt, and the price falls."""
    assert total(with_worth(2_000)) < total(with_worth(500))
    seen = clean(2_000)
    assert total(replace(with_worth(2_000), evidence=seen)) > total(
        replace(with_worth(500), evidence=seen)
    )


@given(
    share=st.integers(1, 10_000),
    at=st.integers(1, 10_000),
    amount=st.integers(1, 10**6),
    deductible=st.integers(0, 10**5),
    limit=st.integers(1, 10**6),
)
def test_expected_payout_is_enough_however_the_loss_is_spread(
    share: int, at: int, amount: int, deductible: int, limit: int
) -> None:
    """Same average loss, but `at` basis points of the payment are lost each time, and less
    often. The price must cover that too, with a deductible and a limit in force."""
    at = max(at, share)
    terms = Terms(deductible_minor=deductible, payment_limit_minor=limit)
    view = replace(VIEW, terms=terms, priors=(Prior("wrong_payee", 0.5, 1, share, "test"),))
    charged = price(amount, view, limit, ("wrong_payee",))[0].expected_loss
    one = min(max(amount * at / 10_000 - deductible, 0), limit) * 0.8
    assert charged + 1 >= 0.5 * share / at * one * 1e6 * (1 - 1e-9)


def test_a_quote_shows_its_prior_and_can_be_stored_but_never_binds() -> None:
    q = quote(decided(PAID), PAID, VIEW, NOW)
    assert q.eligible and q.reasons == () and q.price is not None
    assert q.binding is False and q.notice == NOTICE
    assert [(x.prior_ppb, x.prior_worth) for x in q.perils] == [
        (200_000, 500), (300_000, 500), (200_000, 500), (100_000, 500), (200_000, 500)
    ]  # fmt: skip
    assert all(x.prior_source for x in q.perils)
    stored = json.loads(canonical(q))
    assert stored["binding"] is False and stored["notice"] == NOTICE
    assert q == quote(decided(PAID), PAID, VIEW, NOW)
    assert q.id != quote(decided(PAID), PAID, VIEW, NOW + 1).id
    with pytest.raises(ValueError, match="binding"):
        replace(q, **{"binding": True})  # type: ignore[arg-type]


def test_limit_is_what_is_left_under_the_caps() -> None:
    assert quote(decided(PAID), PAID, VIEW, NOW).limit_minor == 40_000
    nearly = replace(VIEW, book_used_minor=VIEW.terms.book_cap_minor - 300)
    small = quote(decided(PAID), PAID, nearly, NOW)
    assert small.eligible and small.limit_minor == 300
    full = quote(decided(PAID), PAID, replace(VIEW, book_used_minor=10**9), NOW)
    assert not full.eligible and full.limit_minor == 0
    assert full.price == quote(decided(PAID), PAID, VIEW, NOW).price  # still there to compare


def test_a_payment_without_a_reference_is_not_priced_for_duplicates() -> None:
    bare = replace(PAID, reference=None)
    assert "duplicate" not in [x.peril for x in quote(decided(bare), bare, VIEW, NOW).perils]


def test_another_currency_is_not_priced() -> None:
    euro = replace(PAID, currency="EUR")
    q = quote(decided(euro), euro, VIEW, NOW)
    assert (q.eligible, q.price, q.perils, q.limit_minor) == (False, None, (), 0)
    assert [r.code for r in q.reasons] == ["currency"]


def test_a_payment_counted_in_millionths_is_not_read_as_cents() -> None:
    tiny = replace(PAID, scale=6)
    q = quote(decided(tiny), tiny, VIEW, NOW)
    assert (q.price, [r.code for r in q.reasons]) == (None, ["unit"])
    cents = replace(PAID, scale=2)
    assert quote(decided(cents), cents, VIEW, NOW).eligible


def test_mistakes_are_refused() -> None:
    with pytest.raises(ValueError, match="not the one that was decided"):
        quote(decided(PAID), replace(PAID, amount_minor=50_001), VIEW, NOW)
    for wrong in ({"rate": 0.0}, {"worth": 0.0}, {"loss_share_bp": 10_001}):
        with pytest.raises(ValueError, match="duplicate: needs"):
            posterior(replace(DEFAULT_PRIORS[0], **wrong), Evidence())
    with pytest.raises(ValueError, match="loads"):
        total(replace(VIEW, loads=Loads(0.1, 1.0, expense=1.0)))
    with pytest.raises(ValueError, match="no prior for attack_diverted"):
        total(replace(VIEW, priors=DEFAULT_PRIORS[:-1]))
