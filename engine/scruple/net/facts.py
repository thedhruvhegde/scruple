"""What a tenant's own records and its partners' signed statements say about one payment.

Only what bears on the payment is read, by index, so the time does not grow with history."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from typing import Any

from scruple.pay import (
    BankEntry,
    Book,
    Credit,
    Goods,
    Intent,
    Invoice,
    Order,
    Paid,
    Payee,
    PayError,
    Speaker,
    Statement,
    Term,
    Trust,
    digest,
    parse,
    plain,
)
from scruple.pay.receipt import mask
from scruple.pay.state import reference_key

from .model import Body, Doc, Kind, RecordKind, Tx


@dataclass(frozen=True, slots=True)
class Contract:
    """Agreed limits on what one payee may be paid, as `Term`s: a price, a quantity, an end
    date as `made_at at_most ...`. Each speaks as a record, whatever source it names."""

    id: str
    payee: str
    terms: tuple[Term, ...]


RECORDS: Mapping[RecordKind, type[Any]] = {
    "payee": Payee, "order": Order, "invoice": Invoice, "receipt_of_goods": Goods,
    "credit": Credit, "contract": Contract,
}  # fmt: skip


def every(tx: Tx, kind: Kind, *, state: str | None = None, ref: str | None = None) -> Iterator[Doc]:
    after = 0
    while page := tx.docs(kind, state=state, ref=ref, after=after):
        yield from page
        after = page[-1].seq


def linked(tx: Tx, name: str) -> list[str]:
    return [d.body["to"] for d in every(tx, "link", ref=name, state="on")]


def linked_one(tx: Tx, name: str, to: str) -> Doc | None:
    d = tx.doc("link", digest([name, to]))
    return d if d and d.state == "on" else None


def link(tx: Tx, name: str, to: str, at: int, *, on: bool = True, latest: bool = False) -> None:
    """Let `linked(name)` find the document `to`, or no longer. `latest` also moves its date."""
    id, state = digest([name, to]), "on" if on else "off"
    old = tx.doc("link", id)
    if (old.state if old else "off") != state or (latest and old is not None and old.at < at):
        tx.put("link", id, {"to": to}, at=at, by="service", state=state, ref=name)


def unexplained(e: BankEntry) -> str:
    """What a bank line that matches no payment is filed under, so that `Records` finds it."""
    return f"ref:{reference_key(e.reference)}" if e.reference else f"payee:{e.payee or ''}"


def quiet(t: Term, account: str | None) -> Term:
    """A term whose text cannot carry a full account number into a receipt."""
    named = str(t.value) if t.about == "account" else None
    text = t.text or (f"The account is not the one the {t.source} gave" if named else "")
    for secret in {account, named} - {None, ""}:
        text = text.replace(str(secret), mask(str(secret)))
    return replace(t, text=text)


def save_record(tx: Tx, kind: RecordKind, id: str, body: Body, at: int, by: str) -> Doc:
    r = parse(RECORDS[kind], {**body, "id": id})
    ref = reference_key(r.order if kind == "receipt_of_goods" else id)
    if kind in ("credit", "contract"):
        ref = r.payee
    # two suppliers may both send an INV-1, so a supplier's own numbers need the supplier
    key = digest([r.payee, id]) if kind in ("invoice", "credit") else id
    if kind == "payee":
        for a in r.accounts:
            link(tx, f"account:{a.id}", id, at)
        for old in r.former_ids:
            link(tx, f"former:{old}", id, at)
    if kind == "order":
        for name in r.replaces:
            link(tx, f"replaced:{reference_key(name)}", id, at)
    if kind == "invoice":
        if r.order:
            link(tx, f"invoices:{reference_key(r.order)}", key, at)
        if r.received_at is None:  # of two bills for the same goods, the first to arrive wins
            old = tx.doc(kind, key)
            r = replace(r, received_at=old.body["received_at"] if old else at)
    return tx.put(kind, key, plain(r), at=at, by=by, ref=ref)


@dataclass(frozen=True, slots=True)
class Said:
    """Terms the service itself adds for the owner: revoked, or turned down by a person."""

    said: tuple[Term, ...]

    def terms(self, intent: Intent) -> tuple[Term, ...]:
        return self.said


@dataclass(frozen=True, slots=True)
class Records:
    """A `Book` of the few records that bear on one payment. It has to hold whatever `Book`
    would have looked at in the full lists: a list left empty means "we keep no such records",
    and then nothing is checked against them."""

    tx: Tx
    now: int

    def _by_ref(self, kind: RecordKind, refs: Iterable[str]) -> dict[str, Any]:
        return {d.id: parse(RECORDS[kind], d.body)
                for ref in sorted(refs) for d in every(self.tx, kind, ref=ref)}  # fmt: skip

    def _by_id(self, kind: RecordKind, ids: Iterable[str]) -> dict[str, Any]:
        docs = (self.tx.doc(kind, i) for i in sorted(ids))
        return {d.id: parse(RECORDS[kind], d.body) for d in docs if d}

    def terms(self, i: Intent) -> tuple[Term, ...]:
        names, invoices, orders = self._owed(i)
        supplier = {i.payee, *(v.payee for v in invoices.values())}
        if i.account:
            supplier |= set(linked(self.tx, f"account:{i.account}"))
        paid = bool(linked_one(self.tx, "paid", i.payee))
        before = [i.payee] if paid else linked(self.tx, "paid")
        if self.tx.doc("payee", i.payee) and (paid or not before):
            payees = self._by_id("payee", supplier)
        else:  # an unknown name, or the first payment to one: compare it with all we know
            payees = {d.id: parse(Payee, d.body) for d in every(self.tx, "payee")}
        book = Book(
            payees=tuple(payees.values()),
            orders=tuple(orders.values()),
            goods=tuple(self._by_ref("receipt_of_goods", names).values()),
            invoices=tuple(invoices.values()),
            credits=tuple(self._by_ref("credit", [i.payee]).values()),
            paid=(*self._paid(i, names), *self._last_paid(before)),
            now=lambda: self.now,
        )
        contracts = self._by_ref("contract", [i.payee]).values()
        agreed = [replace(t, source="record", ref=t.ref or f"contract {c.id}")
                  for c in contracts for t in c.terms]  # fmt: skip
        return tuple(quiet(t, i.account) for t in (*book.terms(i), *agreed))

    def _owed(self, i: Intent) -> tuple[set[str], dict[str, Invoice], dict[str, Order]]:
        """The invoice and order named, every order that replaced or was replaced by it, and
        every other invoice for them. Also all their names, as reference keys."""
        tx, names = self.tx, set[str]()
        invoices: dict[str, Invoice] = {}
        orders: dict[str, Order] = {}
        todo = {reference_key(i.reference)} if i.reference else set()
        while todo:
            name = todo.pop()
            names.add(name)
            bills = self._by_ref("invoice", [name])
            bills |= self._by_id("invoice", linked(tx, f"invoices:{name}"))
            found = self._by_ref("order", [name])
            found |= self._by_id("order", linked(tx, f"replaced:{name}"))
            invoices, orders = invoices | bills, orders | found
            near = [n for o in found.values() for n in (o.id, *o.replaces)]
            near += [n for b in bills.values() for n in (b.id, b.order) if n]
            todo |= {reference_key(n) for n in near} - names
        if not invoices and not orders:  # any one record says that we do keep them
            invoices = {d.id: parse(Invoice, d.body) for d in tx.docs("invoice", limit=1)}
            orders = {d.id: parse(Order, d.body) for d in tx.docs("order", limit=1)}
        return names, invoices, orders

    def _paid(self, i: Intent, names: Iterable[str]) -> Iterator[Paid]:
        """What already went out on these invoices and orders: through us, or around us."""
        for name in sorted(names):
            for a in every(self.tx, "authorization", ref=name):
                spend = self.tx.get(a.id)
                if spend and spend.state != "released" and a.id != i.id:
                    yield Paid(spend.payee, spend.net_minor, spend.currency, spend.at,
                               spend.reference, intent=a.id)  # fmt: skip
        for ref in (*(f"ref:{n}" for n in sorted(names)), f"payee:{i.payee}"):
            for d in every(self.tx, "bank_entry", ref=ref):
                e = parse(BankEntry, d.body)
                if e.status == "posted":
                    # with no payee on the line, the worst case is that it went to this one
                    yield Paid(e.payee or i.payee, e.amount_minor, e.currency, e.at, e.reference)

    def _last_paid(self, payees: Iterable[str]) -> Iterator[Paid]:
        """When the bank last showed money going to these payees. Nothing else is known of
        them here, so the row carries no amount and names itself as counted elsewhere."""
        for p in payees:
            if d := linked_one(self.tx, "paid", p):
                yield Paid(p, 0, "", d.at, "earlier payments", intent="")


def trust_of(tx: Tx) -> Trust:
    return Trust(tuple(parse(Speaker, d.body) for d in every(tx, "trust", state="listed")))


def save_statement(tx: Tx, s: Statement, at: int) -> Doc:
    """The newest word of one signer on the same facts of the same thing replaces its older
    one. A copy of an old statement therefore cannot bring an old fact back."""
    mine = digest(s.body)
    if tx.once("statement", f"{s.issuer}:{s.nonce}", mine, at) != mine:
        raise PayError("nonce_used", "This nonce was used for a different statement")
    subject = f"{s.subject.kind}:{s.subject.id}"
    id = digest([s.issuer, subject, sorted({t.about for t in s.terms})])
    old = tx.doc("statement", id)
    if old is not None and old.body["issued_at"] > s.issued_at:
        raise PayError("older_statement", "A newer statement about the same facts is already here")
    if old is not None and digest(Statement.from_dict(old.body).body) == mine:
        return old
    return tx.put("statement", id, s.to_dict(), at=at, by=s.issuer, ref=subject)


@dataclass(frozen=True, slots=True)
class Statements:
    tx: Tx
    now: int

    def terms(self, intent: Intent) -> tuple[Term, ...]:
        i = intent
        about = (f"intent:{i.id}", f"payee:{i.payee}", f"mandate:{i.mandate}")
        said = [Statement.from_dict(d.body) for a in about
                for d in every(self.tx, "statement", ref=a)]  # fmt: skip
        if not said:
            return ()
        terms = trust_of(self.tx).terms(said, i, self.now)
        return tuple(quiet(t, i.account) for t in terms)
