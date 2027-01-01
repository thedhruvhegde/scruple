"""One canonical JSON form and its SHA-256, so any language can recompute a digest.

Objects become JSON with sorted keys, no spaces, UTF-8, and no floats. Fields that hold
their default None are left out, so adding an optional field later keeps old digests."""

from __future__ import annotations

import hashlib
import json
import re
import types
from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from functools import cache
from typing import Any, Literal, TypeVar, Union, get_args, get_origin, get_type_hints

from .model import PayError

T = TypeVar("T")
BIG = 2**53 - 1  # the largest whole number every JSON reader keeps exact
_DIGITS = re.compile(r"(?<![0-9A-Za-z])[2-6](?:[ -]?\d){12,18}(?![0-9A-Za-z])")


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
            raise bad("is missing a required field") from None
    if t is types.NoneType:
        if x is None:
            return None
    elif type(x) is t:
        if t is int and abs(x) > BIG:
            raise bad("is too large")
        return x
    raise bad("has the wrong type")


def card_number(x: Any) -> bool:
    """Whether any text inside holds what looks like a card number. We never accept one."""
    if isinstance(x, str):
        return len(x) > 12 and any(_luhn(re.sub(r"\D", "", m.group())) for m in _DIGITS.finditer(x))
    if isinstance(x, Mapping):
        return any(card_number(k) or card_number(v) for k, v in x.items())
    if isinstance(x, (list, tuple)):
        return any(card_number(v) for v in x)
    return is_dataclass(x) and any(card_number(getattr(x, f.name)) for f in fields(x))


def _luhn(digits: str) -> bool:
    odd, even = digits[-1::-2], digits[-2::-2]
    return (sum(map(int, odd)) + sum(sum(divmod(2 * int(d), 10)) for d in even)) % 10 == 0
