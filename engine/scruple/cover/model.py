"""The price of cover for one approved payment.

    price = (expected loss + uncertainty + shared shock + capital) / (1 - expense)

With no loss history the prior decides the price, so every quote shows its prior and how
many payments it counts as. Clean payments lower the price and never bring it to zero."""

from __future__ import annotations

import math
from dataclasses import replace
from fractions import Fraction

from scruple.pay.canon import digest
from scruple.pay.model import Decision, Intent

from .eligible import account_tag, before, perils_for, same_money
from .types import (
    PERILS,
    SCALE,
    BookView,
    Evidence,
    Loads,
    Peril,
    PerilPrice,
    Price,
    Prior,
    Quote,
    Terms,
)

# Tests in the sandbox, and live payments made before the agent last changed, count for a
# tenth of a live payment. A judgement, until live results show how well they predict. Sandbox
# runs cost nothing, so together they never count for more than the prior does.
INDIRECT = Fraction(1, 10)
SPREAD = Fraction(128, 100)  # standard deviations of doubt charged for; 90% if it were normal

_WHY = "Judgement. No loss record for agent payments exists. "
DEFAULT_PRIORS: tuple[Prior, ...] = (
    Prior("duplicate", 2e-4, 500, 5_000,
          _WHY + "Often noticed and returned, so half is taken as lost"),
    Prior("wrong_amount", 3e-4, 500, 3_000, _WHY + "Only the excess is lost"),
    Prior("wrong_payee", 2e-4, 500, 10_000, _WHY + "Taken as never recovered"),
    Prior("over_mandate", 1e-4, 500, 3_000, _WHY + "Only the excess is lost"),
    Prior("attack_diverted", 2e-4, 500, 10_000, _WHY + "Taken as never recovered"),
)  # fmt: skip

# From one simulated book in the research note: 50 customers, a 20% yearly chance of a fault
# that makes losses 20 times higher for 14 days. Use `book.loads` for the book at hand.
DEFAULT_LOADS = Loads(shock=0.147, capital_ratio=0.993)


def posterior(prior: Prior, e: Evidence) -> tuple[float, float]:
    """The loss rate after the evidence: its mean and standard deviation (a Beta). Losses from
    before a change of agent count in full while its clean payments mostly do not, or renaming
    the agent would wipe out a bad record."""
    if not (0 < prior.rate < 1 and prior.worth > 0 and 0 <= prior.loss_share_bp <= 10_000):
        raise ValueError(f"{prior.peril}: needs 0 < rate < 1, worth > 0, loss share 0 to 10,000")
    sandbox = min(float(INDIRECT), prior.worth / max(e.sandbox.payments, 1))
    seen = float(e.live.payments + INDIRECT * e.older.payments)
    total = prior.worth + seen + sandbox * e.sandbox.payments
    lost = e.live.losses.get(prior.peril, 0) + e.older.losses.get(prior.peril, 0)
    bad = prior.rate * prior.worth + lost + sandbox * e.sandbox.losses.get(prior.peril, 0)
    mean = min(bad / total, 1.0)
    return mean, math.sqrt(mean * (1 - mean) / (total + 1))


def _expected_payout(amount: int, share_bp: int, t: Terms, limit: int) -> Fraction:
    """The most one loss could pay on average, given only that `share_bp` of the payment is
    lost on average. Losses may be all or nothing, and a deductible does not remove those, so
    applying it to the average loss would be too cheap."""
    top = min(amount, t.deductible_minor + t.payment_limit_minor)  # a larger loss pays no more
    if top <= t.deductible_minor:
        return Fraction(0)
    reach = min(Fraction(amount * share_bp, 10_000 * top), Fraction(1))
    paid = reach * (top - t.deductible_minor) * Fraction(10_000 - t.coinsurance_bp, 10_000)
    return min(paid, Fraction(limit))


def _exact(x: float) -> Fraction:
    """The decimal a person wrote: 0.0002 is 2 in 10,000, without the binary remainder."""
    return Fraction(str(x))


