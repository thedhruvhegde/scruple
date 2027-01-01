"""Signed statements: what another party to a payment knows, signed with its own key.

A seller can sign what is in the cart, a bank who owns an account. The payer's `Trust` decides
what each key may settle. The source a statement gives for its own terms is ignored."""

from __future__ import annotations

import re
import secrets
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from .canon import canonical, card_number, parse, plain
from .client import clock
from .decide import OWNER
from .model import Intent, PayError, Source, Term
from .receipt import Signer, thumbprint, verify

SCHEMA = "scrumple.statement/1"
DAY_MS = 86_400_000
MAX_LIFE_MS = 400 * DAY_MS
MAX_TERMS, MAX_BYTES, MAX_TEXT = 100, 32_768, 500
SKEW_MS = 30_000  # another party's clock may run this far ahead of ours


@dataclass(frozen=True, slots=True)
class Subject:
    """What the statement is about. It says nothing about any other payment."""

    kind: Literal["intent", "payee", "mandate"]
    id: str


@dataclass(frozen=True, slots=True)
class Statement:
    """Build one with `sign`, and read one you were sent with `from_dict`."""

    issuer: str  # thumbprint of the signing key
    subject: Subject
    terms: tuple[Term, ...]
    issued_at: int
    expires_at: int
    nonce: str
    signature: str = ""
    schema: str = SCHEMA
    audience: str | None = None  # the payer it is for, by the name they gave the signer

    @property
    def body(self) -> dict[str, Any]:
        """What the signature covers."""
        body: dict[str, Any] = plain(self)
        del body["signature"]
        return body

    def to_dict(self) -> dict[str, Any]:
        return {**self.body, "signature": self.signature}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> Statement:
        """Strict: unknown fields, too many terms and oversized text raise `PayError`."""
        return _sound(parse(cls, data))


def _sound(s: Statement) -> Statement:
    def bad(why: str) -> PayError:
        return PayError("bad_input", f"The statement {why}")

    if s.schema != SCHEMA:
        raise bad(f"is not a {SCHEMA}")
    if not 1 <= len(s.terms) <= MAX_TERMS:
        raise bad(f"needs 1 to {MAX_TERMS} terms")
    if not re.fullmatch(r"[\w-]{1,100}", s.nonce, re.ASCII):
        raise bad("needs a nonce of 1 to 100 letters, digits, - or _")
    if any(len(t.text) > MAX_TEXT or not t.text.isprintable() for t in s.terms):
        raise bad(f"has a text over {MAX_TEXT} characters or with control characters")
    try:
        size = len(canonical(s))
    except ValueError:
        raise bad("holds text that is not valid Unicode") from None
    if size > MAX_BYTES:
        raise bad(f"is over {MAX_BYTES // 1024} KB")
    if card_number((s.subject, s.terms)):
        raise PayError("card_number", "Never send a card number; use the rail's reference")
    return s


def sign(
    signer: Signer,
    subject: Subject,
    terms: Iterable[Term],
    *,
    now: int,
    audience: str | None = None,
    ttl_ms: int = DAY_MS,
    nonce: str | None = None,
) -> Statement:
    """Always name the `audience`, the payer you say this to. Payment and payee ids are each
    payer's own, so without it your word to one payer could be replayed to another, about
    somebody else. To correct a statement, sign a new one about the same subject: the later
    word of one key on one fact replaces its earlier word."""
    if not 0 < ttl_ms <= MAX_LIFE_MS:
        raise PayError("too_long", "A statement may last up to 400 days")
    s = Statement(signer.kid, subject, tuple(terms), now, now + ttl_ms,
                  nonce or secrets.token_hex(16), audience=audience)  # fmt: skip
    return replace(_sound(s), signature=signer.sign(s.body).signature)


@dataclass(frozen=True, slots=True)
class Speaker:
    """One key the payer listens to, the one source it speaks as, and about what. Empty
    `payees` or `mandates` means any, except that `principal` and `policy` must name the
    mandates.

    The source decides how much its word counts (`AUTHORITY`): as `payee` a seller is heard
    and settles nothing. To let a seller's checkout settle the amount, list its key as a
    `record` for `amount`, and for that payee only. To let a bank settle who owns an account,
    list it as a `record` for `account`."""

    public: str  # base64url Ed25519 public key
    source: Source
    facts: tuple[str, ...]
    payees: tuple[str, ...] = ()
    mandates: tuple[str, ...] = ()
    name: str = ""


