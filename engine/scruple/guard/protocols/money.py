"""Exact money for protocol adapters: no floats, one canonical integer scale.

Agent-payment formats carry amounts in different shapes: integer minor units (ACP
`max_amount`, AP2 / Verifiable Intent `payment_amount.amount`), decimal strings in major
units (KYAPay `amt`), integer strings in token atomic units (x402 `value`, USDC has 6
decimals) and, in some published AP2 examples, JSON decimals. The Guard compares
integers within one currency and does not care about their scale, so every adapter maps
amounts onto one canonical scale: integer **micro-units** of the currency's major unit
(`SCALE = 6`: USD 1.00 is 1_000_000, JPY 1 is 1_000_000). Every fiat currency with an
ISO 4217 exponent of at most 6 and USDC map exactly.

Rules (each one is a test in tests/guard_protocols/test_money.py):

- A Python `float` is never accepted as money (`MoneyError`), nor a `bool`. JSON text is
  parsed with `parse_float=Decimal` (`loads_strict`), so a JSON number with a fraction
  arrives as a `Decimal`, never as a binary float.
- Decimal strings match ``^(0|[1-9][0-9]*)(\\.[0-9]+)?$``: no sign, exponent, spaces,
  thousands separators, leading zeros, `NaN` or `Infinity`, at most 30 digits.
- An amount with more fractional digits than its currency allows is rejected (a fiat
  amount of USD 1.005 is malformed, not rounded).
- An amount finer than the canonical scale (an 18-decimal token) is only accepted with an
  explicit direction: payments round **up** and limits round **down** (`Rounding`), so a
  conversion can never let more through than the exact value would.
- Unknown currency codes are rejected: an adapter cannot silently compare a cap in one
  currency with a payment in a code it does not know.
"""

from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation, localcontext
from enum import Enum
from typing import Any

SCALE = 6
UNIT = 10**SCALE

# ISO 4217 minor-unit exponents (abridged: the currencies agent-payment programmes and
# our fixtures use). A code not listed here is refused, not guessed.
_EXP: dict[str, int] = {}
_TWO = (
    "USD",
    "EUR",
    "GBP",
    "CHF",
    "CAD",
    "AUD",
    "NZD",
    "SEK",
    "NOK",
    "DKK",
    "PLN",
    "CZK",
    "HUF",
    "RON",
    "BGN",
    "CNY",
    "HKD",
    "SGD",
    "INR",
    "BRL",
    "MXN",
    "ZAR",
    "TWD",
    "THB",
    "IDR",
    "MYR",
    "PHP",
    "ILS",
    "AED",
    "SAR",
    "TRY",
    "COP",
    "PEN",
    "ARS",
    "EGP",
    "NGN",
    "KES",
    "MAD",
    "QAR",
    "UAH",
)
_ZERO = (
    "JPY",
    "KRW",
    "VND",
    "CLP",
    "ISK",
    "XAF",
    "XOF",
    "UGX",
    "PYG",
    "RWF",
    "KMF",
    "GNF",
    "DJF",
    "VUV",
    "XPF",
    "BIF",
)
for _c in _TWO:
    _EXP[_c] = 2
for _c in _ZERO:
    _EXP[_c] = 0
for _c in ["BHD", "KWD", "OMR", "JOD", "TND", "IQD", "LYD"]:
    _EXP[_c] = 3

ISO_EXPONENTS: dict[str, int] = dict(_EXP)
_DEC = re.compile(r"^(0|[1-9][0-9]{0,29})(\.[0-9]{1,30})?$")
_INT = re.compile(r"^(0|[1-9][0-9]{0,77})$")


class MoneyError(ValueError):
    """An amount or currency that is malformed, ambiguous or not exactly representable."""


class Rounding(Enum):
    EXACT = "exact"  # refuse anything finer than the canonical scale
    PAYMENT = "payment"  # round up: a payment never looks smaller than it is
    LIMIT = "limit"  # round down: a limit never looks larger than it is


def pow10(n: int) -> int:
    """10**n as an int (n >= 0)."""
    return int(10**n)


def exponent(currency: str) -> int:
    """ISO 4217 exponent of a known, upper-case currency code."""
    if not isinstance(currency, str) or currency not in ISO_EXPONENTS:
        raise MoneyError(f"unknown or non-canonical currency code {currency!r}")
    return ISO_EXPONENTS[currency]


def normalise_currency(raw: object, *, lower_ok: bool = False) -> str:
    """An ISO 4217 code. ACP writes codes in lower case (`usd`); every other format in
    upper case. Mixed case, whitespace or unknown codes are refused."""
    if not isinstance(raw, str) or len(raw) != 3:
        raise MoneyError(f"currency must be a three-letter code, got {raw!r}")
    if raw.isupper():
        code = raw
    elif lower_ok and raw.islower():
        code = raw.upper()
    else:
        raise MoneyError(f"currency {raw!r} is not in the case this format requires")
    exponent(code)
    return code


def _reject_float(value: object, where: str) -> None:
    if isinstance(value, bool):
        raise MoneyError(f"{where}: a boolean is not an amount")
    if isinstance(value, float):
        raise MoneyError(f"{where}: binary floating point is never accepted as money")


