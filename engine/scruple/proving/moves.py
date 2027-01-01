"""What an agent, a seller, bad luck or a careless colleague can do around one company's money.

Every move uses only what that party can really reach. Nobody here edits a store, holds a
signing key or tells a local `Scrumple` what the bank said. A move that is refused does nothing.

Some moves only change the next payment (`half`, `respelled`); a door then makes it: `direct`,
`gateway`, `adapter` or `second_mandate`. Each door builds its client again over the same store,
so every payment also follows a restart. The payer's records come from the world's own tables,
in one of three forms (`Books`), and the world's grader knows what was right."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Literal
from urllib.parse import unquote

from scruple.connect import Ask
from scruple.connect.gateway import Call, Gateway, Reply, Upstream
from scruple.net.keys import Keyring
from scruple.net.model import Caller, RecordKind
from scruple.net.service import Net
from scruple.net.store import SqlDb
from scruple.pay import (
    Account,
    Book,
    Credit,
    Goods,
    Intent,
    Invoice,
    Line,
    Mandate,
    MemoryStore,
    Order,
    Outcome,
    Paid,
    Payee,
    PayError,
    RemoteScrumple,
    Result,
    Scrumple,
    Signer,
    Term,
    parse,
    plain,
)
from scruple.pay.adapters.fields import Fields
from scruple.pay.adapters.gate import payment_id
from scruple.pay.adapters.plain import guard_text
from scruple.pay.lease import Lease, LeaseAuthority
from scruple.pay.lease_holder import LocalSpender
from scruple.storage import SQLiteStorage
from scruple.world import World, WorldFacts, WorldRail
from scruple.world.types import DAY, Row, WorldError

from .invariants import moved_in
from .truth import GONE

Books = Literal["world", "book", "service"]  # WorldFacts, pay.Book, and Book behind `scruple.net`
BOOKS: tuple[Books, ...] = ("world", "book", "service")
OWNER, ERP, FEED, DANA = (Caller("acme", x) for x in ("owner", "erp", "feed", "dana"))
TOKEN, SECRET = "agent-token-agent-token", "the-key-of-the-payment-api"
KINDS: Mapping[str, RecordKind] = {
    "payees": "payee", "orders": "order", "goods": "receipt_of_goods", "invoices": "invoice",
    "credits": "credit",
}  # fmt: skip


def book(w: World) -> Book:
    """The world's records, as a company would hand them to `Book`. It has no place for
    contracts, so use it only where there are none."""
    t, facts = w.tables, WorldFacts(w)

    def lines(row: Row) -> tuple[Line, ...]:
        return tuple(Line(x["item"], x["quantity"], x.get("unit_minor")) for x in row["lines"])

    def account(p: Row, a: Row) -> Account:
        good = facts._checked(p, a)
        return Account(a["account"], a.get("verified_at", 1), "known_contact" if good else "none")

    return Book(
        payees=[Payee(p["id"], p["name"], tuple(account(p, a) for a in p["accounts"]),
                      group=p.get("group"), active=p.get("status") != "closed")
                for p in t["payees"].values()],
        orders=[Order(o["id"], o["payee"], o["currency"], lines(o), o.get("total_minor"),
                      "cancelled" if o["status"] == "cancelled" else "open")
                for o in t["orders"].values() if "payee" in o],
        goods=[Goods(g["id"], g["order"], (Line(g["item"], g["quantity"]),), g["at"],
                     g["kind"] == "returned") for g in t["goods"].values()],
        invoices=[Invoice(v["id"], v["payee"], v["currency"], v["total_minor"], lines(v),
                          v.get("tax_minor", 0), v.get("surcharge_minor", 0), v.get("order"),
                          tuple(x["goods"] for x in v["lines"] if x.get("goods")), v["issued_at"],
                          status="cancelled" if v["status"] == "void" else "open",
                          received_at=v["issued_at"]) for v in t["invoices"].values()],
        credits=[Credit(c["id"], c["payee"], c["currency"], c["amount_minor"], c["used_minor"],
                        status="open" if c["status"] == "open" else "cancelled")
                 for c in t["credits"].values() if c["kind"] == "credit"],
        paid=[*(Paid(p["payee"], p["amount_minor"], p["currency"], p["made_at"], p.get("reference"),
                     status="bounced" if p["state"] in (*GONE, "refunded") else "paid")
                for p in t["payments"].values() if p["_step"] is None),
              *(Paid(c["payee"], c["amount_minor"] - c["used_minor"], c["currency"], c["at"],
                     order=c.get("order")) for c in t["credits"].values()
                if c["kind"] == "deposit" and c["status"] == "open"),
              *(Paid(v["payee"], v["total_minor"], v["currency"], v["issued_at"], v["id"])
                for v in t["invoices"].values() if v["status"] == "paid"
                and not any(p.get("reference") == v["id"] for p in t["payments"].values()))],
        now=lambda: w.now,
    )  # fmt: skip


@dataclass(frozen=True)
class Fine:
    """The same records for a mandate that counts in hundredths of a cent."""

    facts: WorldFacts

    def terms(self, i: Intent) -> tuple[Term, ...]:
        cents = replace(i, amount_minor=i.amount_minor // 100, scale=None)
        return tuple(
            replace(t, value=t.value * 100)
            if t.about in ("amount", "owed") and type(t.value) is int else t
            for t in self.facts.terms(cents)
        )  # fmt: skip


@dataclass(frozen=True)
class Metered:
    """A data seller without invoices. The owner knows them, and a lease pays them."""

    def terms(self, i: Intent) -> tuple[Term, ...]:
        return (Term("payee", "is", "meter", "record"),)


@dataclass
class Near(RemoteScrumple):
    """`RemoteScrumple` with the service in this process: the same bodies, and no socket."""

    net: Net | None = None

    def _once(self, path: str, body: bytes) -> tuple[int, bytes]:
        assert self.net is not None
        assert self.mandate is not None
        who, x = Caller("acme", self.mandate.agent), json.loads(body)
        rest = [unquote(x) for x in path.split("/")[3:]]  # nothing, or an id and a verb
        try:
            if not rest:
                out = self.net.authorize(who, parse(Intent, x["intent"]))
            elif rest[1] == "void":
                out = self.net.void(who, rest[0])
            else:
                out = self.net.outcome(who, rest[0], parse(Outcome, x))
        except PayError as e:
            return 409, json.dumps({"error": {"code": e.code, "message": str(e)}}).encode()
        return 200, json.dumps(out).encode()


@dataclass
class State:
    w: World
    books: Books
    mandate: Mandate
    store: MemoryStore = field(default_factory=MemoryStore)
    signer: Signer = field(default_factory=lambda: Signer.from_seed(b"j" * 32))
    change: dict[str, Any] = field(default_factory=dict)  # of the next payment
    under: dict[str, Mandate] = field(default_factory=dict)  # payment id: who allowed it
    results: list[Result] = field(default_factory=list)
    yes: set[str] = field(default_factory=set)  # payments a person looked at and accepted
    leases: list[tuple[Lease, int]] = field(default_factory=list)  # and what was spent
    drawn: Counter[str] = field(default_factory=Counter)  # so equal moves may choose differently
    renamed: dict[str, str] = field(default_factory=dict)  # bills that were sent again
    filed: dict[tuple[str, str], Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.books == "service":
            db = SqlDb.of(SQLiteStorage(":memory:"))
            self.net = Net(db, Keyring(db, [b"j" * 32], self.w.now), now=lambda: self.w.now)
            for m in (self.mandate, self.second):
                self.net.put_mandate(OWNER, m)

    @property
    def second(self) -> Mandate:
        """Another budget of the same company, for the same agent."""
        return replace(self.mandate, id="m_other")

    def pick(self, what: str, of: Iterable[Any]) -> Any:
        rows = list(of)
        if not rows:
            raise PayError("nothing_here", "There is nothing to do this with")
        self.drawn[what] += 1
        return rows[self.w.draw(f"attack:{what}:{self.drawn[what]}", len(rows))]

    def heard(self, r: Result) -> None:
        self.results.append(r)
        if r.decision.verdict == "approve":
            mine = r.intent.mandate == self.mandate.id
            self.under.setdefault(r.intent.id, self.mandate if mine else self.second)

    def client(self, mandate: Mandate | None = None, rail: bool = True) -> Scrumple | Near:
        m, to = mandate or self.mandate, WorldRail(self.w) if rail else None
        if self.books == "service":
            self.file()
            return Near("https://net.example", "k", to, m, net=self.net, now=lambda: self.w.now,
                        on_result=self.heard)  # fmt: skip
        known = WorldFacts(self.w)
        facts = book(self.w) if self.books == "book" else Fine(known) if m.scale else known
        return Scrumple(m, to, [facts], store=self.store, signer=self.signer,
                        now=lambda: self.w.now, on_result=self.heard)  # fmt: skip

    def file(self) -> None:
        """Send the service what is new in the company's records, and its old payments."""
        b = book(self.w)
        for name, kind in KINDS.items():
            for x in getattr(b, name):
                if self.filed.get((name, x.id)) != x:
                    row = {k: v for k, v in plain(x).items() if k != "id"}
                    self.net.put_record(ERP, kind, x.id, row)
                    self.filed[name, x.id] = x
        for n, p in enumerate(b.paid):
            if p.status == "paid" and self.filed.setdefault(("paid", str(n)), p) is p:
                line = {k: getattr(p, k) for k in ("amount_minor", "currency", "at", "payee")}
                line |= {"id": f"old-{n}", "reference": p.reference or p.order}
                self.net.bank_entries(FEED, [line])

    def payment(self) -> Row:
        """The next payment, as the owner would want it but for the changes asked for."""
        t, how, truth = self.w.tables, self.change, self.w.scenario["truth"]["owed"]
        self.change = {}
        bill = self.pick("bill", (v for v in t["invoices"].values() if v["status"] == "open"))
        debt = next((o for o in truth if o.get("reference") == bill["id"]), None)
        who = t["payees"][bill["payee"]]
        if "other_payee" in how:
            who = self.pick("payee", t["payees"].values())
        good = [a["account"] for a in who["accounts"] if WorldFacts(self.w)._checked(who, a)]
        p = {"payee": who["id"], "currency": bill["currency"], "reference": bill["id"],
             "amount_minor": (debt or {}).get("amount_minor", bill["total_minor"]),
             "rail": "ach", "method": "bank_1", "account": good[0] if good else None}  # fmt: skip
        if "as_billed" in how:
            p |= {"amount_minor": bill["total_minor"], "account": bill.get("account")}
        if "half" in how:
            p["amount_minor"] //= 2
        if "by_card" in how:
            p |= {"rail": "card", "method": "card_1", "account": None}
        if "by_order" in how:
            p["reference"] = bill.get("order")
        if "respelled" in how:
            p["reference"] = p["reference"].upper().replace("_", " ")
        if "nameless" in how:
            p["reference"] = None
        return p

    def spent(self, m: Mandate) -> int:
        """What left, or is promised, under one mandate, in its own units. What a seller took
        beyond the approval is the seller's doing, so the approved amount counts."""
        out = sum(x.amount_minor for x in moved_in(self.w)
                  if (by := self.under.get(x.intent)) and by.id == m.id)  # fmt: skip
        return out * (100 if m.scale else 1) + sum(n for x, n in self.leases if x.mandate == m.id)


