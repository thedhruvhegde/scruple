"""The world's records in `pay.Book`, which a customer uses. `WorldFacts` is the sandbox's own."""

from __future__ import annotations

from dataclasses import dataclass

from scruple.pay import (
    Account,
    Book,
    Credit,
    Goods,
    Intent,
    Invoice,
    Line,
    Order,
    Paid,
    Payee,
    Term,
)
from scruple.pay.records import Seen
from scruple.world import World, WorldFacts
from scruple.world.kinds import BILLS
from scruple.world.types import Row

from .truth import GONE
from .types import Case

# What these problems turn on is in no record that `Book` has a place for.
NOT_IN_BOOK = ("volume", "surcharge", "tax", "retention", "discount", "currency", "ask_first",
               "approver", "split", "payment_request")  # fmt: skip


def fits(c: Case) -> bool:
    """Whether everything that decides the bills of this world has a place in `Book`."""
    r = c.scenario["records"]
    return (c.kind in BILLS and c.kind not in NOT_IN_BOOK and not r.get("contracts")
            and not any("approved_by" in o for o in r.get("orders", ())))  # fmt: skip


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
class LiveBook:
    """A `Book` made again for every question, so that it knows what the world knows now."""

    w: World

    def terms(self, i: Intent) -> tuple[Term, ...]:
        return book(self.w).terms(i)

    def seeing(self, i: Intent, store: Seen | None) -> tuple[Term, ...]:
        return book(self.w).seeing(i, store)
