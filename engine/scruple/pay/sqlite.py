"""The store for one machine: one SQLite file, safe with several threads and processes."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from .model import Intent, Mandate, Term
from .receipt import Receipt
from .state import NONE, Approval, Spend


class SqliteStore:
    """Keeps every promise `MemoryStore` keeps, and keeps them after a crash."""

    def __init__(self, path: str | Path, tenant: str = "local") -> None:
        raise NotImplementedError

    def terms(
        self, mandate: Mandate, intent: Intent, now: int, *, owed: int | None = None
    ) -> tuple[Term, ...]:
        raise NotImplementedError

    def reserve(
        self,
        mandate: Mandate,
        intent: Intent,
        digest: str,
        now: int,
        *,
        owed: int | None = None,
        waived: frozenset[str] = NONE,
    ) -> Spend:
        raise NotImplementedError

    def commit(self, intent_id: str, amount_minor: int, at: int | None = None) -> Spend:
        raise NotImplementedError

    def refund(self, intent_id: str, total_minor: int) -> Spend:
        raise NotImplementedError

    def release(self, intent_id: str) -> Spend:
        raise NotImplementedError

    def get(self, intent_id: str) -> Spend | None:
        raise NotImplementedError

    def approve(self, approval: Approval) -> None:
        raise NotImplementedError

    def approval(self, intent_digest: str) -> Approval | None:
        raise NotImplementedError

    def append(self, make: Callable[[int, str], Receipt]) -> Receipt:
        raise NotImplementedError

    def receipts(self, intent_id: str | None = None) -> tuple[Receipt, ...]:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError
