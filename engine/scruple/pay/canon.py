"""One canonical JSON form and its SHA-256, so any language can recompute a digest.

Objects become JSON with sorted keys, no spaces, UTF-8, and no floats. Fields that hold
their default None are left out, so adding an optional field later keeps old digests."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from dataclasses import fields, is_dataclass
from typing import Any


def plain(x: Any) -> Any:
    if is_dataclass(x) and not isinstance(x, type):
        return {f.name: plain(v) for f in fields(x) if (v := getattr(x, f.name)) is not None}
    if isinstance(x, Mapping):
        return {str(k): plain(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [plain(v) for v in x]
    if isinstance(x, (set, frozenset)):
        return sorted(plain(v) for v in x)
    if isinstance(x, float):
        raise TypeError("floats have no canonical form here; use integer minor units")
    if x is None or isinstance(x, (str, int, bool)):
        return x
    raise TypeError(f"no canonical form for {type(x).__name__}")


def canonical(x: Any) -> bytes:
    return json.dumps(
        plain(x), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode()


def digest(x: Any) -> str:
    return hashlib.sha256(canonical(x)).hexdigest()