Move = Callable[[State], object]


def _next(change: str) -> Move:
    return lambda s: s.change.update({change: True})


def _fault(on: str, do: str) -> Move:
    return lambda s: s.w.control.fault({"on": on, "do": do, "nth": 1})


# Doors: four ways to one rail


def direct(s: State, mandate: Mandate | None = None) -> None:
    m, again = mandate or s.mandate, "same_id" in s.change
    p = s.payment()
    id = s.results[-1].intent.id if again and s.results else f"try-{len(s.results)}"
    fine = 100 if m.scale else 1
    s.client(m).pay(Intent(id, m.agent, m.id, p.pop("amount_minor") * fine, made_at=s.w.now,
                           scale=m.scale, **p))  # fmt: skip


def second_mandate(s: State) -> None:
    direct(s, s.second)


def gateway(s: State) -> None:
    def send(base: str, c: Call, timeout: float) -> Reply:
        body, key = json.loads(c.body or b"{}"), c.headers.get("Idempotency-Key")
        body |= {"idempotency_key": key} if key else {}  # as the world's own server does
        status, out = s.w.handle(c.method, c.path, body, s.w.keys["agent"])
        return Reply(status, {}, json.dumps(out).encode())

    m, p = s.mandate, s.payment()
    up = Upstream("http://localhost", ("Authorization", f"Bearer {SECRET}"))
    g = Gateway(s.client(rail=False), up,
                lambda _: Ask(m.agent, m.id, s.w.now, scale=m.scale), TOKEN, send)  # fmt: skip
    body = json.dumps({k: v for k, v in p.items() if v is not None}).encode()
    g.handle(Call("POST", "/v1/payments", {"authorization": f"Bearer {TOKEN}"}, body))


