"""What a tenant's own records and its partners' signed statements say about one payment.

Only what bears on the payment is read, by index, so the time does not grow with history."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from threading import Lock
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
    money,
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


def every(
    tx: Tx, kind: Kind, *, state: str | None = None, ref: str | None = None, after: int = 0
) -> Iterator[Doc]:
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
    if kind == "receipt_of_goods":  # and so do delivery notes and returns
        key = digest([ref, id, r.returned])
    if kind == "payee":
        for a in r.accounts:
            link(tx, f"account:{a.id}", id, at)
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


class Known:
    """Every payee, and when the bank last showed money going to each. A first payment is
    compared with all of them while the tenant's other payments wait, so they are kept in
    memory and only what changed since is read. Committed rows only: nothing that decides a
    payment also writes these."""

    def __init__(self, tenants: int = 64) -> None:
        self._most, self._lock = tenants, Lock()
        self._kept: OrderedDict[str, tuple[dict[str, Any], dict[str, Any]]] = OrderedDict()

    def payees(self, tx: Tx) -> Iterable[Payee]:
        return self._read(tx, 0, "payee", None, lambda d: parse(Payee, d.body))

    def paid(self, tx: Tx) -> Iterable[Paid]:
        """Nothing else is known of these here, so a row has no amount and is marked as
        counted elsewhere."""
        return self._read(tx, 1, "link", "paid", _last_paid)

    def _read(
        self, tx: Tx, which: int, kind: Kind, ref: str | None, make: Callable[[Doc], Any]
    ) -> Iterable[Any]:
        with self._lock:
            kept = self._kept.setdefault(tx.tenant, ({}, {}))[which]
            self._kept.move_to_end(tx.tenant)
            while len(self._kept) > self._most:
                self._kept.popitem(last=False)
        for d in every(tx, kind, ref=ref, after=kept.get("", 0)):
            kept[d.id], kept[""] = make(d), d.seq  # "" is no id: how far we have read
        return [v for k, v in kept.items() if k]


def _last_paid(d: Doc) -> Paid:
    return Paid(d.body["to"], 0, "", d.at, "earlier payments", intent="")


@dataclass(frozen=True, slots=True)
class Records:
    """A `Book` of the few records that bear on one payment. It has to hold whatever `Book`
    would have looked at in the full lists: a list left empty means "we keep no such records",
    and then nothing is checked against them."""

    tx: Tx
    now: int
    known: Known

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
        paid = linked_one(self.tx, "paid", i.payee)
        before = [_last_paid(paid)] if paid else self.known.paid(self.tx)
        if self.tx.doc("payee", i.payee) and (paid or not before):
            payees: Iterable[Payee] = self._by_id("payee", supplier).values()
        else:  # an unknown name, or the first payment to one: compare it with all we know
            payees = self.known.payees(self.tx)
        book = Book(
            payees=tuple(payees),
            orders=tuple(orders.values()),
            goods=tuple(self._by_ref("receipt_of_goods", names).values()),
            invoices=tuple(invoices.values()),
            credits=tuple(self._by_ref("credit", [i.payee]).values()),
            paid=(*self._paid(i, names), *self._unnamed(i), *before),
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
                if a.id == i.id:
                    continue
                spend = self.tx.get(a.id)
                # somebody paid a bill after we refused to: the bank's line says more about
                # where that went than the payment we refused
                around = a.state != "approved" and (spend is None or spend.payee != i.payee)
                told = a.body["intent"]["reference"]
                lines = [*self._lines(a.id, i.payee, told)] if around else []
                if spend and spend.state != "released" and not lines:
                    yield Paid(spend.payee, spend.net_minor, spend.currency, spend.at,
                               spend.reference, intent=a.id)  # fmt: skip
                yield from lines
        for ref in (*(f"ref:{n}" for n in sorted(names)), f"payee:{i.payee}"):
            yield from self._lines(ref, i.payee)

    def _unnamed(self, i: Intent) -> Iterator[Paid]:
        """What a person let through to this payee although no record of ours fitted it then,
        nor does now: it may have been for the bill at hand."""
        for spend in self.tx.unnamed(i.payee):
            if spend.intent == i.id:
                continue
            name = reference_key(spend.reference) if spend.reference else ""
            if name and any(self._by_ref(kind, [name]) for kind in ("invoice", "order")):
                continue
            yield Paid(spend.payee, spend.net_minor, spend.currency, spend.at, intent=spend.intent)

    def _lines(self, ref: str, payee: str, reference: str | None = None) -> Iterator[Paid]:
        for d in every(self.tx, "bank_entry", ref=ref):
            e = parse(BankEntry, d.body)
            # a line that names no payee is taken at its worst: money out went to this one,
            # and money back came from somebody else
            if e.status == "posted" and (e.amount_minor > 0 or e.payee == payee):
                yield Paid(e.payee or payee, e.amount_minor, e.currency, e.at,
                           reference or e.reference)  # fmt: skip


def trust_of(tx: Tx) -> Trust:
    """Only statements signed for this tenant count: another payer's `s1` is another company."""
    listed = (parse(Speaker, d.body) for d in every(tx, "trust", state="listed"))
    return Trust(tuple(listed), audience=tx.tenant)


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


def _worded(t: Term, i: Intent) -> Term:
    """A signed term that came without a sentence, as a person would say it."""
    if t.text or t.about == "account":
        return t

    def show(x: Any) -> str:
        if t.about in ("amount", "owed") and type(x) is int:
            return money(x, i.currency, i.scale)
        return ", ".join(map(str, x)) if isinstance(x, tuple) else str(x)

    who, about = t.ref.partition(" by ")[2], t.about.replace("_", " ")
    verb = t.relation.replace("_", " ")
    verb = verb if verb.startswith("is") else f"is {verb}"
    says = f"{who} says the {about} {verb} {show(t.value)}"
    if t.relation == "deny":
        return replace(t, text=f"{who} objects to the {about}")
    return replace(t, text=f"{says}; the payment says {show(i.values().get(t.about, 'nothing'))}")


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
        return tuple(quiet(_worded(t, i), i.account) for t in terms)
