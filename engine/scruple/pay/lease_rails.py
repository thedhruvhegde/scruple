"""The same bound outside the agent's process: a lease as settings for a payment rail.

Each function returns plain values to pass to that rail's own client. Nothing here calls a
rail. Modelled on the public documents named in each docstring, as of January 2027. Set the
limit up on the rail before the holder spends, and use new settings for each lease: a limit
that is raised with every refill is no limit. Set up one of these for a lease, never two: two
deposits for one lease are twice its limit.

Payees can claim, and merchants can capture, long after the lease is over. Reclaim a lease
on the rail's total only when the channel is closed or the card cancelled and settled."""

from __future__ import annotations

import hashlib
from typing import Any

from .lease import Lease
from .model import PayError

# currencies that a token is taken to stand for, one to one
TOKENS = ("USD", "EUR", "USDC", "USDT", "EURC")


def x402_deposit(lease: Lease, *, token_decimals: int = 6) -> dict[str, Any]:
    """One payment channel for the `batch-settlement` scheme, holding the whole lease and no
    more. Vouchers in a channel are running totals, so the payee can claim at most `deposit`.
    The salt is new for each lease, which keeps two leases from sharing a channel. What is
    not claimed comes back only after the channel's withdrawal delay, 15 minutes or longer.

    https://github.com/x402-foundation/x402/tree/main/specs/schemes/batch-settlement"""
    return {
        "scheme": "batch-settlement",
        "payTo": _one_payee(lease),
        "deposit": _tokens(lease, lease.limit, token_decimals),
        "maxAmountPerRequest": _tokens(lease, lease.per_payment, token_decimals),
        "salt": "0x" + hashlib.sha256(lease.id.encode()).hexdigest(),
        "expires": lease.not_after,
    }


def mpp_session(lease: Lease, *, token_decimals: int = 6) -> dict[str, Any]:
    """One session of the Machine Payments Protocol: a deposit, then vouchers that are running
    totals. `warnings` is for the person who sets it up.

    https://docs.stripe.com/payments/machine/mpp/sessions"""
    cents = lease.decimals + lease.scale <= 2
    return {
        "intent": "session",
        "recipient": _one_payee(lease),
        "deposit": _tokens(lease, lease.limit, token_decimals),
        "maxAmountPerRequest": _tokens(lease, lease.per_payment, token_decimals),
        "expires": lease.not_after,
        "warnings": [] if cents else [
            "Stripe records whole cents. Part of a cent left when the session closes is lost."
        ],
    }  # fmt: skip


def card_limit(lease: Lease) -> dict[str, Any]:
    """Limits for a new virtual card, in the shape of Stripe Issuing's spending controls. Make
    one card per lease and cancel it at `cancel_at`. This is a weaker bound than a deposit: a
    merchant can capture more than was authorised, and the card's own totals can be 30
    seconds behind.

    https://docs.stripe.com/issuing/controls/spending-controls"""
    _on(lease, "card")
    each, rest = divmod(lease.per_payment, 10**lease.scale)
    if rest or not each:
        raise PayError("inexact_amount", "A card cannot hold a limit in parts of a minor unit")
    return {
        "currency": lease.currency.lower(),
        "spending_controls": {
            "spending_limits": [
                {"amount": lease.limit_minor, "interval": "all_time"},
                {"amount": each, "interval": "per_authorization"},
            ]
        },
        "cancel_at": lease.not_after,
    }


def _on(lease: Lease, rail: str) -> None:
    if lease.rail != rail:
        raise PayError("wrong_rail", f"This lease is for {lease.rail}, not for {rail}")


def _one_payee(lease: Lease) -> str:
    """A deposit for each payee would add up to more than the lease."""
    _on(lease, "stablecoin")
    if len(lease.payees) != 1 or not lease.payees[0][1]:
        raise PayError("one_payee", "A deposit has one receiver: lease to one payee, by account")
    return lease.payees[0][1]


def _tokens(lease: Lease, units: int, decimals: int) -> str:
    if lease.currency not in TOKENS:
        raise PayError("no_token", f"No token is known to be worth one {lease.currency}")
    amount, rest = divmod(units * 10**decimals, 10 ** (lease.decimals + lease.scale))
    if rest:
        raise PayError("inexact_amount", f"{decimals} token decimals cannot hold this amount")
    return str(amount)
