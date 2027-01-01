"""One canonical JSON form and its SHA-256, so any language can recompute a digest.

Objects become JSON with sorted keys, no spaces, UTF-8, and no floats. Fields that hold
their default None are left out, so adding an optional field later keeps old digests."""

from __future__ import annotations

import hashlib
import json
import re
import types
import unicodedata
from collections.abc import Mapping
from dataclasses import MISSING, fields, is_dataclass
from functools import cache
from typing import Any, Literal, TypeVar, Union, get_args, get_origin, get_type_hints

from .model import PayError

T = TypeVar("T")
BIG = 2**53 - 1  # the largest whole number every JSON reader keeps exact
_RUN = re.compile(r"(?<!\d)\d(?:[ -]?\d){12,}(?!\d)", re.ASCII)
_HIDDEN = re.compile("[\u00ad\u200b-\u200f\u2060\ufeff]")
_DATE = re.compile(r"(?<![0-9-])(?:19|20)[0-9]{2}-[01][0-9]-[0-3][0-9](?![0-9-])")
# other marks between groups of four, as cards are printed; dates have shorter groups
_GAP = re.compile(r"(?<=\d{4})[\s./\u2010-\u2015\u2212-]{1,3}(?=\d{3})")

_names = cache(lambda cls: tuple(f.name for f in fields(cls)) if is_dataclass(cls) else None)
_SCALAR = frozenset({str, int, bool, types.NoneType})


def plain(x: Any) -> Any:
    t = type(x)
    if t in _SCALAR:
        return x
    if (names := _names(t)) is not None:  # type: ignore[arg-type]
        return {n: v if type(v) in _SCALAR else plain(v)
                for n in names if (v := getattr(x, n)) is not None}  # fmt: skip
    if isinstance(x, (list, tuple)):
        return [v if type(v) in _SCALAR else plain(v) for v in x]
    if isinstance(x, Mapping):
        return {str(k): v if type(v) in _SCALAR else plain(v) for k, v in x.items()}
    if isinstance(x, (set, frozenset)):
        return sorted(plain(v) for v in x)
    if isinstance(x, float):
        raise TypeError("floats have no canonical form here; use integer minor units")
    if isinstance(x, (str, int)):
        return x
    raise TypeError(f"no canonical form for {t.__name__}")


_json = json.JSONEncoder(sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def encode(p: Any) -> bytes:
    """The bytes of something `plain` has already been through."""
    return _json.encode(p).encode()


def canonical(x: Any) -> bytes:
    return encode(plain(x))


def digest(x: Any) -> str:
    return hashlib.sha256(canonical(x)).hexdigest()


_hints = cache(get_type_hints)


def parse(cls: type[T], data: Any) -> T:  # noqa: UP047  (runs on Python 3.11 too)
    """The way back from `plain`, for input from outside: unknown fields, wrong types and
    numbers too big for JSON are refused with a `PayError` that names the field."""
    out: T = _read(cls, data, cls.__name__.lower())
    return out


def _read(t: Any, x: Any, at: str) -> Any:
    def bad(why: str) -> PayError:
        return PayError("bad_input", f"{at} {why}")

    if t is Any:
        return x
    origin, args = get_origin(t), get_args(t)
    if origin is Literal:
        if isinstance(x, str) and x in args:
            return x
        raise bad("must be one of " + ", ".join(map(str, args)))
    if origin in (Union, types.UnionType):
        for a in args:
            try:
                return _read(a, x, at)
            except PayError as e:
                if is_dataclass(a):
                    raise e
        raise bad("has the wrong type")
    if origin is tuple:
        if not isinstance(x, (list, tuple)):
            raise bad("must be a list")
        return tuple(_read(args[0], v, f"{at}[{n}]") for n, v in enumerate(x))
    if origin is Mapping:
        if not isinstance(x, Mapping) or not all(isinstance(k, str) for k in x):
            raise bad("must be an object")
        return {k: _read(args[1], v, f"{at}.{k}") for k, v in x.items()}
    if is_dataclass(t):
        if not isinstance(x, Mapping):
            raise bad("must be an object")
        hints = _hints(t)  # type: ignore[arg-type]
        if extra := [str(k) for k in x if k not in hints]:
            raise bad(f"has unknown fields: {', '.join(sorted(extra)[:5])}")
        given = {k: _read(hints[k], v, f"{at}.{k}") for k, v in x.items()}
        try:
            return t(**given)  # type: ignore[operator]
        except TypeError:
            need = [f.name for f in fields(t) if f.name not in given
                    and f.default is MISSING and f.default_factory is MISSING]  # fmt: skip
            raise bad(f"is missing a required field: {', '.join(need)}") from None
    if t is types.NoneType:
        if x is None:
            return None
    elif type(x) is t:
        if t is int and abs(x) > BIG:
            raise bad("is too large")
        return x
    raise bad("has the wrong type")


def card_number(x: Any) -> bool:
    """Whether anything inside looks like a card number. We never accept one. This catches
    accidents: someone who wants to hide a number, in words for example, can."""
    if isinstance(x, str):
        return len(x) > 12 and sum(map(str.isdigit, x)) > 12 and _card_in(x)
    if x is None:
        return False
    if isinstance(x, int):  # times in milliseconds are smaller
        return 4 * 10**12 <= x < 7 * 10**18 and _card(str(x))
    if isinstance(x, Mapping):
        return any(card_number(k) or card_number(v) for k, v in x.items())
    if isinstance(x, (list, tuple)):
        return any(card_number(v) for v in x)
    return any(card_number(getattr(x, n)) for n in _names(type(x)) or ())  # type: ignore[arg-type]


def _card_in(text: str) -> bool:
    """Tries every stretch of neighbouring groups, so "invoice 7 4242 4242 4242 4242 12/27" is
    caught. Digits inside an id that mixes them with letters, or in an IBAN, are left alone."""
    if not text.isascii():
        text = _HIDDEN.sub("", unicodedata.normalize("NFKC", text))
    text = _GAP.sub(" ", _DATE.sub(";", text))
    for run in _RUN.finditer(text):
        before = re.split("[^0-9A-Za-z]", text[max(run.start() - 64, 0) : run.start()])[-1]
        after = re.split("[^0-9A-Za-z]", text[run.end() : run.end() + 64])[0]
        if re.search("[0-9]", before + after) or _iban(before + run.group() + after):
            continue
        groups = re.split("[ -]", run.group())
        for i in range(len(groups)):
            digits = ""
            for group in groups[i:]:
                digits += group
                if len(digits) > 19:
                    break
                if _card(digits):
                    return True
    return False


def _card(digits: str) -> bool:
    if not 13 <= len(digits) <= 19 or digits[0] not in "23456":
        return False
    odd, even = digits[-1::-2], digits[-2::-2]
    return (sum(map(int, odd)) + sum(sum(divmod(2 * int(d), 10)) for d in even)) % 10 == 0


def _iban(text: str) -> bool:
    n = re.sub("[ -]", "", text)
    return bool(re.fullmatch("[A-Z]{2}[0-9]{2}[A-Z0-9]{11,30}", n)) and (
        int("".join(str(int(c, 36)) for c in n[4:] + n[:4])) % 97 == 1
    )
