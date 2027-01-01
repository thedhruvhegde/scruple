"""Signed statements: what another party to a payment knows, signed with its own key.

A seller can sign what is in the cart, a bank who owns an account. The payer's `Trust` decides
what each key may settle. The source a statement gives for its own terms is ignored."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from .client import clock
from .model import Intent, Source, Term
from .receipt import Signer

SCHEMA = "scrumple.statement/1"
DAY_MS = 86_400_000


@dataclass(frozen=True, slots=True)
class Subject:
    """What the statement is about. It says nothing about any other payment."""

    kind: Literal["intent", "payee", "mandate"]
    id: str


@dataclass(frozen=True, slots=True)
class Statement:
    issuer: str  # thumbprint of the signing key
    subject: Subject
    terms: tuple[Term, ...]
    issued_at: int
    expires_at: int
    nonce: str
    signature: str = ""
    schema: str = SCHEMA

    def to_dict(self) -> dict[str, Any]:
        raise NotImplementedError

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Statement:
        """Strict: unknown fields, too many terms and oversized text raise `PayError`."""
        raise NotImplementedError


def sign(
    signer: Signer,
    subject: Subject,
    terms: Iterable[Term],
    *,
    now: int,
    ttl_ms: int = DAY_MS,
    nonce: str | None = None,
) -> Statement:
    raise NotImplementedError


@dataclass(frozen=True, slots=True)
class Speaker:
    """One key the payer listened to, the one source it speaks as, and about what. Empty
    `payees` or `mandates` means any, except that `principal` and `policy` must name the
    mandates."""

    public: str  # base64url Ed25519 public key
    source: Source
    facts: tuple[str, ...]
    payees: tuple[str, ...] = ()
    mandates: tuple[str, ...] = ()
    name: str = ""


@dataclass(frozen=True, slots=True)
class Trust:
    speakers: tuple[Speaker, ...] = ()

    def check(self, s: Statement, now: int) -> Speaker:
        """Raise `PayError` unless a listed key signed this and it is in date."""
        raise NotImplementedError

    def terms(self, statements: Iterable[Statement], intent: Intent, now: int) -> tuple[Term, ...]:
        """The terms that bear on this payment, each with the source the payer gave its key.
        Statements that fail `check` are left out, never raised: one bad one from a stranger
        must not stop a payment."""
        raise NotImplementedError


@dataclass
class Inbox:
    """Statements received so far, as a `Facts` source. A nonce is accepted once per key;
    the same statement again changes nothing."""

    trust: Trust
    now: Callable[[], int] = clock
    _seen: dict[tuple[str, str], Statement] = field(default_factory=dict, repr=False)

    def add(self, s: Statement) -> Speaker:
        raise NotImplementedError

    def terms(self, intent: Intent) -> tuple[Term, ...]:
        raise NotImplementedError
