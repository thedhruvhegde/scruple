"""From a tool's arguments to the payment they describe, and back from its answer."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import asdict, astuple, dataclass, is_dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from ..canon import card_number, digest
from ..decide import places
from ..model import Intent, Mandate, PayError

Args = Mapping[str, Any]
PAYS = {"pay", "payment", "payout", "charge", "transfer", "purchase", "buy", "wire", "remit",
        "disburse", "topup", "subscribe", "refund"}  # fmt: skip
READS = {"get", "list", "find", "check", "is", "has", "calc", "calculate", "format", "parse",
         "validate", "verify", "record", "log", "show", "fetch", "search", "cancel", "approve",
         "test"}  # fmt: skip
MOST = 10**15  # more than any real payment, and exact in every JSON reader


@dataclass(frozen=True, slots=True)
class Fields:
    """Which tool argument holds which fact about the payment.

    `reference` is the business key: the invoice, order or request being paid. The payment's
    id comes from it, so the same invoice under a new tool call is the same payment. Without
    one, the same amount to the same payee and account is taken to be the same payment, for
    good: a second one is stopped. `part` tells instalments of one invoice apart; until the
    store can add them up, a second part is stopped as already paid.

    Every field named here must be in the call, except `part`. An argument not named here is
    not checked, but a person's yes holds only while it stays the same."""

    amount: str
    payee: str
    account: str | None = None
    reference: str | None = None
    part: str | None = None
    currency: str | None = None  # None: the mandate's currency
    unit: Literal["minor", "major"] = "minor"  # major: 12.50 means 1250 cents
    rail: str = "card"  # the rail this tool pays on, not an argument name

    @property
    def names(self) -> tuple[str, ...]:
        """The arguments it names."""
        return tuple(n for n in astuple(self)[:6] if n is not None)


def to_intent(args: Args, fields: Fields, mandate: Mandate) -> Intent:
    """The payment this tool call would make. Nothing in the id comes from the clock, the
    framework's call id or the model's prose, so a retry is the same payment."""
    if card_number(json.dumps(args, default=str, ensure_ascii=False)):
        raise PayError(
            "card_number", "An argument holds a full card number. Use a saved payment method"
        )
    currency = mandate.currency
    if fields.currency is not None:
        currency = _text(args, fields.currency).upper()
    elif str(args.get("currency") or currency).upper() != currency:
        raise PayError(
            "missing_argument", "The tool takes a currency. Set Fields(currency=...) to check it"
        )
    payee = _text(args, fields.payee)
    account = _text(args, fields.account) if fields.account else None
    reference = _text(args, fields.reference).strip() if fields.reference else None
    amount = _amount(args, fields, currency, places(currency, mandate.scale))
    part = args.get(fields.part) if fields.part else None
    key = [mandate.id, payee, reference, None if part is None else str(part)]
    if reference is None:
        key += [str(amount), currency, account]
    facts = {} if part is None else {"part": str(part)}
    # an empty argument says nothing, and frameworks differ on whether they send it
    if rest := {k: v for k, v in args.items() if k not in fields.names and v not in (None, "")}:
        facts["arguments"] = digest(json.dumps(rest, sort_keys=True, default=_same))[:16]
    return Intent(
        "pay_" + digest(key)[:32],
        mandate.agent,
        mandate.id,
        amount,
        currency,
        payee,
        account=account,
        rail=fields.rail,
        reference=reference,
        scale=mandate.scale,
        facts=facts,
    )


def _same(v: Any) -> Any:
    """A form of this argument that is the same in every process while its value is."""
    if callable(dump := getattr(v, "model_dump", None)):
        return dump()
    if is_dataclass(v) and not isinstance(v, type):
        return asdict(v)
    if isinstance(v, set | frozenset):
        return sorted(map(str, v))
    return type(v).__name__ if " at 0x" in (text := str(v)) else text


def read_text(content: Any) -> Any:
    """What a tool returned, from the text blocks most frameworks turn it into."""
    if isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict):
        content = content[0].get("text", content)
    try:
        return json.loads(content)
    except (TypeError, ValueError):
        return content


def words(name: str) -> list[str]:
    return [w.lower() for w in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", name)]


def sounds_like_paying(name: str) -> bool:
    said = words(name)
    return bool(PAYS & set(said)) and said[0] not in READS


def _text(args: Args, name: str) -> str:
    v = args.get(name)
    if isinstance(v, bool) or not isinstance(v, str | int) or not str(v).strip():
        raise PayError("missing_argument", f"The tool call needs a value for '{name}'")
    return str(v)


def _amount(args: Args, fields: Fields, currency: str, decimals: int) -> int:
    v, name = args.get(fields.amount), fields.amount
    if v is None:
        raise PayError("missing_argument", f"The tool call needs a value for '{name}'")
    wrong = PayError("bad_amount", f"'{name}' must be a whole number of minor units, above zero")
    if fields.unit == "major":
        wrong = PayError(
            "bad_amount",
            f"'{name}' must be above zero, in {currency} with at most {decimals} decimals",
        )
        if isinstance(v, bool) or not isinstance(v, int | float | str | Decimal):
            raise wrong
        try:
            d = Decimal(str(v))
        except (InvalidOperation, ValueError):
            raise wrong from None
        # bounded first: int() of 1e999999999 would fill the memory
        if not d.is_finite() or not 0 < d < MOST or len(d.as_tuple().digits) > 20:
            raise wrong
        minor = d.scaleb(decimals)
        if minor != minor.to_integral_value():
            raise wrong
        v = int(minor)
    if isinstance(v, bool) or not isinstance(v, int) or not 0 < v < MOST:
        raise wrong
    return v
