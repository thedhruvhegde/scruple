"""After the payment: does what the bank shows match what was decided?"""

from __future__ import annotations

from collections.abc import Iterable

from .model import BankEntry, Difference
from .receipt import Receipt

DAY_MS = 86_400_000


def reconcile(
    receipts: Iterable[Receipt],
    entries: Iterable[BankEntry],
    *,
    now: int | None = None,
    wait_ms: int = 5 * DAY_MS,
) -> tuple[Difference, ...]:
    """Every difference, for one payment or for thousands. Money the receipts do not explain
    is `no_receipt`: somebody paid without asking. A charge or refund the bank does not show
    yet counts as missing `wait_ms` after the rail reported it; without `now`, at once."""
    raise NotImplementedError
