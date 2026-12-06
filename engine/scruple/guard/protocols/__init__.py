"""Agent-payment protocol adapters for Scrumple Guard (docs/guard/PROTOCOLS.md).

Six formats are parsed, verified and normalised onto the Guard's mandate model:

| name        | format                                                            |
|-------------|-------------------------------------------------------------------|
| ap2         | Google AP2 v0.2 open / closed mandates (SD-JWT, FIDO payments)     |
| mastercard  | Mastercard Agent Pay: Verifiable Intent v0.1 chains + Agentic Token |
| visa        | Visa Intelligent Commerce + Trusted Agent Protocol (RFC 9421)      |
| acp         | Agentic Commerce Protocol 2026-04-17 delegated payment             |
| x402        | Coinbase x402 v1 / v2, exact scheme, EIP-3009 on EVM               |
| kyapay      | Skyfire KYAPay pay+jwt tokens (IETF draft -04)                     |

`get_adapter(name)` returns an adapter; `ENCODERS[name](intent)` builds a valid object
for a protocol-neutral `Intent` (test vectors, the certification arena, benchmarks).
This is independent conformance and adversarial testing against public specifications,
not a certification by any network, scheme or standards body.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from scruple.guard.protocols.acp import AcpAdapter
from scruple.guard.protocols.ap2 import Ap2Adapter
from scruple.guard.protocols.base import (
    PROTOCOL_RULES,
    REASON_CLASS,
    Normalised,
    ProtocolAdapter,
    ProtocolError,
    ProtocolInfo,
    VerifyContext,
)
from scruple.guard.protocols.kyapay import KyaPayAdapter
from scruple.guard.protocols.mastercard import MastercardAdapter
from scruple.guard.protocols.visa import VisaAdapter
from scruple.guard.protocols.x402 import X402Adapter

ADAPTERS: dict[str, ProtocolAdapter] = {
    a.info.name: a
    for a in (
        Ap2Adapter(),
        MastercardAdapter(),
        VisaAdapter(),
        AcpAdapter(),
        X402Adapter(),
        KyaPayAdapter(),
    )
}
NAMES = tuple(ADAPTERS)


def get_adapter(name: str) -> ProtocolAdapter:
    try:
        return ADAPTERS[name]
    except KeyError:
        raise ValueError(f"unknown protocol {name!r}; choose from {', '.join(NAMES)}") from None


def _encoders() -> dict[str, Callable[..., dict[str, Any]]]:
    from scruple.guard.protocols import acp, ap2, kyapay, mastercard, visa, x402

    return {
        "ap2": ap2.encode,
        "mastercard": mastercard.encode,
        "visa": visa.encode,
        "acp": acp.encode,
        "x402": x402.encode,
        "kyapay": kyapay.encode,
    }


ENCODERS = _encoders()

__all__ = [
    "ADAPTERS",
    "ENCODERS",
    "NAMES",
    "PROTOCOL_RULES",
    "REASON_CLASS",
    "Normalised",
    "ProtocolAdapter",
    "ProtocolError",
    "ProtocolInfo",
    "VerifyContext",
    "get_adapter",
]