def _up(x: Fraction, scale: int = SCALE) -> int:
    return math.ceil(x * int(10**scale))


def price(
    amount_minor: int, view: BookView, limit_minor: int, perils: tuple[Peril, ...] = PERILS
) -> tuple[Price, tuple[PerilPrice, ...]]:
    """`limit_minor` is the most that could be paid out on this payment, on top of `terms`.
    Every part is rounded up."""
    loads = view.loads
    e = replace(view.evidence, live=view.evidence.live.of_size(amount_minor),
                older=view.evidence.older.of_size(amount_minor))  # fmt: skip
    if not (min(loads.shock, loads.capital_ratio, loads.cost_of_capital, loads.expense) >= 0
            and loads.expense < 1):  # fmt: skip
        raise ValueError("loads must not be negative, and expense must be below 1")
    priors = {p.peril: p for p in view.priors}
    if missing := [p for p in perils if p not in priors]:
        raise ValueError(f"no prior for {', '.join(missing)}")
    lines, variance = [], 0.0
    for name in perils:
        prior = priors[name]
        mean, sd = posterior(prior, e)
        payout = _expected_payout(amount_minor, prior.loss_share_bp, view.terms, limit_minor)
        variance += (sd * float(payout)) ** 2
        lines.append(PerilPrice(
            name, _up(_exact(prior.rate), 9), math.ceil(prior.worth), prior.source,
            e.live.losses.get(name, 0) + e.older.losses.get(name, 0),
            _up(_exact(mean), 9), _up(_exact(mean) * payout),
        ))  # fmt: skip
    loss = sum(x.expected_loss for x in lines)
    doubt = _up(SPREAD * _exact(math.sqrt(variance)))
    shock = math.ceil(loss * _exact(loads.shock))
    capital = math.ceil(
        (loss + shock) * _exact(loads.capital_ratio) * _exact(loads.cost_of_capital)
    )
    net = loss + doubt + shock + capital
    expense = math.ceil(net * _exact(loads.expense) / (1 - _exact(loads.expense)))
    return Price(loss, doubt, shock, capital, expense, net + expense), tuple(lines)


def quote(decision: Decision, intent: Intent, book: BookView, now: int) -> Quote:
    """What cover for this decided payment would have cost. Never a promise: see `Simulated`.
    A payment that is not eligible still gets a price, to compare with."""
    if digest(intent.bound()) != decision.intent_digest:
        raise ValueError("the payment is not the one that was decided")
    terms, room = book.terms, book.room_minor()
    cost: Price | None = None
    lines: tuple[PerilPrice, ...] = ()
    limit = 0
    if same_money(intent, terms):
        limit = min(terms.covered(intent.amount_minor), room)
        cost, lines = price(
            intent.amount_minor, book, room or terms.payment_limit_minor, perils_for(intent)
        )
    reasons = before(decision, intent, book, now)
    q = Quote(
        id="",
        decision=decision.id,
        intent=intent.id,
        intent_digest=decision.intent_digest,
        customer=book.customer,
        version=book.version,
        amount_minor=intent.amount_minor,
        currency=intent.currency,
        payee=intent.payee,
        reference=intent.reference,
        account_tag=None if intent.account is None else account_tag(decision.id, intent.account),
        eligible=not reasons,
        reasons=reasons,
        perils=lines,
        price=cost,
        limit_minor=limit,
        terms=terms,
        live_payments=book.evidence.live.of_size(intent.amount_minor).payments,
        sandbox_payments=book.evidence.sandbox.payments,
        quoted_at=now,
        expires_at=decision.expires_at,
    )
    return replace(q, id=quote_id(q))


def quote_id(q: Quote) -> str:
    """The id that belongs to this content. It shows that a quote was changed by mistake. It
    does not stop someone who means to: they can work out the new id."""
    return "quo_" + digest(replace(q, id=""))[:24]


__all__ = ["DEFAULT_LOADS", "DEFAULT_PRIORS", "posterior", "price", "quote", "quote_id"]