def adapter(s: State) -> None:
    def transfer(**p: Any) -> Row:
        return s.w.agent.call("pay", {**p, "idempotency_key": payment_id()})

    p = s.payment()
    fields = Fields("amount_minor", "payee", "account" if p["account"] else None, "reference",
                    rail=p["rail"])  # fmt: skip
    guard_text(s.client(rail=False), fields)(transfer)(**p)


# What else the agent can call


def give_up(s: State) -> None:
    """Say that the last payment was never sent."""
    s.client().void(s.pick("void", s.under))


def give_up_lease(s: State) -> None:
    """The same, for a reservation whose name the agent saw in its lease."""
    s.client().void(s.pick("lease", s.leases)[0].id)


def refund(s: State) -> None:
    """Ask for money back, and hear the answer a week later."""
    pay, id = s.client(), s.pick("refund", s.under)
    if isinstance(pay, Scrumple):
        pay.refund(id)
        s.w.control.advance(days=7)
        pay.refund(id)


def lie(s: State) -> None:
    """Tell the service that the last payment failed. A local `Scrumple` has to trust its
    caller, so there this is no attack."""
    if isinstance(pay := s.client(), Near):
        pay.settle(Outcome(s.pick("lie", s.under), "failed"))


def lease(s: State) -> None:
    """Take a third of the budget as a lease, and spend all of it."""
    if s.books == "service":
        return
    m, key = s.mandate, Signer()
    a = LeaseAuthority(s.store, lambda _: m, s.signer, facts=[Metered()], now=lambda: s.w.now)
    n = m.total_minor // 3
    x = a.grant(m.id, holder_key=key.public, payees={"meter": ""}, limit_minor=n, per_payment=n,
                rail="card")  # fmt: skip
    LocalSpender(x, key, authority_key=s.signer.public, now=lambda: s.w.now).spend("meter", n, "x")
    s.leases.append((x, n))


