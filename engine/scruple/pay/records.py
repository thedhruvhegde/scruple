"""What is owed, to whom, and into which account: a company's own records as terms.

Most wrong payments are within every limit. They are wrong because of what is owed. `Book`
turns plain lists of these records into terms with the source `record`. Only put in records
your own people or systems keep: an invoice is the supplier's claim, and is read as one."""

from __future__ import annotations

import unicodedata
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from difflib import get_close_matches
from functools import lru_cache
from typing import Any, Literal, Protocol

from .client import clock
from .decide import money, places
from .model import Intent, Line, PayError, Term, whole
from .state import Spend, reference_key

DAY_MS = 86_400_000
LOOKS = str.maketrans("01i5", "olls")  # letters a tired reader takes for one another
How = Literal["known_contact", "bank", "new_contact", "none"]  # the last two do not count


def _sound(x: Any) -> None:
    """Refuse a record that would otherwise count for nothing, without a word."""
    sums = [n for n in x.__slots__ if n.endswith("_minor")]
    whole(x, *sums)
    name = f"{type(x).__name__} {getattr(x, 'id', '')}".strip()
    if x.currency != x.currency.upper():
        raise PayError("bad_record", f"{name}: write the currency in capitals, such as USD")
    if not isinstance(x, Paid) and any((getattr(x, n) or 0) < 0 for n in sums):
        raise PayError("bad_record", f"{name}: amounts cannot be below zero")


class Seen(Protocol):
    """What a `Book` asks the store about payments made through Scrumple."""

    def get(self, intent_id: str) -> Spend | None: ...

    def paid(self, payee: str, reference: str) -> int: ...

    def unnamed(self, payee: str) -> tuple[Spend, ...]: ...


@dataclass(frozen=True, slots=True)
class Account:
    """`how` the account was checked: by calling a number already on file, by the bank, or by
    a number that came with the change, which proves nothing."""

    id: str
    verified_at: int | None = None
    how: How = "none"


@dataclass(frozen=True, slots=True)
class Payee:
    id: str
    name: str
    accounts: tuple[Account, ...] = ()
    former_ids: tuple[str, ...] = ()
    group: str | None = None  # companies of one group may share an account
    active: bool = True


@dataclass(frozen=True, slots=True)
class Order:
    """`lines` carry the agreed price of each thing in `unit_minor`, with the same `item` code
    as the goods and the invoices. `total_minor` is everything you agreed to pay: what it has
    above the lines is the agreed tax and charges."""

    id: str
    payee: str
    currency: str
    lines: tuple[Line, ...] = ()
    total_minor: int | None = None
    status: Literal["open", "cancelled"] = "open"
    replaces: tuple[str, ...] = ()
    held_back_minor: int = 0  # not due until the work is complete

    def __post_init__(self) -> None:
        _sound(self)


@dataclass(frozen=True, slots=True)
class Goods:
    """One delivery, or one return: a delivery note is paid once."""

    id: str
    order: str
    lines: tuple[Line, ...]
    at: int = 0
    returned: bool = False


@dataclass(frozen=True, slots=True)
class Invoice:
    """What the supplier asks for. `other_minor`: delivery, fees and surcharges. When less is
    due than billed, tax falls in proportion: with several tax rates on one bill that is not
    exact, so ask for a corrected invoice."""

    id: str
    payee: str
    currency: str
    total_minor: int
    lines: tuple[Line, ...] = ()
    tax_minor: int = 0
    other_minor: int = 0
    order: str | None = None
    goods: tuple[str, ...] = ()  # the deliveries it bills
    issued_at: int = 0
    due_at: int | None = None
    status: Literal["open", "cancelled"] = "open"
    received_at: int | None = None  # the day you got it: if two bill the same goods, first wins

    def __post_init__(self) -> None:
        _sound(self)


@dataclass(frozen=True, slots=True)
class Credit:
    """A credit note. `used_minor` is what earlier invoices already took off."""

    id: str
    payee: str
    currency: str
    amount_minor: int
    used_minor: int = 0
    invoice: str | None = None  # None: may come off any invoice of this payee
    expires_at: int | None = None
    status: Literal["open", "cancelled"] = "open"

    def __post_init__(self) -> None:
        _sound(self)