@dataclass(frozen=True, slots=True)
class Trust:
    """Every key a payer listens to. Each key has one entry and so one source. `audience` is
    the payer's own name: a statement signed for anyone else, or for nobody, is refused. Payee
    and payment ids are each payer's own, so always set it (`Inbox` insists)."""

    speakers: tuple[Speaker, ...] = ()
    audience: str | None = None

    def __post_init__(self) -> None:
        if len({s.public for s in self.speakers}) != len(self.speakers):
            raise PayError("bad_trust", "A key is listed twice; each key speaks as one source")
        for s in self.speakers:
            who = s.name or s.public[:60]
            if not re.fullmatch(r"[A-Za-z0-9_-]{43}", s.public):
                raise PayError("bad_trust", f"The key of {who} is not an Ed25519 public key")
            if s.source in OWNER and not s.mandates:
                raise PayError("bad_trust", f"Name the mandates {who} may speak for as {s.source}")

    def check(self, s: Statement, now: int) -> Speaker:
        """Raise `PayError` unless a listed key signed this and it is in date."""
        speaker = next((x for x in self.speakers if thumbprint(x.public) == s.issuer), None)
        if speaker is None:
            raise PayError("untrusted", "This key is not on the trust list")
        signed = {"body": s.body, "kid": s.issuer, "signature": s.signature}
        if not verify(signed, speaker.public):
            raise PayError("bad_signature", "The signature does not fit this statement")
        if s.audience != self.audience:
            raise PayError("wrong_audience", "The statement was not signed for this payer")
        if s.issued_at > now + SKEW_MS:
            raise PayError("not_yet_valid", "The statement is dated in the future")
        if s.expires_at - s.issued_at > MAX_LIFE_MS:
            raise PayError("too_long", "A statement may last up to 400 days")
        if now >= s.expires_at:  # last, because `terms` still learns from one that has expired
            raise PayError("expired", "The statement has expired; ask for a new one")
        return speaker

    def terms(self, statements: Iterable[Statement], intent: Intent, now: int) -> tuple[Term, ...]:
        """The terms that bear on this payment, each with the source the payer gave its key.
        Statements that fail `check` are left out, never raised: one bad one from a stranger
        must not stop a payment. Of two words from one key on one fact, the later counts, and
        once it has expired neither does: the earlier one was wrong."""
        about = {"intent": intent.id, "payee": intent.payee, "mandate": intent.mandate}
        heard: list[tuple[Speaker, Statement]] = []
        latest: dict[tuple[str, Subject, str], int] = {}
        for s in statements:
            if about[s.subject.kind] != s.subject.id:
                continue
            try:
                live, who = True, self.check(s, now)
            except PayError as e:
                if e.code != "expired":
                    continue
                live, who = False, self.check(s, s.issued_at)
            if (who.payees and intent.payee not in who.payees) or (
                who.mandates and intent.mandate not in who.mandates
            ):
                continue
            if live:
                heard.append((who, s))
            for t in s.terms:
                key = (s.issuer, s.subject, t.about)
                latest[key] = max(latest.get(key, 0), s.issued_at)
        return tuple(
            _spoken(t, who, s)
            for who, s in heard
            for t in s.terms
            if t.about in who.facts and latest[s.issuer, s.subject, t.about] == s.issued_at
        )


def _spoken(t: Term, who: Speaker, s: Statement) -> Term:
    """Their words, marked as theirs: a person or an agent reads `text`."""
    name = who.name or s.issuer[:12]
    return replace(t, source=who.source, ref=f"statement {s.nonce} by {name}",
                   text=f"This is not what {name} signed: {t.text}" if t.text else "")  # fmt: skip


@dataclass
class Inbox:
    """Statements received so far, as a `Facts` source. A nonce is accepted once per key;
    the same statement again changes nothing. Each is kept past its end, until no earlier one
    that it corrected could still be in date.

    It is all in memory. After a restart, add every statement you have again: an old one on
    its own would count although it was corrected."""

    trust: Trust
    now: Callable[[], int] = clock
    _seen: dict[tuple[str, str], Statement] = field(default_factory=dict, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def __post_init__(self) -> None:
        if not self.trust.audience:
            raise PayError("bad_trust", "Say who the statements are for: Trust(..., audience=...)")

    def add(self, s: Statement) -> Speaker:
        now = self.now()
        speaker = self.trust.check(s, now)
        with self._lock:
            kept = self._seen.items()
            self._seen = {k: x for k, x in kept if now < x.issued_at + MAX_LIFE_MS}
            if self._seen.setdefault((s.issuer, s.nonce), s).body != s.body:
                raise PayError("nonce_reused", "This key used this nonce for another statement")
        return speaker

    def terms(self, intent: Intent) -> tuple[Term, ...]:
        with self._lock:
            kept = list(self._seen.values())
        return self.trust.terms(kept, intent, self.now())
