"""The types between the parts of `scruple.net`. Change one only with a note in the design.

Storage is one append-only table of versioned documents, plus the few things that need their
own shape: spends, receipts, single-use keys and public signing keys. `service.py` is written
against `Db` and `Tx`; `store.py` implements them."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any, Literal, Protocol

from scruple.pay import Receipt, Spend, Store

Body = Mapping[str, Any]
RecordKind = Literal["payee", "order", "invoice", "receipt_of_goods", "contract", "credit"]
Kind = Literal[
    RecordKind,
    "mandate",
    "trust",
    "statement",
    "authorization",
    "hold",
    "bank_entry",
    "difference",
    "event",
    "cursor",
    "link",  # a name that leads to other documents: an account, a rail's reference
    "approval",  # written by `Tx.approve`, a version for every yes
]

EVENTS = (
    "authorization.approved",
    "authorization.held",
    "authorization.stopped",
    "hold.resolved",
    "outcome.recorded",
    "difference.found",
    "mandate.revoked",
)


@dataclass(frozen=True, slots=True)
class Caller:
    """Who is asking. Built from the credential, never from a request body."""

    tenant: str
    subject: str


@dataclass(frozen=True, slots=True)
class Doc:
    """One version of one document. `seq` counts every write of the tenant."""

    kind: Kind
    id: str
    version: int
    seq: int
    body: Body
    at: int
    by: str
    state: str = ""  # open, approved, revoked: what lists filter on
    ref: str = ""  # the one other thing this document is looked up by


@dataclass(frozen=True, slots=True)
class PublicKey:
    kid: str
    public: str
    added_at: int
    retired_at: int | None = None  # it signed nothing after this; its receipts still verify


class Tx(Store, Protocol):
    """One tenant's data inside one transaction. Includes every method of `pay.Store`,
    the receipt chain among them: `append(make)` and `receipts(intent_id)`.
    In a write, no other write for the same tenant runs until this one ends. `append` refuses
    a receipt that does not carry the seq, prev and tenant of this chain."""

    tenant: str

    def put(
        self, kind: Kind, id: str, body: Body, *, at: int, by: str, state: str = "", ref: str = ""
    ) -> Doc:
        """Add the next version. Earlier versions stay."""
        ...

    def doc(self, kind: Kind, id: str) -> Doc | None:
        """The latest version."""
        ...

    def docs(
        self,
        kind: Kind,
        *,
        state: str | None = None,
        ref: str | None = None,
        after: int = 0,
        limit: int = 100,
    ) -> list[Doc]:
        """Latest versions with `seq > after`, oldest first. A document whose latest version
        does not match is left out, even if an earlier one did."""
        ...

    def once(self, purpose: str, key: str, value: str, at: int) -> str:
        """Store `value` under (purpose, key) if nothing is there. Returns what is stored,
        so a caller that gets its own value back was first, or is repeating itself."""
        ...

    def receipt(self, digest: str) -> Receipt | None: ...

    def receipt_count(self) -> int: ...

    def unnamed(self, payee: str) -> tuple[Spend, ...]: ...

    def receipt_digests(self, start: int, limit: int = 10_000) -> Sequence[str]:
        """Receipt digests in seq order from `start`: the leaves of the log."""
        ...


class Db(Protocol):
    def begin(self, tenant: str, *, write: bool = True) -> AbstractContextManager[Tx]:
        """One transaction. Commits at the end of the block, and undoes everything if it
        raises. Waiting too long for the tenant raises `PayError("busy")`."""
        ...

    def tenants(self) -> list[str]: ...

    def keys(self) -> list[PublicKey]:
        """Oldest first."""
        ...

    def add_key(self, kid: str, public: str, at: int) -> None:
        """Does nothing if the key is known."""
        ...

    def retire_key(self, kid: str, at: int) -> None: ...

    def close(self) -> None: ...