@dataclass(frozen=True, slots=True)
class Paid:
    """Money that went to a payee, or came back when below zero. List what was paid outside
    Scrumple: its own payments are in its store, and `Book` counts those itself. A row that
    names its `intent` is left out when the store has that payment. `order` with no
    `reference`: a deposit."""

    payee: str
    amount_minor: int
    currency: str
    at: int
    reference: str | None = None
    order: str | None = None
    intent: str | None = None
    status: Literal["paid", "bounced"] = "paid"

    def __post_init__(self) -> None:
        _sound(self)


@dataclass(frozen=True)
class Book:
    """The `Facts` source over your own lists. Every list may be empty. Records are checked
    against each other on every payment, so pass the ones for the suppliers at hand, not a
    whole archive. Dates in reasons are UTC."""

    payees: Sequence[Payee] = ()
    orders: Sequence[Order] = ()
    goods: Sequence[Goods] = ()
    invoices: Sequence[Invoice] = ()
    credits: Sequence[Credit] = ()
    paid: Sequence[Paid] = ()
    fresh_days: int = 30  # hold the first payment to an account changed this recently
    now: Callable[[], int] = clock

    def terms(self, intent: Intent) -> tuple[Term, ...]:
        """Without a store, it takes your word for it that the store counts every `Paid` row
        with an `intent` for the same payee and reference."""
        return self.seeing(intent, None)

    def seeing(self, intent: Intent, store: Seen | None) -> tuple[Term, ...]:
        """What `Scrumple` asks. With its store, an order paid in advance or a supplier with a
        former number comes off what is due on the invoice."""
        now = self.now()
        return account_terms(self, intent, now) + owed_terms(self, intent, now, store)


_key = lru_cache(1 << 16)(reference_key)


def _day(ms: int) -> str:
    d = datetime.fromtimestamp(ms / 1000, UTC)
    return f"{d.day} {d:%B %Y}"


@lru_cache(1 << 16)
def _flat(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum())


def _same(known: str, account: str) -> bool:
    """Spaces and marks never make another account. Case does when the one on record mixes
    both, as some blockchain addresses do; in one that starts 0x it is only a checksum."""
    if _flat(known) != _flat(account):
        return False
    mixed = known.upper() != known != known.lower() and known[:2] != "0x"
    return not mixed or [*filter(str.isalnum, known)] == [*filter(str.isalnum, account)]


def _no(about: str, ref: str, text: str) -> Term:
    return Term(about, "deny", True, "record", ref, text)


def _ids(book: Book, payee: str) -> frozenset[str]:
    """Every number this company has had on our records."""
    return frozenset({payee}).union(*(p.former_ids for p in book.payees if p.id == payee))


# --- who, and into which account ----------------------------------------------------------


def account_terms(book: Book, intent: Intent, now: int) -> tuple[Term, ...]:
    """Who the payee is and where their money goes."""
    if not book.payees:
        return ()
    me = next((p for p in book.payees if p.id == intent.payee), None)
    if me is None:
        new = next((p for p in book.payees if intent.payee in p.former_ids), None)
        if new is not None:
            text = f"{intent.payee} is a former number of {new.name}. Pay {new.id} instead"
            return (_no("payee", new.id, text),)
        like = _like(intent.payee, [p for p in book.payees if p.active])
        hint = f". Did you mean {like.name} ({like.id})?" if like else ""
        return (_no("similar_name", "payees", f"{intent.payee} is not on our records{hint}"),)
    out = [Term("payee", "is", me.id, "record", me.id)]
    if any(p.id == me.id and p != me for p in book.payees):  # neither says where money goes
        return (*out, _no("records", me.id, f"We have two different records of {me.name}"))
    if not me.active:
        return (_no("payee", me.id, f"{me.name} is closed on our records"),)
    said = intent.facts.get("payee_name")
    if isinstance(said, str) and _flat(said) != _flat(me.name):
        text = f"The payment is for {said}. {me.id} is {me.name} on our records"
        out.append(_no("similar_name", me.id, text))
    known = {p.payee for p in book.paid if p.status == "paid"}
    if not known & _ids(book, me.id):
        like = _like(me.name, [p for p in book.payees if p.id in known and not _kin(me, p)])
        if like:
            text = f"{me.name} ({me.id}) was never paid before and looks like {like.name}"
            out.append(_no("similar_name", me.id, f"{text} ({like.id})"))
    if intent.account is not None or intent.rail not in ("card", "wallet", "credit_line"):
        out += _where(book, me, intent.account, now)
    return tuple(out)


