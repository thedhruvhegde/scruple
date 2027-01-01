"""One purchase in every protocol: two oak chairs at 21.00 USD from shop.example."""

from __future__ import annotations

import copy
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any

from scruple.connect import Ask, Reading, guard_bridge, issuing, mpp, stripe, ucp, x402
from scruple.guard.mandate import CartLine, IntentItem
from scruple.guard.protocols import ENCODERS, VerifyContext
from scruple.guard.protocols.intent import Intent as Order
from scruple.guard.protocols.intent import merchant
from scruple.pay import Intent, Line, Mandate, Term, digest

NOW = 1_798_761_600_000  # 1 January 2027
SHOP = "shop.example"
PAY_TO = "0x209693bc6afc0c5328ba36faf03c514ef312287c"
WHEN = datetime(2027, 1, 1, tzinfo=UTC)
# the shop has a different name in each format, and the payer knows them all
NAMES = {
    SHOP: SHOP, "shop-1.example": SHOP, "acct-shop-1": SHOP, "profile_test_shop": SHOP,
    "1234567890": SHOP, "shop-2.example": "other.example",
}  # fmt: skip
ASK = Ask("agent-1", "m-1", NOW, reference="PO-7", lines=(Line("chair-oak", 2, 2100),),
          payees=NAMES, host=SHOP)  # fmt: skip
MANDATE = Mandate("m-1", "user-1", "agent-1", "USD", 5000, 10_000, NOW - 1000, NOW + 86_400_000,
                  max_payments=1, payees=(SHOP,))  # fmt: skip


@dataclass(frozen=True)
class Case:
    """What may go wrong with the same purchase, whoever carries it."""

    unit: int = 2100
    seller: str = SHOP
    expired: bool = False


def purchase(i: Intent) -> str:
    """What is being bought, whatever carries it: no rail, account or method."""
    return digest([i.id, i.agent, i.mandate, i.amount_minor, i.currency, i.payee, i.reference,
                   i.lines, i.plan, sorted(i.extras), i.scale])  # fmt: skip


class Accounts:
    """The payer's vendor master: where each seller is really paid."""

    def terms(self, intent: Intent) -> tuple[Term, ...]:
        if intent.account is None and intent.rail != "stablecoin":
            return ()
        real = PAY_TO if intent.rail == "stablecoin" else "acct-shop-1"
        known = {SHOP: real}.get(intent.payee, "none")
        return (Term("account", "is", known, "record", "vendor 1"),)


def order(case: Case = Case(), **changes: Any) -> Order:  # noqa: B008
    shop = replace(merchant(1 if case.seller == SHOP else 2), evm=PAY_TO)
    spec = Order(
        seed=7, currency="USD", per_txn_max=100_000_000, budget=100_000_000, step_up_above=None,
        merchant=shop, allowed=(merchant(1), merchant(2)), universe=(shop,),
        not_before=WHEN - timedelta(days=1), not_after=WHEN + timedelta(days=5), now=WHEN,
        lines=(CartLine(sku="chair-oak", category="office_supplies", quantity=2,
                        unit_minor=case.unit * 10_000),),
        shipping=0, tax=0, max_uses=1, nonce="ab" * 32,
        items=(IntentItem(category="office_supplies", max_quantity=9, max_unit_minor=10**9),),
    )  # fmt: skip
    return replace(spec, **changes)


def network_token(request: dict[str, Any]) -> dict[str, Any]:
    method = {**request["payment_method"], "card_number_type": "network_token"}
    return {**request, "payment_method": method}


def card_settled(claims: dict[str, Any]) -> dict[str, Any]:
    token = {"type": "visa_vic", "payment_token": "4895370012003478",
             "token_expiration_month": "08", "token_expiration_year": "2029",
             "token_security_code": "123"}  # fmt: skip
    return {**claims, "stp": "card", "sti": token}


HOOKS: dict[str, dict[str, Callable[[Any], Any]]] = {
    "acp": {"request": network_token}, "kyapay": {"claims": card_settled},
}  # fmt: skip


def context(spec: Order) -> VerifyContext:
    return spec.keyring.context(datetime(2001, 1, 1, tzinfo=UTC))  # its clock must not matter


def payload(protocol: str, spec: Order) -> dict[str, Any]:
    return ENCODERS[protocol](spec, HOOKS.get(protocol))


def bridged(protocol: str) -> Callable[[Case, Ask, Mandate], Reading]:
    def go(case: Case, ask: Ask, mandate: Mandate) -> Reading:
        spec = order(case)
        sent = payload(protocol, spec)
        host = replace(ask, host=spec.merchant.host)
        return guard_bridge.read(protocol, sent, context(spec), host, mandate)

    return go


def edited(example: Mapping[str, Any], path: str, value: Any) -> dict[str, Any]:
    out: Any = copy.deepcopy(dict(example))
    at = out
    *parents, last = path.split(".")
    for key in parents:
        at = at[int(key) if key.isdigit() else key]
    at[last] = value
    return dict(out)


def cents(case: Case) -> int:
    return 2 * case.unit


def _ucp(case: Case, ask: Ask, _: Mandate) -> Reading:
    msg = edited(ucp.EXAMPLE, "line_items.0.item.price", case.unit)
    msg["totals"] = [{"type": t, "amount": cents(case)} for t in ("subtotal", "total")]
    return ucp.read(msg, ask)


def challenge(header: str = mpp.EXAMPLE, **fields: Any) -> str:
    """The example challenge, with other fields in its request."""
    return header.replace(mpp.encode(mpp.REQUEST), mpp.encode(mpp.REQUEST | fields))


def _mpp(case: Case, ask: Ask, _: Mandate) -> Reading:
    header = challenge(amount=str(cents(case))).replace(SHOP, case.seller)
    return mpp.read(header, ask)


def _x402(case: Case, ask: Ask, _: Mandate) -> Reading:
    msg = edited(x402.EXAMPLE, "accepts.0.amount", str(cents(case) * 10_000))
    msg["resource"]["url"] = f"https://{case.seller}/orders/7"
    return x402.read(msg, ask, assets=x402.USDC)


def _spt(case: Case, ask: Ask, _: Mandate) -> Reading:
    msg = edited(stripe.EXAMPLE, "usage_limits.max_amount", cents(case))
    if case.seller != SHOP:
        msg["seller_details"]["network_business_profile"] = "profile_other"
    return stripe.read_shared_token(msg, ask)


def _issuing(case: Case, ask: Ask, _: Mandate) -> Reading:
    msg = edited(issuing.EXAMPLE, "data.object.pending_request.amount", cents(case))
    if case.seller != SHOP:
        msg["data"]["object"]["merchant_data"]["network_id"] = "9999999999"
    return issuing.read_stripe(msg, ask)


READERS: dict[str, Callable[[Case, Ask, Mandate], Reading]] = {
    "ucp": _ucp, "mpp": _mpp, "x402 v2": _x402, "stripe token": _spt,
    "stripe issuing": _issuing,
    **{f"{p} (bridge)": bridged(p) for p in
       ("ap2", "mastercard", "visa", "acp", "x402", "kyapay")},
}  # fmt: skip


def read(name: str, case: Case = Case()) -> Reading:  # noqa: B008
    late = 40 * 86_400_000 if case.expired else 0
    lines = (Line("chair-oak", 2, case.unit),)
    ask = replace(ASK, now=NOW + late, lines=lines, host=case.seller)
    return READERS[name](case, ask, MANDATE)
