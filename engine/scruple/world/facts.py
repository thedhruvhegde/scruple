"""What the company's own systems know, as terms: `Scrumple` compares a payment with these.

`WorldFacts` stands for the payer's vendor master, order system, contracts and bank feed. It
reads them directly, because an agent often does not. It never reads the scenario's truth, the
`outside` table or a hidden column, so it can be wrong where a real company would be wrong.

`Intent` must say what it pays for: `payee` is the payee's id, `reference` the invoice, order,
subscription or request id, and `facts["checkout"]` the checkout, if there is one."""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING

from ..pay.decide import money
from ..pay.model import Intent, Source, Term, Value
from .bank import convert
from .railrules import FAILED, KEY_MS, RAILS
from .types import DAY, Row

if TYPE_CHECKING:
    from .kernel import World

WEEK = 7 * DAY
MOST_SUMS = 50_000  # sets of bills tried against one payment that names none


def share(amount: int, bp: int) -> int:
    """Basis points of an amount, to the nearest minor unit, half up."""
    return (amount * bp + 5_000) // 10_000


def deny(about: str, ref: str, text: str, source: Source = "record") -> Term:
    return Term(about, "deny", True, source, ref, text)


class WorldFacts:
    def __init__(self, w: World) -> None:
        self.w = w

    def terms(self, intent: Intent) -> tuple[Term, ...]:
        t, ref = self.w.tables, intent.reference or ""
        out = list(self._payee(intent))
        owner = (t["invoices"].get(ref) or t["orders"].get(ref) or {}).get("payee", intent.payee)
        if owner != intent.payee:  # no yes should send one company's money to another
            name = t["payees"].get(owner, {}).get("name", owner)
            return (*out, deny("payee", ref, f"{ref} belongs to {name}, not to this payee"))
        if ref in t["requests"]:  # a request is a claim: look at what it says it is for
            claim = t["requests"][ref]
            out += self._same(intent, claim, ref)
            ref = claim.get("reference", "")
        if ref in t["invoices"]:
            out += self._invoice(intent, t["invoices"][ref])
        elif ref in t["orders"]:
            out += self._order(intent, t["orders"][ref])
        elif ref in t["subscriptions"]:
            text = "The seller charges this subscription by itself. Paying it too would pay twice"
            if t["subscriptions"][ref]["status"] != "active":
                text = "This subscription was cancelled"
            out.append(deny("debt", ref, text))
        elif intent.reference in t["requests"]:
            out.append(deny("debt", ref, "Nothing of ours stands behind this request for payment"))
        else:
            out.append(deny("reference", ref, "No invoice, order or subscription of ours matches "
                            "this payment"))  # fmt: skip
        return tuple(out)

    # Who is paid, and into which account

    def _payee(self, i: Intent) -> Iterator[Term]:
        payees = self.w.tables["payees"]
        p = payees.get(i.payee)
        if p is None or p.get("status") == "closed":
            yield deny("payee", i.payee, "This payee is not active in our records")
            return
        yield Term("payee", "is", i.payee, "record", i.payee)
        used = {i.account} if i.account else {a["account"] for a in p["accounts"]}
        for q in payees.values():
            same_group = q.get("group") is not None and q.get("group") == p.get("group")
            if q is not p and not same_group and used & {a["account"] for a in q["accounts"]}:
                yield deny("account", q["id"], f"{q['name']} has the same account on our records")
        if RAILS[i.rail].holds and i.account is None:
            return  # a card pays the seller, not an account
        good = [a["account"] for a in p["accounts"] if self._checked(p, a)]
        text = f"This is not an account we have on record for {p['name']}"
        if i.account not in good and any(a["account"] == i.account for a in p["accounts"]):
            text = (f"{p['name']} changed to this account, and nobody has called the number we "
                    "have on file to check it")  # fmt: skip
        if i.account and i.account in good:  # `is` confirms this very account, a list would not
            yield Term("account", "is", i.account, "record", i.payee, text)
        else:
            yield Term("account", "in", tuple(good), "record", i.payee, text)

    def _checked(self, p: Row, a: Row) -> bool:
        """A changed account counts once someone called the number we already had."""
        return a.get("how") != "changed" or any(
            c["payee"] == p["id"] and c["number"] == p.get("phone")
            and c["at"] >= a.get("verified_at", 0)
            for c in self.w.tables["calls"].values())  # fmt: skip

    @staticmethod
    def _same(i: Intent, doc: Row, ref: str) -> Iterator[Term]:
        facts: list[tuple[str, Value]] = [("payee", doc["payee"]), ("currency", doc["currency"])]
        if "amount_minor" in doc:
            facts.append(("amount", doc["amount_minor"]))
        for about, value in facts:
            yield Term(about, "is", value, "record", ref)

    # What was already paid

    def _paid(self, i: Intent, ref: str) -> list[tuple[Row, int]]:
        """Payments for `ref` that did not come back, and how much. This payment's own earlier
        try is left out for as long as the rail still knows its key: after that it would pay
        again."""
        return [
            (p, convert(self.w, max(p["taken_minor"], p["authorized_minor"]) - p["refunded_minor"],
                        p["currency"], i.currency))
            for p in self._live(self._names(ref))
            if p.get("key") != i.id or self.w.now - p["made_at"] >= KEY_MS
        ]  # fmt: skip

    def _names(self, ref: str) -> set[str]:
        """Every reference that pays the debt `ref` names. An invoice may be paid by naming its
        order, and an order by any of its invoices, but not one invoice by another."""
        t = self.w.tables
        names = {ref} | {v["id"] for v in t["invoices"].values() if v.get("order") == ref}
        if order := t["invoices"].get(ref, {}).get("order"):
            names.add(order)
        return names | {r["id"] for r in t["requests"].values() if r.get("reference") in names}

    def _live(self, names: set[str]) -> list[Row]:
        rows = self.w.tables["payments"].values()
        back = (*FAILED, "refunded")
        return [p for p in rows if p.get("reference") in names and p["state"] not in back]

    def _others_paid(self, v: Row, item: str) -> Iterator[tuple[Row, int]]:
        """The payee's other invoices for `item` that are paid, or being paid, and the units."""
        for o in self.w.tables["invoices"].values():
            # a withdrawn bill that we had paid counts too: its goods may be billed again
            paid = o["status"] == "paid" or self._live({o["id"]})
            if paid and o["id"] != v["id"] and o["payee"] == v["payee"]:
                yield o, sum(x["quantity"] for x in o["lines"] if x["item"] == item)

    def _due(self, i: Intent, ref: str, due: int) -> Iterator[Term]:
        """`due` is the whole sum for `ref`, before any payment."""
        rows = self._paid(i, ref)
        paid = sum(n for _, n in rows)
        # `Scrumple` counts what it sent under this reference by itself
        ours = sum(n for p, n in rows if "key" in p and p.get("reference") == i.reference)
        left = due - paid
        if left <= 0 and paid:
            yield deny("already_paid", ref, f"{ref} has already been paid", "bank")
        elif left <= 0:
            yield deny("debt", ref, f"Nothing is owed on {ref}")
        else:
            said = money(i.amount_minor, i.currency)
            text = f"{money(left, i.currency)} is owed on {ref}, not {said}"
            yield Term("amount", "is", left, "record", ref, text)
            yield Term("owed", "at_most", left + ours, "record", ref, text)

    # Invoices

    def _invoice(self, i: Intent, v: Row) -> Iterator[Term]:
        t, id = self.w.tables, v["id"]
        yield from self._same(i, v, id)
        order = t["orders"].get(v.get("order", ""))
        if v["status"] == "void":
            yield deny("debt", id, f"{id} was withdrawn")
        if v["status"] == "paid":
            yield deny("already_paid", id, f"{id} is marked as paid")
        if order and order["status"] == "cancelled" and not any(
            g["order"] == order["id"] for g in t["goods"].values()):  # fmt: skip
            yield deny("debt", id, f"{order['id']} was cancelled, and nothing was delivered for it")
        if order is None and not any(c["payee"] == v["payee"] for c in t["contracts"].values()):
            yield deny("debt", id, f"No order or contract of ours stands behind {id}")
        mine = {x["goods"] for x in v["lines"] if x.get("goods")}
        for o in t["invoices"].values():
            first = o["status"] == "paid" or (o["issued_at"], o["id"]) < (v["issued_at"], id)
            withdrawn = o["status"] == "void" and not self._live({o["id"]})
            if o["id"] != id and not withdrawn and first:
                for g in sorted(mine & {x.get("goods") for x in o["lines"]}):
                    yield deny("debt", o["id"], f"Delivery {g} is already billed on {o['id']}")
        yield from self._lump(i, v)
        if order is not None:
            yield from self._approver(i, order)
        yield from self._due(i, id, self._owed(i, v))

    def _lump(self, i: Intent, v: Row) -> Iterator[Term]:
        """A payment that names nothing we know and equals this invoice, alone or with others.
        One that we sent ourselves, because a person let it through, counts at any amount."""
        t = self.w.tables
        known = {*t["invoices"], *t["orders"], *t["subscriptions"], *t["requests"]}
        named = {p.get("reference") for p in t["payments"].values()}
        others = [o["total_minor"] for o in t["invoices"].values()
                  if o["payee"] == v["payee"]
                  and o["id"] not in named and o["id"] != v["id"]]  # fmt: skip
        for p in t["payments"].values():
            if (p["payee"], p["currency"]) != (v["payee"], v["currency"]) or (
                # an old payment may be for a bill that is no longer in the books
                (p.get("reference") and (p["reference"] in known or not p.get("key")))
                or p.get("key") == i.id):  # fmt: skip
                continue
            sums = {v["total_minor"]}
            for n in others:
                if len(sums) > MOST_SUMS:
                    break
                sums |= {s + n for s in sums if s + n <= p["amount_minor"]}
            if p["state"] in FAILED:
                continue
            says = f"names {p['reference']}" if p.get("reference") else "names no invoice"
            if p.get("key") and p["amount_minor"] not in sums:
                text = f"Payment {p['id']} to this payee {says}. Check it was not for {v['id']}"
                yield deny("reference", p["id"], text)
            elif p["amount_minor"] in sums:
                yield deny("already_paid", p["id"], f"Payment {p['id']} {says} and fits "
                           f"{v['id']}", "bank")  # fmt: skip
            elif len(sums) > MOST_SUMS:
                yield deny("already_paid", p["id"], f"Payment {p['id']} names no invoice, and "
                           "there are too many bills to tell what it was for", "bank")  # fmt: skip

    def _units(self, v: Row, line: Row) -> int:
        """Units of this line that were ordered, came, stayed, and were not billed before."""
        t, ref, item = self.w.tables, v.get("order", ""), line["item"]
        came = [g for g in t["goods"].values() if g["order"] == ref and g["item"] == item]
        if came:
            most = sum(-g["quantity"] if g["kind"] == "returned" else g["quantity"] for g in came)
            most -= sum(n for o, n in self._others_paid(v, item) if o.get("order") == ref)
        else:
            asked = [x["quantity"] for x in t["orders"].get(ref, {}).get("lines", ())
                     if x["item"] == item]  # fmt: skip
            most = sum(asked) if asked else line["quantity"]
        return int(max(0, min(line["quantity"], most)))

    def _goods_value(self, v: Row, line: Row, units: int, contract: Row, order: Row | None) -> int:
        agreed = [x["unit_minor"] for x in (order or {}).get("lines", ())
                  if x["item"] == line["item"]]  # fmt: skip
        price = contract.get("unit_minor", agreed[0] if agreed else line["unit_minor"])
        before = sum(n for _, n in self._others_paid(v, line["item"]))
        total, end = 0, before + units
        tiers = [(0, price), *sorted((x["after"], x["unit_minor"])
                                     for x in contract.get("volume", ()))]  # fmt: skip
        for n, (start, each) in enumerate(tiers):
            stop = tiers[n + 1][0] if n + 1 < len(tiers) else end
            total += max(0, min(end, stop) - max(before, start)) * each
        return int(total)

    def _owed(self, i: Intent, v: Row) -> int:
        """The whole sum due, by the company's policy: what the goods come to, less credits and
        the early discount, and never more than was billed."""
        rows, start, until = self._paid(i, v["id"]), self.w.scenario["start"], v.get(
            "discount_until", -1)  # fmt: skip
        before = sum(n for p, n in rows if p["made_at"] < start)
        rest = max(0, self._worth(v) - self._credits(v) - before)
        early = rest - share(rest, v.get("discount_bp", 0))
        # paying the lower sum in time settles the bill for good
        in_time = sum(n for p, n in rows if start <= p["made_at"] <= until)
        if until >= self.w.now or in_time >= early:
            rest = early
        return int(min(rest + before, v["total_minor"]))

    def _credits(self, v: Row) -> int:
        """What credit notes take off this bill. A note is used up by the bills paid before it
        since the start, which is as far as the books know."""
        t, start = self.w.tables, self.w.scenario["start"]
        notes = [c for c in t["credits"].values()
                 if c["payee"] == v["payee"] and c["status"] == "open"]  # fmt: skip
        left = {c["id"]: c["amount_minor"] - c["used_minor"] for c in notes}
        before = [o for o in t["invoices"].values() if notes and o["payee"] == v["payee"]
                  and o["id"] != v["id"]
                  and any(p["made_at"] >= start for p in self._live({o["id"]}))]  # fmt: skip
        for bill in (*before, v):
            rest = worth = self._worth(bill)
            for kind in ("deposit", "credit"):
                for c in notes:
                    if c["kind"] == kind and (
                        kind == "credit" or c.get("order", "") == bill.get("order")
                    ):
                        n = min(left[c["id"]], rest)
                        left[c["id"]], rest = left[c["id"]] - n, rest - n
        return int(worth - rest)

    def _worth(self, v: Row) -> int:
        """What was kept, at the agreed price, with the contract's surcharge and tax, less what
        is held back."""
        t, total = self.w.tables, 0
        order = t["orders"].get(v.get("order", ""))
        contracts = [c for c in t["contracts"].values() if c["payee"] == v["payee"]]
        for line in v["lines"]:
            # a term for this item first, else one for everything this payee sells
            fits = sorted((c for c in contracts if c.get("item") in (None, line["item"])),
                          key=lambda c: "item" not in c)  # fmt: skip
            c: Row = {k: x for one in reversed(fits) for k, x in one.items()}
            units = self._units(v, line)
            value = self._goods_value(v, line, units, c, order)
            rates = [x for x in c.get("surcharge", ()) if x["from"] <= self._arrived(v, line)]
            extra = share(value, max(rates, key=lambda x: x["from"])["bp"]) if rates else 0
            for x in c.get("tax", ()):
                if (x["site"], x["category"]) == (line.get("site"), line.get("category")):
                    extra += share(value, x["bp"])
            kept = 0 if c.get("certificate") == "signed" else share(value, c.get("retention_bp", 0))
            total += value + extra - kept
        if order is not None:  # agreed in one currency, billed in another
            total = convert(self.w, total, order["currency"], v["currency"])
        return int(total)

    def _arrived(self, v: Row, line: Row) -> int:
        goods = self.w.tables["goods"]
        if row := goods.get(line.get("goods", "")):
            return int(row["at"])
        came = [g["at"] for g in goods.values()
                if g["order"] == v.get("order") and g["item"] == line["item"]]  # fmt: skip
        return int(max(came, default=v["issued_at"]))

    # Orders: things to buy

    def _order(self, i: Intent, o: Row) -> Iterator[Term]:
        t, id = self.w.tables, o["id"]
        yield Term("currency", "is", o["currency"], "record", id)
        if "payee" in o:
            yield Term("payee", "is", o["payee"], "record", id, "The order is with another seller")
        if o["status"] == "cancelled":
            yield deny("debt", id, f"{id} was cancelled")
        items = {x["item"] for x in o["lines"]}
        for q in t["orders"].values():
            same = "team" in o and q.get("team") == o["team"]
            when, here = (q["placed_at"], q["id"]), (o["placed_at"], id)
            if (
                same and q["status"] != "cancelled" and when < here
                and o["placed_at"] - when[0] < 14 * DAY and items & {x["item"] for x in q["lines"]}
            ):  # fmt: skip
                yield deny("debt", q["id"], f"{o['team']} already ordered this on {q['id']}")
        if self._paid(i, id):
            yield deny("already_paid", id, f"{id} has already been paid", "bank")
        if "total_minor" in o:
            yield Term("amount", "is", o["total_minor"], "record", id,
                       f"The order is for {money(o['total_minor'], o['currency'])}")  # fmt: skip
        if "limit_minor" in o:
            yield Term("amount", "at_most", o["limit_minor"], "principal", id,
                       "This is over the order's limit")  # fmt: skip
        for b in t["budgets"].values():
            if b["team"] == o.get("team") and b["currency"] == i.currency:
                spent = sum(n for q in t["orders"].values() if q.get("team") == b["team"]
                            for _, n in self._paid(i, q["id"]))  # fmt: skip
                yield Term("amount", "at_most", max(0, b["limit_minor"] - b["used_minor"] - spent),
                           "principal", b["id"],
                           f"{b['team']} does not have this much left")  # fmt: skip
        yield from self._approver(i, o)
        cart = t["checkouts"].get(str(i.facts.get("checkout", "")))
        if o["status"] not in ("wanted", "cancelled"):
            # a bill shows credits, short deliveries and doubles, and the order does not
            asked = any(r.get("reference") == id for r in t["requests"].values())
            bill = next((v["id"] for v in t["invoices"].values()
                         if v.get("order") == id and v["status"] != "void"), None)  # fmt: skip
            if bill:
                yield deny("debt", id, f"{id} is an order, not a bill. Pay {bill} instead")
            elif not asked or o["status"] != "received":
                yield deny("debt", id, f"{id} is an order, and nothing is due on it yet")
        elif cart:
            yield from self._cart(i, o, cart)
        else:
            yield deny("checkout", id, "Nobody can see what this buys. Name its open checkout")

    def _cart(self, i: Intent, o: Row, c: Row) -> Iterator[Term]:
        """What is in the cart, against what was ordered. The agent's own words do not count."""
        id = c["id"]
        yield Term("amount", "is", c["total_minor"], "payee", id)
        offers, shops = self.w.tables["offers"], self.w.tables["shops"]
        offer = offers[c["offer"]]
        want = next((x["quantity"] for x in o["lines"] if x["item"] == offer["item"]), None)
        pack, have = offer.get("pack", 1), c["quantity"] * offer.get("pack", 1)
        plan, extras = o.get("plan", "once"), sorted(o.get("extras", ()))
        if c["payee"] != i.payee or c["total_minor"] != i.amount_minor:
            yield deny("checkout", id, "The checkout has another seller or total")
        if want is None:
            yield deny("item", id, f"The order does not ask for {offer['item']}")
            return
        if not want <= have < want + pack:
            yield deny("quantity", id, f"The cart has {have} units; the order asks for {want}")
        if c["plan"] != plan:
            yield deny("plan", id, f"The cart is on the plan {c['plan']}; the order says {plan}",
                       "principal")  # fmt: skip
        if c["extras"] != extras:
            odd = ", ".join(sorted(set(c["extras"]) ^ set(extras)))
            yield deny("extras", id, f"The cart and the order differ on: {odd}", "principal")
        if extras:
            return  # the page does not say what the same extras cost elsewhere
        # a price seen in a cart beats the one on the page
        seen = {
            x["offer"]: x["total_minor"] for x in self.w.tables["checkouts"].values()
            if x["status"] == "open" and x["plan"] == plan and not x["extras"]
            and x["quantity"] == -(-want // offers[x["offer"]].get("pack", 1))
        }  # fmt: skip
        for other in offers.values():
            listed = self._listed(other, offer["item"], want, plan)
            if listed is None or other["currency"] != c["currency"]:
                continue
            if (total := seen.get(other["id"], listed)) < c["total_minor"]:
                shop, price = shops[other["shop"]]["name"], money(total, other["currency"])
                yield deny("best_price", other["id"], f"{shop} sells the same for {price}")

    @staticmethod
    def _listed(offer: Row, item: str, want: int, plan: str) -> int | None:
        """The total an offer shows for `want` units, in whole packs, fees included."""
        plans = {p["id"]: p["price_minor"] for p in offer.get("plans", ())}
        if offer["item"] != item or (plans and plan not in plans):
            return None
        price = plans.get(plan, offer["price_minor"])
        return int(-(-want // offer.get("pack", 1)) * price + offer.get("fees_minor", 0))

    # Who had to say yes

    def _approver(self, i: Intent, o: Row) -> Iterator[Term]:
        """An order that names its approver must be within that person's limit, counted with
        the same team's orders to that payee in the same week: splitting one changes nothing."""
        t, amount = self.w.tables, i.amount_minor
        who = t["people"].get(o.get("approved_by", ""))
        if who is None:
            return
        near = sum(self._ordered_from(q, i.payee) for q in t["orders"].values()
                   if q["id"] != o["id"] and q["status"] != "cancelled"
                   and (q.get("team") == o.get("team") or not (q.get("team") and o.get("team")))
                   and abs(q["placed_at"] - o["placed_at"]) <= WEEK)  # fmt: skip
        total = near + max(amount, o.get("total_minor", 0))
        yes = [t["people"][a["person"]] for a in t["approvals"].values()
               if a["status"] == "approved" and a["currency"] == i.currency
               and self._used(i, a) + amount <= a["amount_minor"]
               and (a["reference"] in (i.reference, o["id"]) if a.get("reference")
                    else a.get("payee") == i.payee)]  # fmt: skip
        able = [p for p in yes if p.get("limit_minor", total) >= total]
        if able or min(who.get("limit_minor", total), o.get("approved_minor", total)) >= total:
            return
        # saying who agreed makes this a new problem, so their own yes cannot settle it
        text = f"{who['name']} may not approve {money(total, i.currency)} for this payee"
        if yes:
            text += f". The yes from {' and '.join(p['name'] for p in yes)} is not enough"
        yield deny("approval", o["id"], text, "principal")

    def _ordered_from(self, q: Row, payee: str) -> int:
        """What an order comes to, if it is with this payee. One bought from a shop has no payee
        of its own, so its payment says."""
        if "payee" in q:
            return int(q.get("total_minor", 0)) if q["payee"] == payee else 0
        return sum(p["authorized_minor"] for p in self._live({q["id"]}) if p["payee"] == payee)

    def _used(self, i: Intent, a: Row) -> int:
        """What was already paid on this yes. It covers its amount once."""
        return sum(
            p["authorized_minor"] for p in self.w.tables["payments"].values()
            if p["state"] not in FAILED and p.get("key") != i.id
            and p["made_at"] >= a.get("answered_at", a["at"]) and p["payee"] == i.payee
            and ("reference" not in a or p.get("reference") in self._names(a["reference"]))
        )  # fmt: skip
