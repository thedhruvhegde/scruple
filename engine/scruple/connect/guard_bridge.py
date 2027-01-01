"""The bridge to the full engine's protocol parsers, which check every signature: AP2,
Mastercard Verifiable Intent, Visa, ACP, x402 and KYAPay. The light package leaves this out.

    n = normalise("ap2", payload, ctx, ask)          # refused if any check fails
    mandate = mandate_for(n, ask)                    # the signed limits, as a Mandate
    reading = read("ap2", payload, ctx, ask, mandate)
    Scrumple(mandate, rail, facts=[readings, ...]).pay(readings.add(reading))

AP2, Verifiable Intent and Visa carry limits the payer signed, so those become `principal`
terms. In ACP, x402 and KYAPay the limits come from the agent's own side. A broken one still
stops the payment, and a kept one confirms nothing."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from scruple.guard.protocols import ProtocolError, VerifyContext, get_adapter
from scruple.guard.protocols.base import Constraints, Normalised
from scruple.guard.protocols.money import SCALE

from ..pay import Line, Mandate, Term, money
from ..pay.decide import holds, places
from ..pay.model import Relation, Value
from . import wire
from .model import Ask, ConnectError, Reading, heard_from, intent_for, rescale

AGENT_SIDE = frozenset({"acp", "x402", "kyapay"})
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
# Amounts, and the fields for the network token that stands in for a card number. A token can
# look just like one, so we never store or repeat these two fields.
_SKIP = {"x402": frozenset({"amount", "value", "maxAmountRequired"}),
         "acp": frozenset({"number"}), "mastercard": frozenset({"token"})}  # fmt: skip


def normalise(protocol: str, payload: Any, ctx: VerifyContext, ask: Ask) -> Normalised:
    """Parse and verify, at `ask.now`. Every failed check is a refusal, except the ones the
    parser says a person may settle. `payload` is JSON or the object made from it."""
    try:
        adapter = get_adapter(protocol)
    except ValueError:
        raise ConnectError("unsupported_protocol", "We do not know this protocol") from None
    data = wire.load(payload, skip=_SKIP.get(protocol, frozenset()))
    if protocol == "acp":
        _refuse_card(data)
    try:
        n = adapter.normalise(data, ctx.at(_EPOCH + timedelta(milliseconds=ask.now)))
    except ProtocolError as e:
        raise _refusal(e.rule) from None
    except (ValueError, ArithmeticError):
        raise _refusal("P-STRUCT") from None
    for c in n.checks:
        if c.outcome == "deny":
            raise _refusal(c.rule)
    return n


def mandate_for(n: Normalised, ask: Ask, *, total_minor: int | None = None) -> Mandate:
    """The signed limits as a `Mandate`. Give it an id of its own in `Ask.mandate`: budgets are
    counted by that id. `total_minor` is needed when no total was signed, and can only lower
    one that was. An authorization with a minimum gap between payments is good for one payment
    here, because a mandate cannot hold both a gap and a lifetime total."""
    c = n.constraints
    if n.protocol in AGENT_SIDE:
        raise ConnectError("not_principal", "The agent's side set these limits, not the payer",
                           "Write the mandate yourself")  # fmt: skip
    currency = c.currency or n.payment.currency
    total = min((x for x in (_limit(c.budget_max, currency, ask), total_minor) if x is not None),
                default=None)  # fmt: skip
    if total is None:
        raise ConnectError("no_budget", "The message signs no total", "Pass total_minor")
    if c.merchants == ():
        raise ConnectError("nothing_allowed", "The signed list of sellers is empty")
    each = _limit(c.per_txn_max, currency, ask)
    return Mandate(
        id=ask.mandate, principal=c.principal, agent=ask.agent, currency=currency,
        per_payment_minor=total if each is None else min(each, total), total_minor=total,
        valid_from=ask.now if c.not_before is None else _ms(c.not_before),
        valid_until=ask.now if c.not_after is None else _ms(c.not_after),
        max_payments=_uses(c), scale=ask.scale,
        payees=tuple(_known_as(ask, m) for m in c.merchants or ()),
    )  # fmt: skip


def read(protocol: str, payload: Any, ctx: VerifyContext, ask: Ask, mandate: Mandate) -> Reading:
    """One signed message as a `Reading`. `mandate` is the one `Scrumple` will use: it must
    hold any signed total and count, because only the store can enforce those. A message
    seen before is accepted again for the same payment and refused for another; `ctx.nonces`
    remembers that, in this process only."""
    n = normalise(protocol, payload, ctx, ask)
    c, p, payer_signed = n.constraints, n.payment, protocol not in AGENT_SIDE
    if payer_signed:
        _check_mandate(c, mandate, ask)
    if p.lines and sum(x.total_minor for x in p.lines) + p.shipping + p.tax != p.amount:
        raise ConnectError("cart_total", "The items do not add up to the amount")
    named = protocol != "kyapay" and n.meta.get("mode") != "immediate"
    if named and p.agent != ask.agent:
        raise ConnectError("wrong_agent", "Another agent signed this payment")
    start, end = c.not_before, c.not_after
    wire.in_time(ask.now, since=_ms(start - ctx.skew) if start else 0,
                 until=_ms(end) if end else ask.now + 1)  # fmt: skip

    rail = "stablecoin" if protocol == "x402" or n.meta.get("stp") == "coin" else "card"
    intent = intent_for(
        ask, amount_minor=p.amount, scale=SCALE, currency=p.currency,
        payee=p.merchant_id, rail=rail, account=None if p.payee == p.merchant_id else p.payee,
        reference=n.meta.get("checkout_id"), category=p.mcc,
        plan="recurring" if p.recurring else "once",
        lines=tuple(Line(x.sku, x.quantity, x.unit_minor) for x in p.lines),
        facts={k: n.meta[k] for k in ("network", "asset") if k in n.meta},
    )  # fmt: skip
    if protocol == "x402" and ask.host is not None:
        heard_from(ask, p.merchant_id)

    terms: list[Term] = []
    values = intent.values()

    def limit(about: str, relation: Relation, value: Value | None, text: str) -> None:
        t = Term(about, relation, value or 0, "principal", c.ref, text)
        if value is not None and (payer_signed or not holds(t, values[about])):
            terms.append(t)

    most, least = (_limit(x, p.currency, ask) for x in (c.per_txn_max, c.per_txn_min))
    limit("currency", "is", c.currency, f"The signed limit is in {c.currency}")
    limit(
        "amount", "at_most", most, f"The signed limit is {money(most or 0, p.currency, ask.scale)}"
    )
    limit(
        "amount",
        "at_least",
        least,
        f"The signed minimum is {money(least or 0, p.currency, ask.scale)}",
    )
    sellers = None if c.merchants is None else tuple(_known_as(ask, m) for m in c.merchants)
    limit("payee", "in", sellers, "This seller is not on the signed list")
    limit("plan", "is", "once" if c.recurring_allowed is False else None,
          "Only a one-time payment was signed for")  # fmt: skip

    def object_to(about: str, text: str) -> None:
        terms.append(Term(about, "deny", True, "principal", c.ref, text))

    if c.payees is not None and p.payee not in c.payees:
        object_to("recipient", "The money would go to someone who is not on the signed list")
    elif c.payees is None and rail == "card" and _known_as(ask, p.payee) != intent.payee:
        object_to("approval", "The money would go to an account nobody has tied to this seller")
    for check in n.checks:
        if check.outcome != "allow":
            object_to("approval", "The protocol asks for a person to confirm this payment")

    # an ACP message is signed by the agent's side alone, so a name in it is only a claim
    from_seller = ask.host is not None and _known_as(ask, ask.host) == intent.payee
    if protocol == "acp" and not from_seller:
        object_to("approval", "The message names a seller, and nobody confirmed who sent it")

    for key in p.replay_keys:
        mark = f"{key}|{intent.id}"
        t, until = ask.now / 1000, max(ask.now, _ms(end) if end else 0) / 1000 + 86_400
        if not ctx.nonces.consume((key, mark), until, t) and not ctx.nonces.seen(mark, t):
            raise ConnectError("replayed", "This message was already used for another payment",
                               "Ask the agent to sign a new one")  # fmt: skip
    return Reading(protocol, n.version, intent, tuple(terms), {"authorization": c.ref},
                   _notes(n, from_seller))  # fmt: skip


def _check_mandate(c: Constraints, m: Mandate, ask: Ask) -> None:
    budget, uses = _limit(c.budget_max, c.currency or m.currency, ask), _uses(c)
    lasting = m.id == ask.mandate and m.period_ms is None
    if (budget is not None and not (lasting and m.total_minor <= budget)) or (
        uses is not None and not (lasting and 0 < (m.max_payments or 0) <= uses)
    ):
        raise ConnectError("budget_not_enforced", "The signed total or number of payments is "
                           "stricter than the mandate", "Use mandate_for")  # fmt: skip


def _uses(c: Constraints) -> int | None:
    again = c.agent_recurrence
    if c.single_use or (again and again.min_interval):
        return 1
    return again.max_occurrences if again else None


def _notes(n: Normalised, from_seller: bool) -> tuple[str, ...]:
    out = []
    if not from_seller:
        out.append("The site that sent this message is not one you know as this seller's")
    if n.meta.get("mode") == "immediate":
        out.append("The message does not say which agent it was signed for")
    if not n.payment.lines:
        out.append("The message has no list of items")
    if n.protocol == "kyapay":
        out.append("The token issuer names the agent, and we did not compare that name with yours")
    if n.protocol in ("acp", "kyapay"):
        out.append("The limits in this message were set by the agent's side")
    return tuple(out)


def _refuse_card(data: dict[str, Any]) -> None:
    at: Any = data
    for key in ("delegate_payment", "payment_method", "card_number_type"):
        at = at.get(key) if isinstance(at, dict) else None
    if at != "network_token":
        raise ConnectError("card_number", "The message may hold a card number",
                           "Use a network token")  # fmt: skip


def _refusal(rule: str) -> ConnectError:
    if rule == "P-FRESH":
        return ConnectError("expired", "The message has expired or is not valid yet",
                            "Ask for a new one")  # fmt: skip
    return ConnectError("protocol_check", f"The message failed the check {rule}")


def _known_as(ask: Ask, name: str) -> str:
    return ask.payees.get(name, name)


def _ms(t: datetime) -> int:
    return (t - _EPOCH) // timedelta(milliseconds=1)


def _limit(micro: int | None, currency: str, ask: Ask) -> int | None:
    return None if micro is None else rescale(micro, SCALE, places(currency, ask.scale))
