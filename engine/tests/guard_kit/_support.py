"""Helpers for the Guard kit tests: a small mandate in cents (synthetic) and its merchants."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from scruple.guard.kit import Guard, MemoryUsageStore, Plan
from scruple.guard.mandate import Mandate, MerchantRecord, PaymentRequest, sign_mandate

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
KEY = "kit-test-mandate-key"
REGISTRY = {
    "shop-1": MerchantRecord(merchant_id="shop-1", mcc="5943", payee_account="acct-shop-1"),
    "shop-2": MerchantRecord(merchant_id="shop-2", mcc="5732", payee_account="acct-shop-2"),
}


def mandate(**kw: object) -> Mandate:
    base: dict[str, object] = {
        "mandate_id": "m-kit",
        "principal_id": "user-1",
        "agent_id": "agent-1",
        "currency": "USD",
        "issued_at": T0,
        "expires_at": T0 + timedelta(days=30),
        "per_txn_cap_minor": 50_00,
        "cumulative_cap_minor": 200_00,
        "step_up_above_minor": 30_00,
    }
    base.update(kw)
    return sign_mandate(Mandate.model_validate(base), KEY)


def request(n: int, amount: int, *, merchant: str = "shop-1", hours: int = 0) -> PaymentRequest:
    rec = REGISTRY[merchant]
    return PaymentRequest(
        request_id=f"req-{n}",
        mandate_id="m-kit",
        agent_id="agent-1",
        merchant_id=merchant,
        mcc=rec.mcc,
        payee_account=rec.payee_account,
        currency="USD",
        amount_minor=amount,
        shipping_minor=amount,  # no cart lines: the amount is the whole cart
        idempotency_key=f"idem-{n}",
        at=T0 + timedelta(hours=1 + hours),
    )


def guard(
    m: Mandate | None = None,
    *,
    free: int = 10_000,
    key: str | None = KEY,
    api_key: str | None = None,
) -> Guard:
    """A Guard over `m` (default `mandate()`), metered in memory, clock fixed at T0."""
    return Guard(
        m or mandate(),
        Plan("test", free, Decimal("0.01")),
        registry=REGISTRY,
        key=key,
        usage_store=MemoryUsageStore(),
        api_key=api_key,
        clock=lambda: T0,
    )
