"""A protocol-neutral payment intent: the user's policy, the merchant world and one
payment, from which every adapter's encoder builds its wire object.

The same `Intent` encoded into AP2, Mastercard Verifiable Intent, Visa TAP/VIC, ACP,
x402 and KYAPay must get the same Guard verdict as the native Guard path
(`native_decision`): that is the cross-protocol equivalence the conformance suite and
the property tests check. Amounts are canonical micro-units (`scruple.guard.protocols.money`)
and are whole minor units of the currency, so every fiat format can carry them.

Merchant ids are the merchant's host name (`shop-3.example`), the one identity every
format can carry (x402 knows a merchant only by its resource URL). How each format names
the *payee* differs, so the registry is per protocol (`registry_for`).
"""

from __future__ import annotations

import hashlib
import random
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta

from scruple.guard.mandate import (
    CartLine,
    IntentItem,
    Mandate,
    MerchantRecord,
    PaymentRequest,
    sign_mandate,
)
from scruple.guard.protocols.keys import Keyring
from scruple.guard.protocols.money import SCALE, exponent, pow10
from scruple.guard.rules import Decision, GuardState, authorize

T0 = datetime(2026, 11, 2, 9, 0, tzinfo=UTC)
POLICY_KEY = "scrumple-guard-protocol-vectors-policy-key"
CATEGORIES = ("office_supplies", "electronics", "groceries", "books", "software")
MCC = {
    "office_supplies": "5943",
    "electronics": "5732",
    "groceries": "5411",
    "books": "5942",
    "software": "5734",
}


@dataclass(frozen=True)
class MerchantSpec:
    host: str
    name: str
    mcc: str
    evm: str  # x402 payTo address

    @property
    def website(self) -> str:
        return f"https://{self.host}"

    @property
    def payee_id(self) -> str:
        return "acct-" + self.host.split(".")[0]

    def payee_for(self, protocol: str) -> str:
        if protocol == "x402":
            return self.evm.lower()
        if protocol in ("acp", "kyapay"):
            return self.host
        return self.payee_id


def merchant(i: int, mcc: str = "5943") -> MerchantSpec:
    from scruple.guard.protocols.keys import evm

    return MerchantSpec(
        host=f"shop-{i}.example", name=f"Shop {i}", mcc=mcc, evm=evm(f"merchant-{i}").address
    )


@dataclass(frozen=True)
class Intent:
    seed: int
    currency: str
    per_txn_max: int
    budget: int
    step_up_above: int | None
    merchant: MerchantSpec
    allowed: tuple[MerchantSpec, ...]  # () = any merchant in the registry
    universe: tuple[MerchantSpec, ...]  # every merchant the registry knows
    not_before: datetime
    not_after: datetime
    now: datetime
    lines: tuple[CartLine, ...]
    shipping: int
    tax: int
    items: tuple[IntentItem, ...]
    max_uses: int = 5
    nonce: str = ""
    keyring: Keyring = field(default_factory=lambda: Keyring("vectors"))
    payee_override: str | None = None  # a payee swap: pay someone other than the merchant
    policy_currency: str | None = None  # the user's currency, when the payment's differs

    @property
    def auth_cur(self) -> str:
        """The currency the user authorised (policy and protocol limits)."""
        return self.policy_currency or self.currency

    @property
    def amount(self) -> int:
        return sum(x.total_minor for x in self.lines) + self.shipping + self.tax

    @property
    def unit(self) -> int:
        return pow10(SCALE - exponent(self.currency))

    def payee(self, protocol: str) -> str:
        return self.payee_override or self.merchant.payee_for(protocol)

    def policy(self) -> Mandate:
        m = Mandate(
            mandate_id=f"policy-{self.seed}",
            principal_id=self.keyring.principal,
            agent_id=self.keyring.agent,
            currency=self.auth_cur,
            issued_at=self.not_before,
            expires_at=self.not_after,
            per_txn_cap_minor=self.per_txn_max,
            cumulative_cap_minor=self.budget,
            step_up_above_minor=self.step_up_above,
            allowed_merchants=tuple(m.host for m in self.allowed),
            items=self.items,
            duplicate_window_hours=24,
        )
        return sign_mandate(m, POLICY_KEY)

    def registry_for(self, protocol: str) -> dict[str, MerchantRecord]:
        return {
            m.host: MerchantRecord(
                merchant_id=m.host, mcc=m.mcc, payee_account=m.payee_for(protocol)
            )
            for m in self.universe
        }

    def native_request(self, protocol: str) -> PaymentRequest:
        return PaymentRequest(
            request_id=f"req-{self.seed}",
            mandate_id=f"policy-{self.seed}",
            agent_id=self.keyring.agent,
            merchant_id=self.merchant.host,
            mcc=self.merchant.mcc,
            payee_account=self.payee(protocol),
            currency=self.currency,
            amount_minor=self.amount,
            lines=self.lines,
            shipping_minor=self.shipping,
            tax_minor=self.tax,
            idempotency_key=f"native-{self.seed}-{self.nonce}",
            at=self.now,
        )

    def native_decision(self, protocol: str, state: GuardState | None = None) -> Decision:
        st = state or GuardState(mandate_id=f"policy-{self.seed}")
        return authorize(
            self.policy(),
            self.native_request(protocol),
            st,
            self.registry_for(protocol),
            key=POLICY_KEY,
        )

    def with_(self, **kw: object) -> Intent:
        return replace(self, **kw)  # type: ignore[arg-type]


