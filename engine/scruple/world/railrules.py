"""The nine rails as data: states, timing, limits, and the codes a bank or card network uses.

Every rail is a model, not the real thing. `modelled_on` says what it copies and `simplified`
says what it leaves out."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from .bank import banking_day
from .types import DAY, HOUR, MINUTE, SECOND

Moves = Mapping[str, tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class RailRule:
    moves: Moves  # state -> the states it may go to next
    finality: Literal["claimable", "final"]  # once paid; until then see `undo_ms`
    modelled_on: str
    simplified: str
    settle: Callable[[int], int] = lambda ms: ms  # when money sent at `ms` lands
    undo_ms: int = 0  # how long the payer alone may take it back
    claims_ms: int = 0  # how long the payer may dispute it
    limit_minor: int | None = None
    currency: str | None = None  # the only one it carries
    codes: Mapping[str, str] = field(default_factory=dict)  # bad account -> the rail's code
    late: bool = False  # a bad account shows only after the payment has settled

    @property
    def holds(self) -> bool:
        return "authorized" in self.moves


_TAKEN = ("captured", "refunded", "returned")
_HELD: Moves = {
    "new": ("authorized", "partially_authorized", "declined", "captured"),
    "authorized": ("authorized", "captured", "voided", "expired"),
    "partially_authorized": ("captured", "voided", "expired"),
    "captured": _TAKEN,
}
_INSTANT: Moves = {
    "new": ("accepted", "rejected", "not_posted", "pending", "declined"),
    "not_posted": ("accepted", "rejected"),
    "accepted": ("returned", "refunded"),
}
_BATCH: Moves = {
    "new": ("submitted", "declined", "settled", "returned"),
    "submitted": ("settled", "rejected", "voided"),
    "settled": ("returned", "refunded"),
}
_ISO = {"none": "AC03", "closed": "AC04", "frozen": "AC06"}


def _instant(on: str, **more: Any) -> RailRule:
    return RailRule(
        _INSTANT, "final", on,
        "Answers at once, day and night. Every bank has the network's limit, though real banks "
        "set lower ones. A receiver that has not posted decides by the end of the next banking "
        "day.", settle=lambda ms: ms + 5 * SECOND, codes=_ISO, **more,
    )  # fmt: skip


RAILS: Mapping[str, RailRule] = {
    "card": RailRule(
        _HELD, "claimable", "US online card payments, customer-initiated, Visa timing",
        "Posts at capture, not a day later. Every hold lasts 7 days and every dispute window "
        "is 120 days from capture. No 3-D Secure, address check or interchange.",
        undo_ms=7 * DAY, claims_ms=120 * DAY),
    "wallet": RailRule(
        _HELD, "final", "A prepaid balance with a software vendor",
        "No top-up. Only the seller can give money back.", undo_ms=7 * DAY),
    "credit_line": RailRule(
        _HELD, "final", "Trade credit from a lender that pays the seller",
        "No dispute right. Interest is in bank.py.", undo_ms=7 * DAY),
    "ach": RailRule(
        _BATCH, "claimable", "Same-day ACH between US businesses (CCD)",
        "One file a day: sent by 16:45, settles at 17:00. Over 1,000,000 USD is refused; real "
        "ACH would settle it a day later. A seller's debit posts at once. Reversals have five "
        "banking days and a business has two to return a debit.",
        settle=lambda ms: banking_day(ms, cutoff=16 * HOUR + 45 * MINUTE),
        undo_ms=7 * DAY, claims_ms=2 * DAY, limit_minor=100_000_000, currency="USD",
        codes={"none": "R03", "closed": "R02", "frozen": "R16"}, late=True),
    "rtp": _instant("RTP, with its 10,000,000 USD limit", limit_minor=1_000_000_000,
                    currency="USD"),
    "fednow": _instant("FedNow, with its 10,000,000 USD limit", limit_minor=1_000_000_000,
                       currency="USD"),
    "sepa": _instant("SEPA Instant", currency="EUR"),
    "wire": RailRule(
        _BATCH, "final", "A Fedwire customer transfer",
        "Open on weekdays until 18:45. Lands ten minutes after sending, or at 09:10 on the next "
        "banking day. The bank pays on the account number and does not look at the name.",
        settle=lambda ms: _wire(ms), codes=_ISO, late=True),
    "stablecoin": RailRule(
        _BATCH, "final", "USDC on an Ethereum layer 2",
        "Final after 20 minutes. No network fee. An address nobody holds still takes the money. "
        "The issuer can freeze an address, and sending to it then fails.",
        settle=lambda ms: ms + 20 * MINUTE, currency="USDC",
        codes={"frozen": "recipient_frozen"}),
}  # fmt: skip


def _wire(ms: int) -> int:
    today = banking_day(ms, cutoff=18 * HOUR + 45 * MINUTE, at=9 * HOUR + 10 * MINUTE)
    return max(today, ms + 10 * MINUTE)


# What a code means. The word is for the person who reads the payment.
CODES: Mapping[str, str] = {
    "05": "the card's bank said no", "10": "only a part was approved", "46": "the card is closed",
    "51": "not enough money", "10.4": "our bank took it back as not authorized",
    "AC03": "no such account", "AC04": "account closed", "AC06": "account frozen",
    "refused_by_bank": "our own bank refused to send it",
    "refused_by_receiver": "the other bank refused it",
    "recipient_frozen": "the issuer has frozen this address",
    "R01": "not enough money", "R02": "account closed", "R03": "no such account",
    "R05": "consumer account, wrong entry class", "R07": "authorization revoked",
    "R10": "not authorized", "R11": "not as authorized", "R16": "account frozen",
    "R20": "account does not take transfers", "R29": "a business did not authorize this",
}  # fmt: skip
# ACH returns a consumer may send up to 60 days later. The others take two banking days.
LATE_RETURNS = ("R05", "R07", "R10", "R11")
# what a payer may say in a dispute, with the card network's code for it
DISPUTES = {"not_authorized": "10.4", "wrong_amount": "12.5", "duplicate": "12.6",
            "not_received": "13.1", "cancelled": "13.2"}  # fmt: skip
PAID = ("captured", "settled", "accepted")
FAILED = ("declined", "rejected", "returned", "voided", "expired")
KEY_MS = 24 * HOUR  # a rail forgets an idempotency key, and then it would pay again
