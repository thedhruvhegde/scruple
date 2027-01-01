"""The shadow guarantee: what cover for an agent's payments would cost and would have paid.

Everything here is a simulation. Nothing in this package offers, sells or promises cover.
`book`, `thresholds` and `experiments` need numpy, so import those modules by name."""

from __future__ import annotations

from .claims import Check, Claim, Entry
from .ledger import Reserve, ShadowLedger
from .model import DEFAULT_LOADS, DEFAULT_PRIORS, quote
from .types import (
    NOTICE,
    PERILS,
    SCALE,
    BookView,
    Count,
    Evidence,
    Loads,
    Peril,
    PerilPrice,
    Price,
    Prior,
    Quote,
    Reason,
    Simulated,
    Terms,
)
from .watch import Watch

__all__ = [
    "DEFAULT_LOADS", "DEFAULT_PRIORS", "NOTICE", "PERILS", "SCALE", "BookView", "Check",
    "Claim", "Count", "Entry", "Evidence", "Loads", "Peril", "PerilPrice", "Price", "Prior",
    "Quote", "Reason", "Reserve", "ShadowLedger", "Simulated", "Terms", "Watch", "quote",
]  # fmt: skip
