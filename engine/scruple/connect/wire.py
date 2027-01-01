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
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from .model import ConnectError, rescale

MAX_BYTES = 256 * 1024
MAX_DEPTH = 24
_PLACES = {
    0: "BIF CLP DJF GNF ISK JPY KMF KRW PYG RWF UGX VND VUV XAF XOF XPF",
    2: "AED ARS AUD BGN BRL CAD CHF CNY COP CZK DKK EGP EUR GBP HKD HUF IDR ILS INR KES "
    "MAD MXN MYR NGN NOK NZD PEN PHP PLN QAR RON SAR SEK SGD THB TRY TWD UAH USD ZAR",
    3: "BHD IQD JOD KWD LYD OMR TND",
}
_EXPONENT = {code: n for n, codes in _PLACES.items() for code in codes.split()}
_MAJOR = re.compile(r"(0|[1-9][0-9]{0,17})(?:\.([0-9]{1,18}))?")
_DIGITS = re.compile(r"0|[1-9][0-9]{0,77}")
_TIME = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,9})?(Z|[+-][0-9]{2}:[0-9]{2})"
)
_URL = re.compile(r"https://([a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?)(?:[/?#].*)?", re.I | re.S)
_DIGIT_RUN = re.compile(r"(?<![0-9A-Za-z])[0-9](?:[ -]?[0-9]){12,}(?![0-9A-Za-z])")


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
    in `value`. `skip` names fields that may hold a long number which is not a card, such as
    an amount or a file position. Everything else about them is still checked."""
    todo = [(value, 0, False)]
    while todo:
        v, depth, long_number = todo.pop()
        if depth > MAX_DEPTH:
            raise ConnectError("too_deep", "The message is nested too deeply")
        if isinstance(v, Mapping):
            for k, x in v.items():
                todo += (k, depth + 1, False), (x, depth + 1, k in skip)
        elif isinstance(v, (list, tuple)):
            todo.extend((x, depth + 1, False) for x in v)
        elif isinstance(v, float):
            raise ConnectError("float", "Money and numbers must not be floating point")
        elif isinstance(v, str):
            if any("\ud800" <= c <= "\udfff" for c in v):
                raise ConnectError("bad_text", "The message holds broken text")
            if not long_number and has_card_number(v):
                raise ConnectError("card_number", "The message holds a card number",
                                   "Send a token or the last four digits")  # fmt: skip
        elif (isinstance(v, int) and not long_number and 2 * 10**12 <= v < 7 * 10**18
              and has_card_number(str(v))):  # fmt: skip
            # times in milliseconds start with 1 and card numbers sent as JSON numbers do not
            raise ConnectError("card_number", "The message holds a card number",
                               "Send a token or the last four digits")  # fmt: skip


def has_card_number(text: str) -> bool:
    """Looks at every stretch of neighbouring groups, so "invoice 7 4242 4242 4242 4242" is
    caught too. Like the core, only numbers that start with 2 to 6, as payment cards do."""
    for run in _DIGIT_RUN.finditer(text):
        groups = re.split("[ -]", run.group())
        for i, first in enumerate(groups):
            digits = ""
            for group in groups[i:] if first[0] in "23456" else ():
                digits += group
                if len(digits) > 19:
                    break
                if len(digits) > 12 and _luhn(digits):
                    return True
    return False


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


def instant(raw: object) -> int:
    """An RFC 3339 time with its offset, to milliseconds since 1970."""
    try:
        if isinstance(raw, str) and _TIME.fullmatch(raw):
            since = datetime.fromisoformat(raw) - datetime(1970, 1, 1, tzinfo=UTC)
            return since // timedelta(milliseconds=1)
    except ValueError:
        pass
    raise ConnectError("bad_time", "The time must be written like 2027-01-01T09:00:00Z")


def in_time(now: int, *, until: int, since: int = 0) -> None:
    if not since <= now < until:
        raise ConnectError("expired", "The message has expired or is not valid yet",
                           "Ask the other side for a new one")  # fmt: skip


def host(url: str) -> str:
    """The seller's host from an https address. Strict, because a lenient reader and the
    agent's client could disagree about who `https://shop.example\\@other` belongs to."""
    m = _URL.fullmatch(url)
    if m is None:
        raise ConnectError("bad_url", "The seller's address must be a plain https address")
    return m.group(1).lower()


def unbase64(raw: str, *, url_safe: bool = False) -> bytes:
    """Base64 as the payment headers carry it. `url_safe` is the kind without padding."""
    if len(raw) > MAX_BYTES:
        raise ConnectError("too_large", f"The message is over {MAX_BYTES} bytes")
    try:
        if url_safe:
            return base64.b64decode(raw + "=" * (-len(raw) % 4), altchars=b"-_", validate=True)
        return base64.b64decode(raw, validate=True)
    except ValueError:
        raise ConnectError("bad_base64", "The header is not valid base64") from None


def currency(raw: object) -> str:
    """Three letters we know the decimal places of. Wire formats that use lower case are
    fine. An unknown code is refused, because its amounts could not be read safely."""
    code = raw.upper() if isinstance(raw, str) and len(raw) == 3 else ""
    if code not in _EXPONENT:
        raise ConnectError("currency", "The currency is missing or not one we can read")
    return code


def minor(raw: object) -> int:
    """An amount already in minor units: a JSON integer, zero or more."""
    if isinstance(raw, bool) or not isinstance(raw, int) or raw < 0:
        raise ConnectError("amount", "The amount must be a whole number of minor units")
    return rescale(raw, 0, 0)


def major(raw: object, code: str) -> int:
    """A decimal string such as "42.00" to minor units, exactly."""
    m = _MAJOR.fullmatch(raw) if isinstance(raw, str) else None
    if m is None:
        raise ConnectError("amount", "The amount must be written like 42.00")
    fraction = m.group(2) or ""
    return rescale(int(m.group(1) + fraction), len(fraction), _EXPONENT[currency(code)])


def atomic(raw: object, decimals: int, code: str) -> int:
    """A token amount in its smallest unit, as a digit string, to minor units, exactly.
    0.0012 USDC is not a whole number of cents, so it is refused and never rounded."""
    if not 0 <= decimals <= 36:
        raise ConnectError("amount", "The token's decimal places are out of range")
    return rescale(digits(raw), decimals, _EXPONENT[currency(code)])


def digits(raw: object) -> int:
    """A whole number sent as a string, as token amounts are."""
    if not isinstance(raw, str) or not _DIGITS.fullmatch(raw):
        raise ConnectError("amount", "The amount must be a string of digits")
    return int(raw)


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