def _scale_int(n: int, digits: int, rounding: Rounding, where: str) -> int:
    """`n` units of 10**-digits to canonical, in exact integer arithmetic (a uint256
    token amount has up to 78 digits, beyond any default Decimal precision)."""
    if digits <= SCALE:
        return n * pow10(SCALE - digits)
    q, r = divmod(n, pow10(digits - SCALE))
    if not r:
        return q
    if rounding is Rounding.EXACT:
        raise MoneyError(f"{where}: {n} is finer than the canonical scale")
    return q + 1 if rounding is Rounding.PAYMENT else q


def minor_to_canonical(minor: object, currency: str, where: str = "amount") -> int:
    """Integer minor units (ISO exponent) to canonical micro-units."""
    _reject_float(minor, where)
    if isinstance(minor, Decimal):
        if not minor.is_finite() or (minor and minor.adjusted() >= 30):
            raise MoneyError(f"{where}: {minor} is out of range")
        if minor != minor.to_integral_value():
            raise MoneyError(f"{where}: minor units must be an integer, got {minor}")
        minor = int(minor)
    if not isinstance(minor, int):
        raise MoneyError(f"{where}: minor units must be an integer, got {type(minor).__name__}")
    if minor < 0:
        raise MoneyError(f"{where}: negative amount {minor}")
    return minor * pow10(SCALE - exponent(currency))


def major_to_canonical(raw: object, currency: str, where: str = "amount") -> int:
    """A decimal amount in major units (string or Decimal from JSON) to canonical."""
    _reject_float(raw, where)
    if isinstance(raw, int):
        raw = str(raw)
    if isinstance(raw, Decimal):
        if not raw.is_finite() or raw < 0:
            raise MoneyError(f"{where}: {raw} is not a non-negative finite amount")
        if raw and not (raw.as_tuple().exponent >= -30 and raw.adjusted() < 30):  # type: ignore[operator]
            raise MoneyError(f"{where}: {raw} is out of range")
        d = raw
    elif isinstance(raw, str):
        if not _DEC.match(raw):
            raise MoneyError(f"{where}: {raw!r} is not a plain decimal amount")
        try:
            d = Decimal(raw)
        except InvalidOperation:  # pragma: no cover - the regex admits only valid text
            raise MoneyError(f"{where}: {raw!r} is not an amount") from None
    else:
        raise MoneyError(f"{where}: amount must be a decimal string, got {type(raw).__name__}")
    exp = exponent(currency)
    with localcontext() as ctx:
        ctx.prec = 120  # exact for every amount the regex admits (60 digits at most)
        scaled = d.scaleb(exp)
        if scaled != scaled.to_integral_value():
            raise MoneyError(f"{where}: {raw} has more decimals than {currency} allows ({exp})")
        return int(scaled) * pow10(SCALE - exp)


def atomic_to_canonical(
    raw: object, decimals: int, where: str = "value", rounding: Rounding = Rounding.EXACT
) -> int:
    """A token amount in atomic units (base-10 integer string) to canonical micro-units
    of the token's reference currency."""
    _reject_float(raw, where)
    if isinstance(raw, int):
        if raw < 0:
            raise MoneyError(f"{where}: negative amount")
        raw = str(raw)
    if not isinstance(raw, str) or not _INT.match(raw):
        raise MoneyError(f"{where}: {raw!r} is not a base-10 integer string")
    if not 0 <= decimals <= 36:
        raise MoneyError(f"{where}: unsupported token decimals {decimals}")
    return _scale_int(int(raw), decimals, rounding, where)


def canonical_to_minor(amount: int, currency: str, rounding: Rounding = Rounding.EXACT) -> int:
    """Canonical micro-units back to minor units (encoders use this)."""
    f = pow10(SCALE - exponent(currency))
    q, r = divmod(amount, f)
    if r and rounding is Rounding.EXACT:
        raise MoneyError(f"{amount} micro-units are not a whole number of {currency} minor units")
    return q + (1 if r and rounding is Rounding.PAYMENT else 0)


def canonical_to_major_str(amount: int, currency: str) -> str:
    """Canonical micro-units as a plain decimal string in major units (`"12.5"`)."""
    exp = exponent(currency)
    minor = canonical_to_minor(amount, currency)
    if exp == 0:
        return str(minor)
    whole, frac = divmod(minor, 10**exp)
    s = f"{whole}.{frac:0{exp}d}".rstrip("0").rstrip(".")
    return s or "0"


def canonical_to_atomic(amount: int, decimals: int) -> str:
    if decimals >= SCALE:
        return str(amount * pow10(decimals - SCALE))
    q, r = divmod(amount, pow10(SCALE - decimals))
    if r:
        raise MoneyError(f"{amount} micro-units are not whole atomic units at {decimals} decimals")
    return str(q)


def _no_constants(name: str) -> Any:
    raise MoneyError(f"JSON constant {name} is not allowed")


def loads_strict(text: str | bytes) -> Any:
    """JSON with numbers as `int` or `Decimal` (never `float`) and no NaN / Infinity."""
    return json.loads(text, parse_float=Decimal, parse_constant=_no_constants)


__all__ = [
    "ISO_EXPONENTS",
    "SCALE",
    "UNIT",
    "MoneyError",
    "Rounding",
    "atomic_to_canonical",
    "canonical_to_atomic",
    "canonical_to_major_str",
    "canonical_to_minor",
    "exponent",
    "loads_strict",
    "major_to_canonical",
    "minor_to_canonical",
    "normalise_currency",
    "pow10",
]