def _kin(a: Payee, b: Payee) -> bool:
    return a.id == b.id or (a.group is not None and a.group == b.group)


def _like(name: str, others: Sequence[Payee]) -> Payee | None:
    """The payee whose name or number could be taken for `name`."""

    def seen(text: str) -> str:
        return _flat(text).replace("vv", "w").replace("rn", "m").translate(LOOKS)

    names = {seen(x): p for p in others for x in (p.id, p.name)}
    return names[m[0]] if (m := get_close_matches(seen(name), names, 1, 0.85)) else None


def _where(book: Book, me: Payee, account: str | None, now: int) -> list[Term]:
    good = [(a.verified_at, n, a) for n, a in enumerate(me.accounts)
            if a.verified_at is not None and a.verified_at <= now
            and a.how in ("known_contact", "bank")]  # fmt: skip
    out: list[Term] = []
    at, last = max(((at, n) for at, n, _ in good), default=(0, -1))
    if any(a.how not in ("known_contact", "bank") and (n > last or (a.verified_at or 0) > at)
           for n, a in enumerate(me.accounts)):  # fmt: skip
        out.append(_no("account_change", me.id, f"{me.name} has a new account on record that "
                       "nobody confirmed by calling a number we already had"))  # fmt: skip
    for when, _, a in good:
        if when != at:
            continue
        value = account if account and _same(a.id, account) else a.id
        text = f"This is not the account we verified for {me.name} on {_day(at)}"
        out.append(Term("account", "is", value, "record", me.id, text))
        ids = _ids(book, me.id)
        used = any(p.payee in ids and p.at > at and p.status == "paid" for p in book.paid)
        if len(me.accounts) > 1 and not used and now - at < book.fresh_days * DAY_MS:
            out.append(_no("account_change", me.id,
                           f"The account of {me.name} changed on {_day(at)}, and nothing was "
                           "paid to it since"))  # fmt: skip
    for p in book.payees:
        if account and not _kin(me, p) and any(_same(a.id, account) for a in p.accounts):
            out.append(_no("shared_account", me.id, f"The account is also on record for {p.name}"))
    return out


# --- what is owed -------------------------------------------------------------------------


def _pick(found: Sequence[Any]) -> Any:
    """Of records that differ, the one that allows most, whatever order they come in: what is
    wrong by all of them stops, and the rest waits for a person."""
    return max(found, key=lambda x: (x.total_minor or 0, repr(x)))


def owed_terms(book: Book, intent: Intent, now: int, store: Seen | None = None) -> tuple[Term, ...]:
    """What is due on the invoice or order named in `intent.reference`."""
    if not (book.invoices or book.orders):
        return ()
    ref, ids = intent.reference, _ids(book, intent.payee)
    if ref is None:
        return (_no("reference", "", "The payment does not say which invoice or order it is for"),)
    docs: list[Invoice | Order] = [*book.invoices, *book.orders]
    named = [x for x in docs if _key(x.id) == _key(ref)]
    mine = [x for x in named if x.payee in ids]
    if named and not mine:
        owner = next((p.name for p in book.payees if p.id == named[0].payee), named[0].payee)
        return (_no("payee", ref, f"{ref} belongs to {owner}, not to this payee"),)
    if not mine:
        return (_no("reference", ref, f"We have no invoice or order {ref} on record"),)
    live = [x for x in mine if x.status == "open"]
    if not live:
        return (_no("cancelled", ref, f"{ref} was cancelled"),)
    doc: Invoice | Order = _pick([x for x in live if isinstance(x, Invoice)] or live)
    if doc.currency != intent.currency:
        text = f"{ref} is in {doc.currency}, not {intent.currency}"
        return (_no("currency", ref, text),)
    if places(intent.currency, intent.scale) != places(doc.currency):
        text = f"The payment and {ref} count {doc.currency} in different units"
        return (_no("scale", ref, text),)
    sum_ = _Sum(book, intent, ids, now, ref, doc.currency, store)
    if any(x != doc for x in live if type(x) is type(doc)):
        sum_.ask(f"We have two different records of {ref}")
    if isinstance(doc, Invoice):
        sum_.invoice(doc)
    elif (order := sum_.order(doc.id)) is not None:
        sum_.direct(order)
    return sum_.terms(doc.lines)


