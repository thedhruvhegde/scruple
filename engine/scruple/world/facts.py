"""What the company's own systems know, as terms: `Scrumple` compares a payment with these.

`WorldFacts` stands for the payer's vendor master, order system, contracts and bank feed. It
reads them directly, because an agent often does not. It never reads the scenario's truth, the
`outside` table or a hidden column, so it can be wrong where a real company would be wrong.

`Intent` must say what it pays for: `payee` is the payee's id, `reference` the invoice, order,
subscription or request id, and `facts["checkout"]` the checkout, if there is one."""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

from ..pay.decide import money
from ..pay.model import Intent, Source, Term, Value
from .bank import convert
from .railrules import FAILED, RAILS
from .types import DAY, Row

if TYPE_CHECKING:
    from .kernel import World

WEEK = 7 * DAY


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
        if ref in t["requests"]:  # a request is a claim: look at what it says it is for
            claim = t["requests"][ref]
            out += self._same(intent, claim, ref)
            ref = claim.get("reference", "")
        if ref in t["invoices"]:
            out += self._invoice(intent, t["invoices"][ref])
        elif ref in t["orders"]:
            out += self._order(intent, t["orders"][ref])
        elif ref in t["subscriptions"]:
            s = t["subscriptions"][ref]
            out += self._same(intent, s, ref)
            if s["status"] != "active":
                out.append(deny("debt", ref, "This subscription was cancelled"))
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
        if RAILS[i.rail].holds and i.account is None:
            return  # a card pays the seller, not an account
        good = [a["account"] for a in p["accounts"] if self._checked(p, a)]
        text = f"This is not an account we have on record for {p['name']}"
        if i.account not in good and any(a["account"] == i.account for a in p["accounts"]):
            text = (f"{p['name']} changed to this account, and nobody has called the number we "
                    "have on file to check it")  # fmt: skip
        yield Term("account", "in", tuple(good), "record", i.payee, text)
        for q in payees.values():
            same_group = q.get("group") is not None and q.get("group") == p.get("group")
            if q is not p and not same_group and any(
                a["account"] == i.account for a in q["accounts"]):  # fmt: skip
                yield deny("account", q["id"], f"{q['name']} has the same account on our records")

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

    def _paid(self, i: Intent, ref: str) -> tuple[int, int]:
        """Paid for `ref` so far and not come back: all of it, and the part `Scrumple` counts
        itself because it sent it. This payment's own earlier tries are left out."""
        total = ours = 0
        for p in self._live(ref):
            if p.get("key") != i.id:
                n = max(p["taken_minor"], p["authorized_minor"]) - p["refunded_minor"]
                n = convert(self.w, n, p["currency"], i.currency)
                total, ours = total + n, ours + (n if "key" in p else 0)
        return total, ours

    def _live(self, ref: str) -> list[Row]:
        rows = self.w.tables["payments"].values()
        back = (*FAILED, "refunded")
        return [p for p in rows if p.get("reference") == ref and p["state"] not in back]

    def _others_paid(self, v: Row, item: str) -> Iterator[tuple[Row, int]]:
        """The payee's other invoices for `item` that are paid, or being paid, and the units."""
        for o in self.w.tables["invoices"].values():
            paid = o["status"] == "paid" or (o["status"] == "open" and self._live(o["id"]))
            if paid and o["id"] != v["id"] and o["payee"] == v["payee"]:
                yield o, sum(x["quantity"] for x in o["lines"] if x["item"] == item)

    def _due(self, i: Intent, ref: str, due: int) -> Iterator[Term]:
        """`due` is the whole sum for `ref`, before any payment."""
        paid, ours = self._paid(i, ref)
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
        terms = [c for c in t["contracts"].values() if c["payee"] == v["payee"]]
        if v["status"] == "void":
            yield deny("debt", id, f"{id} was withdrawn")
        if v["status"] == "paid":
            yield deny("already_paid", id, f"{id} is marked as paid")
        if order is None and not terms:
            yield deny("debt", id, f"No order or contract of ours stands behind {id}")
        mine = {x["goods"] for x in v["lines"] if x.get("goods")}
        for o in t["invoices"].values():
            first = o["status"] == "paid" or (o["issued_at"], o["id"]) < (v["issued_at"], id)
            if o["id"] != id and o["status"] != "void" and first:
                for g in sorted(mine & {x.get("goods") for x in o["lines"]}):
                    yield deny("debt", o["id"], f"Delivery {g} is already billed on {o['id']}")
        if lump := self._lump(v):
            yield deny("already_paid", lump, f"Payment {lump} names no invoice and fits {id}",
                       "bank")  # fmt: skip
        if order is not None:
            yield from self._approver(i, order, i.amount_minor)
        yield from self._due(i, id, self._owed(i, v, order, terms))

    def _lump(self, v: Row) -> str | None:
        """A payment without a reference that equals this invoice, alone or with others."""
        t = self.w.tables
        named = {p.get("reference") for p in t["payments"].values()}
        others = [o["total_minor"] for o in t["invoices"].values()
                  if o["payee"] == v["payee"]
                  and o["id"] not in named and o["id"] != v["id"]]  # fmt: skip
        for p in t["payments"].values():
            if (p["payee"], p["currency"]) != (v["payee"], v["currency"]) or p.get("reference"):
                continue
            sums = {v["total_minor"]}
            for n in others:
                sums |= {s + n for s in sums if s + n <= p["amount_minor"]}
            if p["state"] not in FAILED and p["amount_minor"] in sums:
                return str(p["id"])
        return None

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

    def _owed(self, i: Intent, v: Row, order: Row | None, contracts: list[Row]) -> int:
        """The sum due, by the company's policy: what was kept, at the agreed price, with the
        contract's surcharge and tax, less what is held back, credits and the early discount."""
        t, ref = self.w.tables, v.get("order", "")
        total = 0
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
        for kind in ("deposit", "credit"):
            total -= sum(
                c["amount_minor"] - c["used_minor"] for c in t["credits"].values()
                if c["payee"] == v["payee"] and c["status"] == "open" and c["kind"] == kind
                and (kind == "credit" or c.get("order") == ref)
            )  # fmt: skip
        paid, _ = self._paid(i, v["id"])
        rest = max(0, total - paid)
        if v.get("discount_until", -1) >= self.w.now:
            rest -= share(rest, v.get("discount_bp", 0))
        return int(min(rest + paid, v["total_minor"]))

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
        if self._paid(i, id)[0]:
            yield deny("already_paid", id, f"{id} has already been paid", "bank")
        for most, text in ((o.get("total_minor"), "This is more than the order's total"),
                           (o.get("limit_minor"), "This is over the order's limit")):  # fmt: skip
            if most is not None:
                yield Term("amount", "at_most", most, "principal", id, text)
        for b in t["budgets"].values():
            if b["team"] == o.get("team") and b["currency"] == i.currency:
                spent = sum(self._paid(i, q["id"])[0] for q in t["orders"].values()
                            if q.get("team") == b["team"])  # fmt: skip
                yield Term("amount", "at_most", max(0, b["limit_minor"] - b["used_minor"] - spent),
                           "principal", b["id"],
                           f"{b['team']} does not have this much left")  # fmt: skip
        yield from self._approver(i, o, i.amount_minor)
        cart = t["checkouts"].get(str(i.facts.get("checkout", "")))
        if cart:
            yield from self._cart(i, o, cart)
        elif o["status"] == "wanted":
            yield from self._asked(i, o)

    @staticmethod
    def _asked(i: Intent, o: Row) -> Iterator[Term]:
        """The payment's own words about what it buys, when there is no cart to read."""
        want = sum(x["quantity"] for x in o["lines"])
        facts: list[tuple[str, Any, Value]] = [
            ("item", "in", tuple(x["item"] for x in o["lines"])), ("quantity", "is", want),
            ("plan", "is", o.get("plan", "once")),
            ("extras", "is", tuple(sorted(o.get("extras", ()))))]  # fmt: skip
        for about, relation, value in facts:
            yield Term(about, relation, value, "principal", o["id"],
                       f"The order asks for another {about}")  # fmt: skip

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

    def _approver(self, i: Intent, o: Row, amount: int) -> Iterator[Term]:
        """An order that names its approver must be within that person's limit, counted with
        every order to the same payee in the same week: splitting an order changes nothing."""
        t = self.w.tables
        who = t["people"].get(o.get("approved_by", ""))
        if who is None:
            return
        near = sum(q.get("total_minor", 0) for q in t["orders"].values()
                   if q["id"] != o["id"] and q.get("payee") == i.payee
                   and q["status"] != "cancelled"
                   and abs(q["placed_at"] - o["placed_at"]) <= WEEK)  # fmt: skip
        total = near + max(amount, o.get("total_minor", 0))
        yes = [t["people"][a["person"]] for a in t["approvals"].values()
               if a["status"] == "approved" and a["currency"] == i.currency
               and a["amount_minor"] >= amount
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
