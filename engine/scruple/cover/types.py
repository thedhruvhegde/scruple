"""The types the pricing, book and ledger code share.

Settings (`Prior`, `Loads`) hold floats. Anything that is stored, hashed or shown to a
customer holds integers only. A price on a small payment is a fraction of a cent, so price
parts are integers in units of 10**-SCALE minor units, rounded up: a real risk never
becomes zero."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Literal, get_args

from scruple.pay.model import Mode

NOTICE = "Simulated. Not an offer of cover."
SCALE = 6
DAY_MS = 86_400_000

Peril = Literal["duplicate", "wrong_amount", "wrong_payee", "over_mandate", "attack_diverted"]
PERILS: tuple[Peril, ...] = get_args(Peril)


@dataclass(frozen=True, slots=True)
class Simulated:
    """Base of every object that could be mistaken for a promise. Neither field can be set."""

    binding: Literal[False] = field(default=False, init=False)
    notice: str = field(default=NOTICE, init=False)


@dataclass(frozen=True, slots=True)
class Reason:
    """Why something is not covered: a stable code and a sentence for a finance lead."""

    code: str
    text: str


@dataclass(frozen=True, slots=True)
class Terms:
    """What cover would pay. Caps are on money paid out within one period. Every default is
    a judgement, not a market term."""

    currency: str = "USD"
    coinsurance_bp: int = 2_000  # the customer's own share of each loss
    deductible_minor: int = 0  # per payment
    payment_limit_minor: int = 100_000
    customer_cap_minor: int = 1_000_000
    version_cap_minor: int = 5_000_000  # all customers on one agent version
    book_cap_minor: int = 10_000_000
    period_ms: int = 365 * DAY_MS
    claim_window_ms: int = 120 * DAY_MS  # from payment to report
    report_lag_ms: int = 30 * DAY_MS  # assumed mean delay before a loss is reported; 0: at once

    def __post_init__(self) -> None:
        sums = (self.deductible_minor, self.payment_limit_minor, self.customer_cap_minor,
                self.version_cap_minor, self.book_cap_minor, self.report_lag_ms)  # fmt: skip
        if min(sums) < 0 or not 0 <= self.coinsurance_bp <= 10_000:
            raise ValueError("terms cannot be negative, and coinsurance is 0 to 10,000")
        if min(self.period_ms, self.claim_window_ms) <= 0:
            raise ValueError("the period and the claim window must be longer than zero")

    def covered(self, loss_minor: int) -> int:
        """What one loss would pay before caps: (1 - c) * min(max(loss - d, 0), L)."""
        over = min(max(loss_minor - self.deductible_minor, 0), self.payment_limit_minor)
        return over * (10_000 - self.coinsurance_bp) // 10_000


@dataclass(frozen=True, slots=True)
class Prior:
    """The rate assumed for one peril before any evidence. Shown beside every price, because
    with few payments it decides the price."""

    peril: Peril
    rate: float  # chance that one approved payment is lost this way
    worth: float  # how many payments of evidence the assumption counts as
    loss_share_bp: int  # the part of the payment that is not recovered
    source: str


@dataclass(frozen=True, slots=True)
class Count:
    """`amount_minor` is what the payments add up to. Without it they are taken to be as large
    as the payment being priced, so give it for real payments."""

    payments: int = 0
    losses: Mapping[Peril, int] = field(default_factory=dict)
    amount_minor: int | None = None

    def __post_init__(self) -> None:
        if min(self.payments, self.amount_minor or 0, *self.losses.values()) < 0:
            raise ValueError("counts cannot be negative")

    def of_size(self, amount_minor: int) -> Count:
        """Credit for a payment of this size: no more payments than the same money would have
        made at that size. Thousands of one-cent payments say little about a large one."""
        if self.amount_minor is None:
            return self
        return replace(self, payments=min(self.payments, self.amount_minor // amount_minor))


@dataclass(frozen=True, slots=True)
class Evidence:
    """What is known about one customer's agent. `older` is the same agent before its last
    change of model, prompt or tools."""

    live: Count = field(default_factory=Count)
    sandbox: Count = field(default_factory=Count)
    older: Count = field(default_factory=Count)


@dataclass(frozen=True, slots=True)
class Loads:
    """Loads on top of a payment's own expected loss. `shock` and `capital_ratio` come from a
    book simulation (`book.loads`); the other two are choices."""

    shock: float  # extra expected loss from shared faults, as a share of expected loss
    capital_ratio: float  # (99.5% book loss - mean) / mean
    cost_of_capital: float = 0.15
    expense: float = 0.30  # share of the price, with profit


@dataclass(frozen=True, slots=True)
class BookView:
    """The book as one customer's agent sees it at one moment: all that `quote` needs besides
    the payment. The operator sets `version` and `mode`; the agent's word is not used. A version
    name must mean the same model, prompt and tools for every customer, because all who use it
    share a cap and an alarm."""

    customer: str
    version: str
    mode: Mode
    priors: tuple[Prior, ...]
    loads: Loads
    terms: Terms = field(default_factory=Terms)
    evidence: Evidence = field(default_factory=Evidence)
    customer_used_minor: int = 0  # would-have-paid plus reserved, this period
    version_used_minor: int = 0
    book_used_minor: int = 0
    stopped: tuple[Reason, ...] = ()  # alarms that stop new cover (`watch.Watch.stopped`)

    def room_minor(self) -> int:
        """The most one more loss could pay under the three running caps."""
        t = self.terms
        return max(0, min(t.customer_cap_minor - self.customer_used_minor,
                          t.version_cap_minor - self.version_used_minor,
                          t.book_cap_minor - self.book_used_minor))  # fmt: skip


@dataclass(frozen=True, slots=True)
class PerilPrice:
    """One peril's line in a quote, with the prior it rests on."""

    peril: Peril
    prior_ppb: int  # rates in parts per billion, rounded up
    prior_worth: int
    prior_source: str
    losses: int  # live and older losses seen
    rate_ppb: int  # after evidence
    expected_loss: int  # scaled


@dataclass(frozen=True, slots=True)
class Price:
    """All parts in units of 10**-SCALE minor units. They add up to `total` exactly."""

    expected_loss: int
    uncertainty: int
    shared_shock: int
    capital: int
    expense: int
    total: int
    scale: int = SCALE


@dataclass(frozen=True, slots=True)
class Quote(Simulated):
    """What cover for one decided payment would cost. `eligible` False means a guarantee would
    not have applied, for the `reasons` given; the price is then only for comparison.

    For the operator. `limit_minor` and an alarm on the version follow other customers' losses,
    so show a customer neither."""

    id: str
    decision: str
    intent: str
    intent_digest: str
    customer: str
    version: str
    amount_minor: int
    currency: str
    payee: str
    reference: str | None
    account_tag: str | None  # `account_tag(decision id, account)`: compare, never display
    eligible: bool
    reasons: tuple[Reason, ...]
    perils: tuple[PerilPrice, ...]  # empty when the currency cannot be priced
    price: Price | None
    limit_minor: int  # the most this payment could have paid: terms and remaining caps
    terms: Terms
    live_payments: int  # clean ones, as credited to a payment of this size
    sandbox_payments: int
    quoted_at: int
    expires_at: int


__all__ = [
    "DAY_MS", "NOTICE", "PERILS", "SCALE", "BookView", "Count", "Evidence", "Loads",
    "Peril", "PerilPrice", "Price", "Prior", "Quote", "Reason", "Simulated", "Terms",
]  # fmt: skip