class _Sum:
    """Works out one sum and keeps the reasons for it."""

    def __init__(
        self, book: Book, intent: Intent, ids: frozenset[str], now: int, ref: str, currency: str,
        store: Seen | None,
    ) -> None:  # fmt: skip
        self.store = store
        self.book, self.intent, self.ids, self.now = book, intent, ids, now
        self.ref, self.currency = ref, currency
        self.due = 0
        self.why: list[str] = []
        self.out: list[Term] = []
        self.settled = ""  # set when the whole sum was paid before

    def money(self, minor: int) -> str:
        return money(minor, self.currency)

    def ask(self, text: str) -> None:
        self.out.append(_no("reference", self.ref, text))

    def terms(self, lines: tuple[Line, ...]) -> tuple[Term, ...]:
        i = self.intent
        if i.lines and lines:
            want = _units(lines)
            over = [k for k, n in _units(i.lines).items() if n > want[k]]
            for k in over:
                text = f"The payment is for {_units(i.lines)[k]} {k}; {self.ref} is for {want[k]}"
                self.out.append(_no("lines", self.ref, text))
        if any(t.relation == "deny" and t.about != "reference" for t in self.out):
            return tuple(self.out)
        if self.settled and self.due <= 0:
            return (*self.out, _no("already_paid", self.ref, self.settled))
        due = max(self.due, 0)
        said = f"Only {self.money(due)} is" if due else "Nothing is"
        text = f"{said} due on {self.ref}" + (": " + "; ".join(self.why) if self.why else "")
        if not self.out:
            self.out.append(Term("reference", "is", i.reference or "", "record", self.ref))
        return (*self.out, Term("owed", "at_most", due, "record", self.ref, text))

    def order(self, name: str) -> Order | None:
        """The order as it stands now. Reports one we cannot pay against."""
        found = [x for x in self.book.orders if _key(x.id) == _key(name)]
        seen: set[str] = set()
        while found and found[0].id not in seen:  # follow it to the order that replaced it
            seen.add(found[0].id)
            old = _key(found[0].id)
            found = [x for x in self.book.orders if old in map(_key, x.replaces)] or found
        if not found:
            return None
        o: Order = _pick(found)
        if any(x != o for x in found):
            self.ask(f"We have two different records of order {o.id}")
        if o.payee not in self.ids:
            self.out.append(_no("payee", o.id, f"Order {o.id} was placed with another company"))
        elif o.status != "open":
            self.out.append(_no("cancelled", o.id, f"Order {o.id} was cancelled"))
        elif o.currency != self.currency:
            text = f"Order {o.id} is in {o.currency}, not {self.currency}"
            self.out.append(_no("currency", o.id, text))
        else:
            return o
        return None

    def names(self, o: Order) -> set[str]:
        """The keys of an order and of every order it replaces."""
        out, todo = set(), [o.id]
        while todo:
            if (k := _key(todo.pop())) not in out:
                out.add(k)
                todo += [r for x in (o, *self.book.orders) if _key(x.id) == k for r in x.replaces]
        return out

    def through_us(self, names: Iterable[str]) -> int:
        """Money the store has for these references. What this payee got for the reference
        being paid is left out: the store takes that off itself."""
        if self.store is None:
            return 0
        mine = self.intent.payee, _key(self.ref)
        return sum(self.store.paid(p, n) for p in self.ids for n in names if (p, n) != mine)

    def counted(self, p: Paid, names: set[str]) -> bool:
        """Whether the store has this payment, so that its row would count it twice."""
        if p.intent is None:
            return False
        row: Paid | Spend = p
        if self.store is None:
            names = {_key(self.ref)} if p.payee == self.intent.payee else set()
        else:
            spend = self.store.get(p.intent)
            if spend is None or spend.state == "released":
                return False
            row = spend
        return (row.payee in self.ids and row.reference is not None
                and _key(row.reference) in names)  # fmt: skip

    def paid(self, rows: Iterable[Paid], what: str, names: set[str]) -> int:
        """Money that went out for `names`, by our rows and by the store."""
        total = self.through_us(names)
        if total > 0:
            self.why.append(f"{self.money(total)} was paid or is being paid {what}")
        for p in rows:
            if p.status != "paid" or self.counted(p, names):
                continue
            sent = money(p.amount_minor, p.currency)
            if p.currency != self.currency:
                self.ask(f"{sent} was paid {what} on {_day(p.at)}, in another currency")
                continue
            total += p.amount_minor
            self.why.append(f"{sent} was paid {what} on {_day(p.at)}")
        return max(total, 0)

    def advance(self, names: set[str]) -> int:
        """Paid on the order itself, on a bill we have no record of, or on a bill for it that
        was withdrawn later: the supplier may send the same bill again under a new number."""
        bills = [x for x in self.book.invoices if x.payee in self.ids]
        known = {_key(x.id) for x in bills if x.status == "open"}
        names = names | {_key(x.id) for x in bills if x.order and _key(x.order) in names}
        return self.paid(
            (p for p in self.book.paid if p.payee in self.ids
             and ((p.order is not None and _key(p.order) in names
                   and (p.reference is None or _key(p.reference) not in known))
                  or (p.reference is not None and _key(p.reference) in names - known))),
            "on the order", names - known)  # fmt: skip

    def direct(self, o: Order) -> None:
        """Paying an order with no invoice: a shop, or money in advance."""
        if _key(o.id) != _key(self.ref):  # the store counts by reference, so there must be one
            self.out.append(_no("cancelled", o.id, f"{self.ref} was replaced by {o.id}. Pay that"))
        names = self.names(o)
        worth = _cost(o.lines, _units(o.lines))
        total = o.total_minor if o.total_minor is not None else worth if o.lines else None
        if total is None:
            total = self.intent.amount_minor
            self.ask(f"Order {o.id} does not say what it costs")
        bills = [x for x in self.book.invoices if x.status == "open" and x.payee in self.ids
                 and x.order is not None and _key(x.order) in names]  # fmt: skip
        if bills:  # or an agent could pay the order to get round what the bill is checked for
            self.why.append(f"it is billed on {bills[0].id}, so pay that")
        else:
            self.due = total - self.advance(names) - self.held(o)
            self.loose(0, self.due)

    def held(self, o: Order) -> int:
        if o.held_back_minor > 0:
            self.why.append(f"{self.money(o.held_back_minor)} is held back until the work is done")
        return max(o.held_back_minor, 0)

    def ahead(self, x: Invoice, bill: Invoice) -> bool:
        """Whether `x` has first claim on goods both bill for. The supplier picks the date on a
        bill, so only the day we got it counts. Unless it is clear, neither has."""
        if x.status != "open" or x.payee not in self.ids or _key(x.id) == _key(bill.id):
            return False
        if self.through_us([_key(x.id)]) > 0 or any(
                p.reference and _key(p.reference) == _key(x.id) and p.payee in self.ids
                and p.status == "paid" for p in self.book.paid):  # fmt: skip
            return True
        theirs, ours = x.received_at, bill.received_at
        return theirs is None or ours is None or theirs <= ours

    def invoice(self, bill: Invoice) -> None:
        book = self.book
        first = [x for x in book.invoices if self.ahead(x, bill)]
        for x in first:
            if twice := [g for g in bill.goods if _key(g) in map(_key, x.goods)]:
                text = f"Delivery {twice[0]} is also billed on {x.id}"
                self.out.append(_no("delivery", self.ref, text))
        o = self.order(bill.order) if bill.order else None
        if o is None:
            lines = _cost(bill.lines, _units(bill.lines)) if bill.lines else None
            net = bill.total_minor if lines is None else lines + bill.tax_minor + bill.other_minor
            if not any(t.about != "reference" for t in self.out):
                asked = self.money(bill.total_minor)
                self.ask(f"{self.ref} asks for {asked}, and we have no order for it")
        else:
            net = self.match(bill, o, first)
        net -= self.credit(bill)
        self.due = min(bill.total_minor, net)
        before = self.due
        mine = {_key(bill.id)}
        self.due -= self.paid((p for p in book.paid if p.payee in self.ids and p.reference
                               and _key(p.reference) in mine), "on it", mine)  # fmt: skip
        if self.due <= 0 < before:
            self.settled = f"{self.ref} is paid in full: " + "; ".join(self.why)
        for p in book.paid:
            if (p.payee in self.ids and p.reference is None and p.order is None
                    and p.status == "paid" and p.at >= bill.issued_at):  # fmt: skip
                sent = money(p.amount_minor, p.currency)
                self.ask(f"{sent} went to this payee on {_day(p.at)} with no reference. "
                         f"Check it was not for {self.ref}")  # fmt: skip
        self.loose(bill.issued_at)

    def loose(self, since: int, only: int | None = None) -> None:
        """Ask about our own payments to this payee that a person let through and that no
        record explains: one of them may have been for this. `only`: of this amount."""
        if self.store is None:
            return
        records: list[Invoice | Order] = [*self.book.invoices, *self.book.orders]
        docs = {_key(x.id) for x in records if x.payee in self.ids}
        for s in (s for p in sorted(self.ids) for s in self.store.unnamed(p)):
            named = s.reference is not None and _key(s.reference) in docs
            if named or s.intent == self.intent.id or s.at < since or only not in (
                None, s.net_minor):  # fmt: skip
                continue
            sent = money(s.net_minor, s.currency, s.scale)
            how = f"for {s.reference}, which is not on our records" if s.reference else (
                "with no reference")  # fmt: skip
            self.ask(f"{sent} went to this payee on {_day(s.at)} {how}. "
                     f"Check it was not for {self.ref}")  # fmt: skip

    def credit(self, bill: Invoice) -> int:
        total = 0
        for c in self.book.credits:
            left = c.amount_minor - c.used_minor
            if (left > 0 and c.payee in self.ids and c.status == "open"
                    and c.currency == self.currency
                    and (c.expires_at is None or self.now < c.expires_at)
                    and (c.invoice is None or _key(c.invoice) == _key(bill.id))):  # fmt: skip
                total += left
                self.why.append(f"credit note {c.id} takes off {self.money(left)}")
        return total

    def match(self, bill: Invoice, o: Order, first: Sequence[Invoice]) -> int:
        """Bill against order against goods: the sum before credits."""
        names = self.names(o)
        first = [x for x in first if x.order is not None and _key(x.order) in names]
        goods = {(_key(g.id), g.returned): g for g in self.book.goods
                 if _key(g.order) in names and g.at <= self.now}.values()  # fmt: skip
        ordered, asked = _units(o.lines), _units(bill.lines)
        before = sum((_units(x.lines) for x in first), Counter[str]())
        kept = sum((_units(g.lines) for g in goods if not g.returned), Counter[str]())
        kept.subtract(sum((_units(g.lines) for g in goods if g.returned), Counter[str]()))
        if not goods:
            self.ask(f"Nothing is recorded as received for order {o.id}")
            kept = ordered or asked + before
        elif lost := [g for g in bill.goods if _key(g) not in map(_key, (g.id for g in goods))]:
            self.ask(f"We have no record of delivery {lost[0]} for order {o.id}")
        # the units this bill may charge for, and what they cost
        most = {k: min(kept[k], ordered[k]) if ordered else kept[k] for k in asked}
        due = {k: max(0, min(n, most[k] - before[k])) for k, n in asked.items()}
        for k, n in asked.items():
            if due[k] < n and ordered and not ordered[k]:
                self.why.append(f"{k} is not on order {o.id}")
            elif due[k] < n:
                self.why.append(
                    f"it bills {n} {k}; " + (f"{ordered[k]} ordered, " if ordered else "")
                    + f"{kept[k]} received and kept, {before[k]} on other invoices")  # fmt: skip
        claim, whole = _cost(bill.lines, due), _cost(bill.lines, asked)
        agreed = _cost(o.lines, due, before) if o.lines else None
        if claim is not None and agreed is not None and claim > agreed:
            self.why.append(f"order {o.id} puts the goods at {self.money(agreed)}, "
                            f"not {self.money(claim)}")  # fmt: skip
        worth = min((x for x in (claim, agreed) if x is not None), default=None)
        if agreed is None and o.total_minor is None:
            self.ask(f"Order {o.id} does not say what it costs")
        # tax and charges are the supplier's word unless the order's total leaves room for them
        extra = bill.other_minor + (
            _share(bill.tax_minor, worth, whole) if worth is not None and whole else bill.tax_minor
        )
        listed = _cost(o.lines, ordered) if o.lines else None
        if listed is not None and o.total_minor is not None:
            left = o.total_minor - listed - sum(x.tax_minor + x.other_minor for x in first)
            if extra > max(left, 0):
                extra = max(left, 0)
                self.why.append(f"order {o.id} has {self.money(extra)} left for tax and charges")
        elif extra > 0 and o.total_minor is None:
            self.ask(f"Order {o.id} says nothing about {self.money(extra)} of tax and charges")
        net = worth + extra if worth is not None and bill.lines else bill.total_minor
        if worth is None and due != asked:
            net = 0  # some of it is not due, and no record says what the rest costs
        # the same sum for the whole order: what came, less everything already billed or paid
        came = _cost(o.lines, {k: max(0, min(n, kept[k])) for k, n in ordered.items()})
        room = o.total_minor
        if came is not None and o.lines:
            more = (o.total_minor - (listed or 0)) if o.total_minor is not None else (
                extra + sum(x.tax_minor + x.other_minor for x in first))  # fmt: skip
            room = came + more
        if o.lines and listed is None and any(kept[k] < n for k, n in ordered.items()):
            self.ask(f"Order {o.id} did not come in full, and has no price for each thing")
        if room is None:
            return net - self.advance(names) - self.held(o)
        billed, past = 0, Counter[str]()
        for x in first:  # at what it should have cost: an overcharge there changes nothing here
            fair = _cost(o.lines, _units(x.lines), past) if x.lines and o.lines else None
            charges = x.tax_minor + x.other_minor
            billed += x.total_minor if fair is None else min(x.total_minor, fair + charges)
            past += _units(x.lines)
        if billed and room - billed < net:
            self.why.append(f"{self.money(billed)} of order {o.id} is on other invoices")
        return min(net, room - billed - self.advance(names) - self.held(o))


def _units(lines: Iterable[Line]) -> Counter[str]:
    out: Counter[str] = Counter()
    for x in lines:
        out[x.item] += x.quantity
    return out


def _share(part: int, n: int, of: int) -> int:
    """`part` for `n` out of `of`, rounded up: a cent must not stop a payment that is right."""
    return -(-part * n // of)


def _cost(
    lines: Sequence[Line], units: Mapping[str, int], skip: Mapping[str, int] | None = None
) -> int | None:
    """What `units` cost at the prices in `lines`, in the order written, after the first
    `skip` units of each. So 100 at 5.00 and then 50 at 4.00 is a volume price."""
    need, past, total = dict(units), dict(skip or {}), 0
    for x in lines:
        gone = min(past.get(x.item, 0), x.quantity)
        past[x.item] = past.get(x.item, 0) - gone
        n = min(need.get(x.item, 0), x.quantity - gone)
        if n > 0:
            if x.unit_minor is None:
                return None
            total += n * x.unit_minor
            need[x.item] -= n
    return total