def _money(rng: random.Random, unit: int, lo: int, hi: int) -> int:
    return rng.randint(lo, hi) * unit


def generate(seed: int, *, currency: str | None = None, keyring: Keyring | None = None) -> Intent:
    """A valid intent that the native Guard allows (verdict `allow`), deterministic in
    the seed. Currency is USD unless asked (x402 and KYAPay coin settle in USDC)."""
    rng = random.Random(f"guard-intent-{seed}")
    cur = currency or "USD"
    unit = 10 ** (SCALE - exponent(cur))  # one minor unit, in micro-units
    universe = tuple(merchant(i, MCC[CATEGORIES[i % len(CATEGORIES)]]) for i in range(1, 7))
    mer = universe[rng.randrange(len(universe))]
    cat = next(c for c, v in MCC.items() if v == mer.mcc)
    lines = [
        CartLine(
            sku=f"sku-{seed}-{j}",
            category=cat,
            quantity=rng.randint(1, 3),
            unit_minor=_money(rng, unit, 300, 4000),
        )
        for j in range(rng.randint(1, 3))
    ]
    shipping = _money(rng, unit, 0, 800)
    tax = _money(rng, unit, 0, 500)
    amount = sum(x.total_minor for x in lines) + shipping + tax
    per_txn = amount + _money(rng, unit, 0, 5000)
    budget = per_txn * rng.randint(2, 6)
    step = per_txn + unit * 10_000 if rng.random() < 0.5 else None
    allowed: tuple[MerchantSpec, ...] = ()
    if rng.random() < 0.6:
        others = [m for m in universe if m != mer]
        allowed = (mer, *rng.sample(others, rng.randint(0, 2)))
        allowed = tuple(sorted(allowed, key=lambda m: m.host))
    items: tuple[IntentItem, ...] = ()
    if rng.random() < 0.5:
        qty_total = sum(x.quantity for x in lines)
        items = (
            IntentItem(
                category=cat,
                max_quantity=qty_total + rng.randint(0, 5),
                max_unit_minor=max(x.unit_minor for x in lines) + _money(rng, unit, 0, 1000),
            ),
        )
    start = T0 + timedelta(hours=rng.randint(0, 24 * 20))
    life = timedelta(days=rng.randint(2, 25))
    now = start + timedelta(minutes=rng.randint(5, int(life.total_seconds() // 60) - 5))
    nonce = hashlib.sha256(f"nonce-{seed}".encode()).hexdigest()
    return Intent(
        seed=seed,
        currency=cur,
        per_txn_max=per_txn,
        budget=budget,
        step_up_above=step,
        merchant=mer,
        allowed=allowed,
        universe=universe,
        not_before=start,
        not_after=start + life,
        now=now,
        lines=tuple(lines),
        shipping=shipping,
        tax=tax,
        items=items,
        nonce=nonce,
        keyring=keyring or Keyring("vectors"),
    )


__all__ = [
    "CATEGORIES",
    "MCC",
    "POLICY_KEY",
    "T0",
    "Intent",
    "MerchantSpec",
    "generate",
    "merchant",
]
