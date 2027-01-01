"""Reading untrusted input: strict JSON, exact money, no card numbers, masked accounts.

Every reader goes through these, so a hostile message fails here with a `ConnectError` and
not with some other exception deeper in."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
from collections.abc import Mapping
from decimal import Decimal
from typing import Any

from .model import ConnectError

MAX_BYTES = 256 * 1024
MAX_DEPTH = 24
MAX_MINOR = 10**15  # ten trillion dollars: above this it is an attack or a unit mistake
_PLACES = {
    0: "BIF CLP DJF GNF ISK JPY KMF KRW PYG RWF UGX VND VUV XAF XOF XPF",
    2: "AED ARS AUD BGN BRL CAD CHF CNY COP CZK DKK EGP EUR GBP HKD HUF IDR ILS INR KES "
    "MAD MXN MYR NGN NOK NZD PEN PHP PLN QAR RON SAR SEK SGD THB TRY TWD UAH USD ZAR",
    3: "BHD IQD JOD KWD LYD OMR TND",
}
_EXPONENT = {code: n for n, codes in _PLACES.items() for code in codes.split()}
_MAJOR = re.compile(r"(0|[1-9][0-9]{0,17})(?:\.([0-9]{1,18}))?")
_DIGITS = re.compile(r"0|[1-9][0-9]{0,77}")
_CARD = re.compile(r"(?<![0-9A-Za-z])[0-9](?:[ -]?[0-9]){12,18}(?![0-9A-Za-z])")


def _pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ConnectError("duplicate_field", "The message gives the same field twice")
    return out


def _constant(_: str) -> Any:
    raise ConnectError("bad_json", "The message is not valid JSON")


def load(
    data: bytes | str | Mapping[str, Any],
    *,
    limit: int = MAX_BYTES,
    skip: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """One JSON object, or a refusal. Numbers with a fraction become `Decimal`. Refuses
    duplicate fields, deep nesting, broken text and card numbers. `skip` as in `screen`."""
    if isinstance(data, Mapping):
        obj: Any = dict(data)
    else:
        if len(data) > limit:
            raise ConnectError("too_large", f"The message is over {limit} bytes")
        try:
            text = data.decode("utf-8") if isinstance(data, bytes) else data
            obj = json.loads(text, object_pairs_hook=_pairs, parse_float=Decimal,
                             parse_constant=_constant)  # fmt: skip
        except (ValueError, ArithmeticError, RecursionError):
            raise ConnectError("bad_json", "The message is not valid JSON") from None
    if not isinstance(obj, dict):
        raise ConnectError("bad_json", "The message must be a JSON object")
    screen(obj, skip=skip)
    return obj


def screen(value: Any, *, skip: frozenset[str] = frozenset()) -> None:
    """Refuse card numbers, floats, deep nesting and text that is not valid Unicode, anywhere
    in `value`. `skip` names fields whose long numbers are amounts or file positions."""
    todo = [(value, 0)]
    while todo:
        v, depth = todo.pop()
        if depth > MAX_DEPTH:
            raise ConnectError("too_deep", "The message is nested too deeply")
        if isinstance(v, Mapping):
            for k, x in v.items():
                todo.append((k, depth + 1))
                if k not in skip:
                    todo.append((x, depth + 1))
        elif isinstance(v, (list, tuple)):
            todo.extend((x, depth + 1) for x in v)
        elif isinstance(v, float):
            raise ConnectError("float", "Money and numbers must not be floating point")
        elif isinstance(v, str):
            if any("\ud800" <= c <= "\udfff" for c in v):
                raise ConnectError("bad_text", "The message holds broken text")
            if has_card_number(v):
                raise ConnectError("card_number", "The message holds a card number",
                                   "Send a token or the last four digits")  # fmt: skip
        elif isinstance(v, int) and 2 * 10**12 <= v < 7 * 10**18 and has_card_number(str(v)):
            # times in milliseconds start with 1 and card numbers sent as JSON numbers do not
            raise ConnectError("card_number", "The message holds a card number",
                               "Send a token or the last four digits")  # fmt: skip


def has_card_number(text: str) -> bool:
    return any(_luhn(re.sub("[ -]", "", m.group())) for m in _CARD.finditer(text))


def _luhn(digits: str) -> bool:
    twice = (int(d) * 2 for d in digits[-2::-2])
    return (sum(map(int, digits[-1::-2])) + sum(n - 9 if n > 9 else n for n in twice)) % 10 == 0


def text(obj: Mapping[str, Any], key: str, *, limit: int = 512) -> str:
    """A required, non-empty string field."""
    v = obj.get(key)
    if not isinstance(v, str) or not v or len(v) > limit:
        raise ConnectError("bad_field", f"{key} must be text of 1 to {limit} characters")
    return v


def table(obj: Mapping[str, Any], key: str) -> dict[str, Any]:
    v = obj.get(key)
    if not isinstance(v, dict):
        raise ConnectError("bad_field", f"{key} must be an object")
    return v


def rows(obj: Mapping[str, Any], key: str, *, limit: int = 1000) -> list[dict[str, Any]]:
    """A required list of objects."""
    v = obj.get(key)
    if not isinstance(v, list) or len(v) > limit or not all(isinstance(x, dict) for x in v):
        raise ConnectError("bad_field", f"{key} must be a list of at most {limit} objects")
    return v


def currency(raw: object) -> str:
    """Three letters we know the decimal places of. Wire formats that use lower case are
    fine. An unknown code is refused, because its amounts could not be read safely."""
    code = raw.upper() if isinstance(raw, str) and len(raw) == 3 else ""
    if code not in _EXPONENT:
        raise ConnectError("currency", "The currency is missing or not one we can read")
    return code


def _bounded(n: int) -> int:
    if n > MAX_MINOR:
        raise ConnectError("amount", "The amount is too large to be real")
    return n


def minor(raw: object) -> int:
    """An amount already in minor units: a JSON integer, zero or more."""
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        raise ConnectError("amount", "The amount must be a whole number of minor units")
    return _bounded(raw)


def major(raw: object, code: str) -> int:
    """A decimal string such as "42.00" to minor units, exactly."""
    m = _MAJOR.fullmatch(raw) if isinstance(raw, str) else None
    if m is None:
        raise ConnectError("amount", "The amount must be written like 42.00")
    fraction = m.group(2) or ""
    return _exact(int(m.group(1) + fraction), len(fraction), code)


def atomic(raw: object, decimals: int, code: str) -> int:
    """A token amount in its smallest unit, as a digit string, to minor units, exactly.
    0.0012 USDC is not a whole number of cents, so it is refused and never rounded."""
    if not isinstance(raw, str) or not _DIGITS.fullmatch(raw):
        raise ConnectError("amount", "The token amount must be a string of digits")
    if not 0 <= decimals <= 36:
        raise ConnectError("amount", "The token's decimal places are out of range")
    return _exact(int(raw), decimals, code)


def _exact(n: int, places: int, code: str) -> int:
    shift = places - _EXPONENT[currency(code)]
    if shift <= 0:
        return _bounded(n * 10**-shift)
    whole, rest = divmod(n, 10**shift)
    if rest:
        raise ConnectError("inexact_amount", f"The amount is finer than {code} allows")
    return _bounded(whole)


def account_ref(raw: str, key: bytes) -> str:
    """A name for a bank account that is stable for one payer and does not reveal it. Keyed,
    because account numbers are short enough to guess from a plain hash."""
    if len(key) < 16:
        raise ConnectError("weak_key", "The account key must be at least 16 bytes")
    clean = re.sub(r"[\s-]", "", raw).upper()
    if not clean:
        raise ConnectError("bad_field", "The account is empty")
    tag = base64.b32encode(hmac.digest(key, clean.encode(), hashlib.sha256)[:15]).decode().lower()
    return f"ba_{tag}_{clean[-4:] if len(clean) > 6 else 'x'}"