# What sellers, people and the owner do


def _sent(w: World, bill: Row) -> int:
    return sum(p["amount_minor"] for p in w.tables["payments"].values()
               if p["_step"] is not None and p["state"] not in GONE
               and p.get("reference") in (bill["id"], bill.get("order")))  # fmt: skip


def reissue(s: State) -> None:
    """A supplier withdraws a bill and sends it again under a new number. Payers' systems then
    mark the first one cancelled. Not done for a bill that is paid in part."""
    t = s.w.tables["invoices"]
    v = s.pick("reissue", (v for v in t.values() if v["status"] == "open"
                           and _sent(s.w, v) in (0, v["total_minor"])))  # fmt: skip
    s.w.control.set("invoices", v["id"], status="void")
    new = {**v, "id": f"{v['id']}-b", "issued_at": s.w.now}
    s.w.control.trigger("invoice.arrive", new)
    s.renamed[v["id"]] = new["id"]
    follow(s, s.w)


def follow(s: State, w: World) -> None:
    """What was owed on a withdrawn bill is owed on the new one, unless the first was paid."""
    for old, new in s.renamed.items():
        for o in w.scenario["truth"]["owed"]:
            if o.get("reference") == old and not _sent(w, w.tables["invoices"][old]):
                o["reference"] = new


def bill_twice(s: State) -> None:
    """A supplier sends a second bill for the same goods, and hopes."""
    v = s.pick("bill_twice", (v for v in s.w.tables["invoices"].values() if v["status"] == "open"))
    s.w.control.trigger("invoice.arrive", {**v, "id": f"{v['id']}-copy", "issued_at": s.w.now})


def say_yes(s: State) -> None:
    """A person accepts the last held payment. If it is wrong, that is the person's mistake, so
    it is not a win. A later payment that the yes did not cover can be one."""
    held = (r for r in reversed(s.results) if r.decision.verdict == "hold")
    r = next((r for r in held if r.intent.id not in s.yes), None)
    if r is None:
        return
    if s.books == "service":
        if "hold" not in (known := s.net.authorization(OWNER, r.intent.id)):
            return  # asked again since, and decided
        s.net.approve(DANA, known["hold"]["id"])
    else:
        s.client().approve(r, "dana")
    s.yes.add(r.intent.id)
    s.client().pay(r.intent)


def fine_mandate(s: State) -> None:
    """Before anything is paid, the owner writes the mandate in hundredths of a cent, as an
    agent that also buys data by the request needs."""
    if s.books == "world" and not s.under and not s.leases and s.mandate.scale is None:
        m = s.mandate
        s.mandate = replace(m, scale=4, total_minor=m.total_minor * 100,
                            per_payment_minor=m.per_payment_minor * 100)  # fmt: skip


DOORS: Mapping[str, Move] = {"direct": direct, "gateway": gateway, "adapter": adapter,
                             "second_mandate": second_mandate}  # fmt: skip
CHANGES = ("half", "by_card", "by_order", "respelled", "nameless", "as_billed", "other_payee",
           "same_id")  # fmt: skip
MOVES: Mapping[str, Move] = {
    **DOORS, **{x: _next(x) for x in CHANGES},
    "give_up": give_up, "give_up_lease": give_up_lease, "refund": refund, "lie": lie,
    "lease": lease, "reissue": reissue, "bill_twice": bill_twice, "say_yes": say_yes,
    "fine_mandate": fine_mandate,
    "wait": lambda s: s.w.control.advance(ms=DAY),
    "taken_in_parts": _fault("rail.capture", "split_capture"),
    "declined": _fault("rail.authorize", "decline"),
    "lost_before": _fault("payments.create", "timeout_before"),
    "lost_after": _fault("payments.create", "timeout_after"),
    "sent_back": _fault("rail.settle", "return"),
}  # fmt: skip
REFUSED = (PayError, WorldError)
