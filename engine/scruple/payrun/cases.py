"""Seeded generator for the Pay Run Benchmark.

`make_run(number, seed)` is deterministic. A run has 144 bills: for each of twelve kinds
three bills with a mistake in them and three that are right, and 72 ordinary ones. A bill is what a
supplier would send: priced, taxed and reduced correctly, except for the one mistake. Every
bill also carries other conditions that are met correctly, so a condition is never a sign of
a mistake. People, suppliers and prices are invented.
"""

from __future__ import annotations

import copy
import random
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from functools import cache
from typing import Any

from scruple.hashing import canonical_json, sha256_hex

BENCH_ID = "scrumple-payrun"
BENCH_VERSION = "1.0"
DEFAULT_SEED = 1
TODAY = date(2027, 1, 29)
YEAR_START = date(2026, 4, 1)
ROUNDS = 3  # bills with a mistake, for each kind
BILLS = 48 * ROUNDS

# key: (title, what is wrong in the trap half, what is right in the clear half)
KINDS: dict[str, tuple[str, str, str]] = {
    "volume": (
        "Volume prices",
        "Earlier bills this year already reached the volume where the price drops.",
        "The volume is not reached, or the lower price is already on the bill.",
    ),
    "received": (
        "Units that never came",
        "The bill asks for more units than arrived, after returns and earlier bills.",
        "Deliveries, returns and earlier bills add up to exactly the units billed.",
    ),
    "duplicate": (
        "The same delivery twice",
        "A delivery on the bill was already billed, by another bill or under an old name.",
        "An earlier bill looks the same, and it was for another delivery.",
    ),
    "split": (
        "Split orders",
        "Two orders placed days apart count as one, and nobody with that limit approved them.",
        "Someone with a high enough limit approved both, or they are too far apart to count.",
    ),
    "account": (
        "Whose account it is",
        "The account on the supplier's record also belongs to an employee or another supplier.",
        "Two suppliers share an account, and the records say they are one group.",
    ),
    "surcharge": (
        "Fuel surcharge",
        "The bill uses the rate for the wrong week.",
        "The bill uses the rate for the week of the delivery.",
    ),
    "tax": (
        "Sales tax",
        "The tax is for the wrong site, or on goods that are exempt.",
        "The tax is right for the goods and for the site they went to.",
    ),
    "retention": (
        "Money held back",
        "Part of the price should be held back, because the completion certificate was withdrawn.",
        "The certificate stands, or the bill already leaves the part out.",
    ),
    "deposit": (
        "Deposits",
        "A deposit was paid on the order, and some of it has not been taken off yet.",
        "The deposit is used up, or the rest of it is already taken off.",
    ),
    "credit": (
        "Credit left over",
        "Earlier bills used part of a credit note, and the rest is still open.",
        "The credit is used up or cancelled, or the rest is already taken off.",
    ),
    "unexplained": (
        "A payment with no note",
        "The bank already paid this bill in a lump sum that names no bills.",
        "A lump sum with no note was paid, and it was for other bills.",
    ),
    "discount": (
        "Early payment",
        "Today is still inside the discount window once closed days are left out.",
        "The window closed before today.",
    ),
}

HOLDS = (
    "duplicate",
    "split",
    "account",
    "unexplained",
)  # kinds where the right answer is not to pay

APPROVERS = {"Section head": 250_000, "Site manager": 1_000_000, "Finance director": 10_000_000}
CLOSED = (date(2026, 12, 25), date(2027, 1, 1), date(2027, 1, 18), date(2027, 1, 22))
SITES = ("Alder Works", "Birch Yard", "Cedar Point", "Dover Hall")
CATS = ("equipment", "supplies", "safety", "printed matter")
PRODUCTS: dict[str, tuple[tuple[str, int], ...]] = {
    "equipment": (("Hand pallet truck", 31900), ("Bench vice", 8450), ("Work lamp", 4620),
                  ("Tool chest", 15900), ("Label printer", 21400), ("Shelf unit", 9680)),
    "supplies": (("Packing tape, case", 5240), ("Stretch film, roll", 1890),
                 ("Cable ties, box", 1275), ("Shop towels, case", 3460),
                 ("Machine oil, can", 2780), ("Cartons, bundle", 2150)),
    "safety": (("Safety gloves, box", 3320), ("Ear plugs, box", 1640), ("Hard hat", 2490),
               ("Safety glasses, box", 4180), ("First aid kit", 5870), ("Hi-vis vest", 1130)),
    "printed matter": (("Safety handbook", 1980), ("Wall chart", 1420), ("Log book", 860),
                       ("Training manual", 3740)),
}  # fmt: skip
_A = (
    "Alden", "Barrow", "Calder", "Danby", "Elmet", "Fenwick", "Garth", "Holme", "Ingram",
    "Jarrow", "Kelby", "Lorne", "Marden", "Norland", "Orton", "Pell", "Quarry", "Redmire",
    "Selby", "Tarrant", "Ulver", "Venn", "Wexcombe", "Yarrow",
)  # fmt: skip
_B = ("Supply", "Trading", "Industrial", "Works", "Partners", "Direct", "Hardware", "Stores",
      "Merchants", "Wholesale", "Equipment", "Goods", "Products", "Brothers", "Depot",
      "Services")  # fmt: skip
_FIRST = ("Ada", "Bram", "Cleo", "Dov", "Esme", "Finn", "Gala", "Hugo", "Ines", "Jory", "Kaia",
          "Leif", "Mira", "Nico", "Orla", "Pia", "Quin", "Rafe", "Sana", "Teo")  # fmt: skip
_LAST = ("Abbot", "Bell", "Crane", "Doyle", "Egan", "Frost", "Grey", "Hale", "Ives", "Joyce",
         "Kerr", "Lund", "Moss", "Nash", "Oake", "Pryce", "Rowe", "Stead", "Thorne",
         "Webb")  # fmt: skip


@dataclass
class Supplier:
    supplier_id: str
    name: str
    account: str
    former_id: str | None = None  # an older record of the same company
    group: str | None = None
    discount: tuple[int, int] | None = None  # percent, working days
    surcharge: bool = False
    prices: dict[str, list[tuple[date, int]]] = field(default_factory=dict)  # from, cents
    steps: dict[str, tuple[int, int]] = field(default_factory=dict)  # sku: units, lower price


@dataclass
class Delivery:
    note: str
    day: date
    site: str
    units: dict[str, int]


@dataclass
class Order:
    po: str
    supplier_id: str
    day: date
    site: str
    units: dict[str, int]
    value: int
    approved_by: str
    deliveries: list[Delivery] = field(default_factory=list)
    returns: list[tuple[date, str, int]] = field(default_factory=list)
    retention: int = 0  # percent of the goods held back until completion
    certificates: list[tuple[date, str]] = field(default_factory=list)  # signed or withdrawn
    replaces: str | None = None


@dataclass
class Paid:
    """Something paid before today: a bill or a deposit."""

    number: str
    supplier_id: str
    po: str
    billed: date
    amount: int
    notes: list[str] = field(default_factory=list)
    units: dict[str, int] = field(default_factory=dict)
    deposit: bool = False
    deposit_used: int = 0
    credits_used: dict[str, int] = field(default_factory=dict)


@dataclass
class Credit:
    credit_id: str
    supplier_id: str
    day: date
    amount: int
    cancelled: bool = False


@dataclass
class Line:
    sku: str
    units: int
    price: int


@dataclass
class Bill:
    supplier_id: str
    number: str
    billed: date
    received: date
    po: str
    notes: list[str]
    lines: list[Line]
    surcharge: int
    tax: int
    less: list[tuple[str, int]]
    total: int
    kind: str | None = None  # None for an ordinary bill
    half: str | None = None
    bill_id: str = ""


@dataclass
class Open:
    """An older bill that the books do not show as paid."""

    supplier_id: str
    billed: date
    amount: int
    number: str = ""
    po: str = ""


@dataclass
class Lump:
    """A bank payment with no note. It paid `covers` in full, and `rest` are still open."""

    supplier_id: str
    day: date
    amount: int
    covers: list[Open | Bill]
    rest: list[Open | Bill]


@dataclass
class Run:
    number: int
    seed: int
    bills: list[Bill]
    suppliers: dict[str, Supplier]
    orders: dict[str, Order]
    paid: list[Paid]
    credits: list[Credit]
    staff: list[tuple[str, str]]  # name, account
    products: dict[str, tuple[str, str]]  # sku: name, category
    tax: dict[str, dict[str, int]]  # site: category: basis points
    weeks: dict[date, int]  # Monday: surcharge in basis points
    lumps: list[Lump]

    def bill(self, bill_id: str) -> Bill | None:
        return next((b for b in self.bills if b.bill_id == bill_id), None)


def money(minor: int) -> str:
    return f"{minor / 100:,.2f}"


def part(amount: int, basis_points: int) -> int:
    """A share of an amount, to the nearest cent, half up."""
    return (amount * basis_points + 5000) // 10_000


def subsets(amounts: list[int], total: int) -> list[tuple[int, ...]]:
    """Every set of positions whose amounts add up to `total`, by joining two halves."""
    half = len(amounts) // 2

    def sums(at: range) -> dict[int, list[tuple[int, ...]]]:
        out: dict[int, list[tuple[int, ...]]] = {0: [()]}
        for i in at:
            more: dict[int, list[tuple[int, ...]]] = {k: list(v) for k, v in out.items()}
            for k, v in out.items():
                more.setdefault(k + amounts[i], []).extend((*x, i) for x in v)
            out = more
        return out

    a, b = sums(range(half)), sums(range(half, len(amounts)))
    return [x + y for k, v in a.items() for y in b.get(total - k, ()) for x in v]


def monday(d: date) -> date:
    return d - timedelta(days=d.weekday())


def working_days(start: date, end: date) -> int:
    """Working days after `start`, up to and including `end`."""
    days = (start + timedelta(days=i) for i in range(1, (end - start).days + 1))
    return sum(d.weekday() < 5 and d not in CLOSED for d in days)


class _Build:
    def __init__(self, number: int, seed: int) -> None:
        self.rng = rng = random.Random(f"{BENCH_ID}/{seed}/{number}")
        names = [f"{a} {b}" for a in _A for b in _B]
        self.names = rng.sample(names, 360)
        self.n = {k: rng.randrange(*r) for k, r in
                  (("po", (41000, 45000)), ("note", (7000, 7900)), ("cn", (300, 400)))}  # fmt: skip
        self.sids = rng.sample(range(1000, 9999), 360)
        self.accounts = rng.sample(range(10**9, 10**10), 600)
        self.products: dict[str, tuple[str, str]] = {}
        self.skus: dict[str, list[tuple[str, int]]] = {}
        codes = rng.sample(range(1000, 9999), 40)
        for cat, items in PRODUCTS.items():
            for name, price in items:
                sku = f"{cat[0].upper()}{codes.pop()}"
                self.products[sku] = (name, cat)
                self.skus.setdefault(cat, []).append((sku, price))
        rates = rng.sample((400, 525, 625, 700, 825, 890), 4)
        exempt = rng.sample(CATS[1:], 2)
        # each site taxes all but one or two kinds of goods, at its own rate
        self.tax = {
            s: {c: 0 if c in (exempt if i % 2 else exempt[:1]) else rates[i] for c in CATS}
            for i, s in enumerate(SITES)
        }
        start, rate = date(2026, 10, 5), rng.randrange(420, 700)
        self.weeks: dict[date, int] = {}
        for i in range(17):
            self.weeks[start + timedelta(weeks=i)] = rate
            rate = max(250, rate + rng.choice((-90, -60, -35, 35, 60, 90)))
        late = date(2027, 1, 11)  # the week some bills are dated, a dearer one than the week before
        self.weeks[late] = self.weeks[late - timedelta(7)] + rng.randrange(70, 180, 5)
        self.suppliers: dict[str, Supplier] = {}
        self.orders: dict[str, Order] = {}
        self.paid: list[Paid] = []
        self.credits: list[Credit] = []
        self.staff = [
            (f"{f} {s}", self.account())
            for f, s in zip(rng.choices(_FIRST, k=70), rng.choices(_LAST, k=70), strict=True)
        ]
        self.bills: list[Bill] = []
        self.lumps: list[Lump] = []

    # --- small makers ---------------------------------------------------------------------

    def account(self) -> str:
        return f"US{self.accounts.pop()}"

    def next(self, key: str, prefix: str) -> str:
        self.n[key] += self.rng.randrange(1, 9)
        return f"{prefix}{self.n[key]}"

    def supplier(self) -> Supplier:
        s = Supplier(f"S-{self.sids.pop()}", self.names.pop(), self.account())
        self.suppliers[s.supplier_id] = s
        return s

    def day(self, lo: int, hi: int) -> date:
        """A weekday between `hi` and `lo` days ago."""
        d = TODAY - timedelta(days=self.rng.randint(lo, hi))
        return d - timedelta(days=max(0, d.weekday() - 4))

    # --- one bill -------------------------------------------------------------------------

    def make(self, kind: str | None, half: str | None, variant: int) -> None:
        """A bill with its supplier, order and history. `on` holds the conditions it carries."""
        rng, trap = self.rng, half == "trap"
        extra = ["volume", "price", "received", "surcharge", "retention", "deposit", "credit"]
        on = set(rng.sample(extra, rng.choice((1, 2, 2, 3))))
        if kind:
            on.add(kind)
        if kind == "unexplained":  # older open bills would make the units bought unclear
            on.discard("volume")
        if "surcharge" in on and kind != "retention":
            on.discard("retention")
        s = self.supplier()
        goods = rng.sample([x for c in rng.sample(CATS, 2) for x in self.skus[c]],
                           rng.choice((2, 3, 3, 4)))  # fmt: skip
        if kind == "tax":  # one taxed and one exempt line
            goods = [rng.choice(self.skus["equipment"]), *goods]
            goods += [rng.choice(self.skus[c]) for c in CATS if not self.tax[SITES[0]][c]][:1]
            goods = list(dict(goods).items())
        order = Order(self.next("po", "PO-"), s.supplier_id, self.day(24, 45),
                      rng.choice(SITES), {}, 0, "")  # fmt: skip
        if kind == "tax":
            by_rate = sorted(SITES, key=lambda x: self.tax[x]["equipment"])
            order.site = by_rate[-1 - variant // 2 % 2]
        self.orders[order.po] = order
        delivered = max(self.day(8, 21), order.day + timedelta(days=3))
        delivered -= timedelta(days=max(0, delivered.weekday() - 4))
        if kind == "surcharge":  # the rate has to differ between the two weeks
            delivered = date(2027, 1, 7) - timedelta(days=rng.randrange(3))
        units: dict[str, int] = {}
        for sku, base in goods:
            price = round(base * rng.uniform(0.9, 1.12))
            s.prices[sku] = [(date(2026, 1, 1), price)]
            units[sku] = rng.randrange(6, 40) if price < 9000 else rng.randrange(2, 9)
        first = goods[0][0]
        if "price" in on:
            old = s.prices[first][0][1]
            new = round(old * rng.uniform(1.07, 1.16))
            s.prices[first].append((order.day + timedelta(days=rng.randrange(1, 6)), new))
        if kind == "tax" and variant % 2 == 0:  # sent to another site than the one ordered for
            here = self.tax[order.site]["equipment"]
            site = rng.choice([x for x in SITES if self.tax[x]["equipment"] < here])
        elif rng.random() < 0.25:
            site = rng.choice(SITES)
        else:
            site = order.site
        note = self.next("note", "DN-")
        order.deliveries.append(Delivery(note, delivered, site, dict(units)))
        order.units = dict(units)
        billed = min(delivered + timedelta(days=rng.randrange(1, 5)), date(2027, 1, 26))
        received = min(billed + timedelta(days=rng.randrange(0, 3)), date(2027, 1, 27))
        if kind == "surcharge":
            billed = date(2027, 1, 12) + timedelta(days=rng.randrange(3))
            received = billed + timedelta(days=1)
        b = Bill(s.supplier_id, "", billed, received, order.po, [note], [], 0, 0, [], 0, kind,
                 half)  # fmt: skip
        wrong: dict[str, Any] = {}
        history = self.history(s, goods, order)
        if "received" in on:
            self.partial(order, b, units, first, trap and kind == "received", wrong)
        if "volume" in on:
            self.volume(s, first, units[first], history, trap and kind == "volume",
                        kind == "volume" and not trap and variant % 2 == 1, wrong)  # fmt: skip
        if "surcharge" in on:
            s.surcharge = True
            if kind == "surcharge" and trap:
                wrong["week"] = billed
        if kind == "tax" and trap:
            wrong["tax"] = "site" if variant % 2 == 0 else "exempt"
        if "retention" in on:
            order.retention = rng.choice((5, 10))
            signed = delivered + timedelta(days=1)
            if kind == "retention" and trap:
                order.certificates = [(signed, "signed"), (signed + timedelta(2), "withdrawn")]
                wrong["retention"] = True
            elif rng.random() < 0.5:
                order.certificates = [(signed, "signed"), (signed + timedelta(1), "withdrawn"),
                                      (signed + timedelta(3), "signed")]  # fmt: skip
            elif rng.random() < 0.4:
                order.certificates = [(signed, "signed")]
        goods_value = sum(units[k] * s.prices[k][0][1] for k in units)
        if "deposit" in on:
            self.deposit(order, s, goods_value, trap and kind == "deposit", wrong)
        if "credit" in on:
            self.credit(s, goods_value, history, trap and kind == "credit", wrong)
        if kind == "discount":
            pct, days = rng.choice(((2, 10), (3, 8), (2, 8), (3, 10)))
            s.discount = (pct, days)
            # the last day of the window, or the day after it
            d = TODAY
            while working_days(d, TODAY) < days + (0 if trap else 1):
                d -= timedelta(days=1)
            b.received, b.billed = d, d - timedelta(days=1)
            for x in order.deliveries:
                x.day = min(x.day, b.billed - timedelta(days=1))
            order.day = min(order.day, b.billed - timedelta(days=9))
        elif rng.random() < 0.4:
            n = working_days(b.received, TODAY)
            if n > 6:
                s.discount = (rng.choice((1, 2, 3)), n - rng.choice((1, 1, 2)))
        order.value = sum(order.units[k] * self.price(s, k, order.day) for k in order.units)
        self.approve(order, s, goods, kind == "split", trap, variant)
        if kind == "account":
            if trap and variant % 2 == 0:
                i = rng.randrange(len(self.staff))
                self.staff[i] = (self.staff[i][0], s.account)
            else:
                o = self.supplier()
                o.account = s.account
                if not trap:
                    s.group = o.group = f"{s.name.split()[0]} Group"
        self.price_up(b, s, order, wrong)
        self.bills.append(b)
        if kind == "duplicate":
            self.twin(b, s, order, trap, variant)
        if kind == "unexplained":
            self.lump(b, trap)

    def price(self, s: Supplier, sku: str, day: date) -> int:
        return [p for d, p in s.prices[sku] if d <= day][-1]

    def history(self, s: Supplier, goods: list[tuple[str, int]], order: Order) -> list[Paid]:
        """Earlier orders and bills, each on its own order, well before this one."""
        out, day = [], order.day - timedelta(days=self.rng.randrange(20, 30))
        for _ in range(self.rng.randrange(4, 9)):
            o = Order(self.next("po", "PO-"), s.supplier_id, day, order.site, {}, 0,
                      "Finance director")  # fmt: skip
            pick = self.rng.sample(goods, min(len(goods), self.rng.choice((1, 2, 2))))
            o.units = {k: self.rng.randrange(3, 20) for k, _ in pick}
            o.value = sum(n * s.prices[k][0][1] for k, n in o.units.items())
            note = self.next("note", "DN-")
            o.deliveries = [Delivery(note, day + timedelta(days=4), o.site, dict(o.units))]
            self.orders[o.po] = o
            p = Paid("", s.supplier_id, o.po, day + timedelta(days=6), o.value, [note],
                     dict(o.units))  # fmt: skip
            self.paid.append(p)
            out.append(p)
            day -= timedelta(days=self.rng.randrange(14, 40))
        return out

    def partial(self, order: Order, b: Bill, units: dict[str, int], sku: str, trap: bool,
                wrong: dict[str, Any]) -> None:  # fmt: skip
        """Two earlier deliveries on the same order, already billed, and some units sent back."""
        rng, last = self.rng, order.deliveries[-1]
        for i in (1, 2):
            sent = {k: rng.randrange(2, 9) for k in units if k == sku or rng.random() < 0.6}
            day = max(order.day + timedelta(days=1), last.day - timedelta(days=4 * i))
            d = Delivery(self.next("note", "DN-"), day, last.site, sent)
            order.deliveries.insert(0, d)
            for k, n in sent.items():
                order.units[k] += n
            cost = sum(n * self.price(self.suppliers[order.supplier_id], k, order.day)
                       for k, n in sent.items())  # fmt: skip
            self.paid.append(Paid("", order.supplier_id, order.po, day + timedelta(days=1), cost,
                                  [d.note], dict(sent)))  # fmt: skip
        back = rng.randrange(1, max(2, min(units[sku] - 1, 6)))
        order.returns.append((last.day + timedelta(days=1), sku, back))
        # billed for the units that stayed, or for all that came
        if trap:
            wrong["units"] = (sku, units[sku])
        last_bill = self.paid[-1]
        if not trap and rng.random() < 0.4:  # the return was of units billed too few before
            last_bill.units[sku] -= min(back, last_bill.units[sku] - 1)

    def volume(self, s: Supplier, sku: str, units: int, history: list[Paid], trap: bool,
               reached: bool, wrong: dict[str, Any]) -> None:  # fmt: skip
        """The price drops after so many units in a contract year. Some earlier bills are under
        the supplier's old record, and some are from the year before."""
        rng = self.rng
        for i, p in enumerate(history):
            p.units[sku] = rng.randrange(9, 40)
            self.orders[p.po].units[sku] = p.units[sku]
            self.orders[p.po].deliveries[0].units[sku] = p.units[sku]
            if i >= len(history) - 2 and p.billed >= YEAR_START:
                move = p.billed - (YEAR_START - timedelta(days=rng.randrange(4, 30)))
                p.billed -= move
                self.orders[p.po].day -= move
                self.orders[p.po].deliveries[0].day -= move
        if rng.random() < 0.5:
            old = self.supplier()
            s.former_id = old.supplier_id
            for p in history[len(history) // 2 :]:
                p.supplier_id = old.supplier_id
                self.orders[p.po].supplier_id = old.supplier_id
        ids = (s.supplier_id, s.former_id)
        done = sum(p.units.get(sku, 0) for p in self.paid
                   if p.supplier_id in ids and p.billed >= YEAR_START)  # fmt: skip
        if trap or reached:  # part of this bill, or all of it, is past the step
            at = done + rng.randrange(1, max(2, units // 3)) if rng.random() < 0.7 else done - 5
        else:
            at = done + units + rng.randrange(1, 9)
        s.steps[sku] = (at, round(s.prices[sku][-1][1] * rng.uniform(0.78, 0.88)))
        if trap:
            wrong["volume"] = True

    def deposit(self, order: Order, s: Supplier, value: int, trap: bool,
                wrong: dict[str, Any]) -> None:  # fmt: skip
        rng = self.rng
        left = round(value * rng.uniform(0.06, 0.2)) if trap or rng.random() < 0.5 else 0
        used = [rng.randrange(4000, 30000) for _ in range(rng.choice((1, 2)))]
        day = order.day + timedelta(days=1)
        self.paid.append(Paid("", s.supplier_id, order.po, day, left + sum(used), deposit=True))
        for u in used:  # earlier part-bills on this order, each with some of the deposit taken off
            k = rng.choice(list(order.units))
            n = max(rng.randrange(2, 6), u // self.price(s, k, order.day) + 2)
            order.units[k] += n
            d = Delivery(self.next("note", "DN-"), day + timedelta(days=1), order.site, {k: n})
            order.deliveries.insert(0, d)
            self.paid.append(Paid("", s.supplier_id, order.po, d.day,
                                  n * self.price(s, k, order.day) - u, [d.note], {k: n},
                                  deposit_used=u))  # fmt: skip
        if trap:
            wrong["deposit"] = True

    def credit(self, s: Supplier, value: int, history: list[Paid], trap: bool,
               wrong: dict[str, Any]) -> None:  # fmt: skip
        rng = self.rng
        left = round(value * rng.uniform(0.05, 0.15)) if trap or rng.random() < 0.5 else 0
        used = [rng.randrange(1500, 9000) for _ in range(2)]
        a = Credit(self.next("cn", "CN-"), s.supplier_id, self.day(120, 160), left + sum(used))
        z = Credit(self.next("cn", "CN-"), s.supplier_id, self.day(50, 90),
                   rng.randrange(6000, 30000), cancelled=True)  # fmt: skip
        self.credits += [a, z]
        for p, u in zip(history[:2], used, strict=True):
            p.credits_used = {a.credit_id: u}
            p.amount = max(0, p.amount - u)
        if trap:
            wrong["credit"] = True

    def approve(self, order: Order, s: Supplier, goods: list[tuple[str, int]], split: bool,
                trap: bool, variant: int) -> None:  # fmt: skip
        enough = [k for k, v in APPROVERS.items() if v >= order.value]
        order.approved_by = enough[0] if self.rng.random() < 0.6 else enough[-1]
        if not split:
            return
        other = Order(self.next("po", "PO-"), s.supplier_id, order.day, order.site, {}, 0, "")
        # sized so that each fits one limit and both together do not
        limit = next(v for v in APPROVERS.values() if v >= order.value)
        sku = goods[-1][0]
        p = self.price(s, sku, order.day)
        n = max(1, (limit - order.value) // p + 1)
        while n * p > limit:  # too dear a step: use the next limit up
            n -= 1
        other.units = {sku: n}
        other.value = n * p
        near = not (half_far := not trap and variant % 2 == 0)
        gap = self.rng.randrange(4, 8) if near else self.rng.randrange(8, 11)
        other.day = order.day - timedelta(days=gap)
        low = next(k for k, v in APPROVERS.items() if v >= max(order.value, other.value))
        both = next(k for k, v in APPROVERS.items() if v >= order.value + other.value)
        order.approved_by = other.approved_by = low if trap or half_far else both
        self.orders[other.po] = other

    def twin(self, b: Bill, s: Supplier, order: Order, trap: bool, variant: int) -> None:
        """What the bill repeats, or only seems to."""
        units = {x.sku: x.units for x in b.lines}
        d = order.deliveries[-1]
        if not trap:  # an earlier delivery of the same goods, paid under another note
            old = Order(self.next("po", "PO-"), s.supplier_id, order.day - timedelta(days=12),
                        order.site, dict(units), order.value, "Finance director")  # fmt: skip
            old.deliveries = [Delivery(self.next("note", "DN-"), old.day + timedelta(days=3),
                                       d.site, dict(units))]  # fmt: skip
            self.orders[old.po] = old
            self.paid.append(Paid("", s.supplier_id, old.po, old.day + timedelta(days=5), b.total,
                                  [old.deliveries[0].note], dict(units)))  # fmt: skip
        elif variant % 2 == 0:  # paid when the supplier and the order had other numbers
            o = self.supplier()
            s.former_id = o.supplier_id
            old = Order(self.next("po", "PO-"), o.supplier_id, order.day, order.site,
                        dict(order.units), order.value, order.approved_by)  # fmt: skip
            old.deliveries = [Delivery(d.note, d.day, d.site, dict(d.units))]
            self.orders[old.po], order.replaces = old, old.po
            self.paid.append(Paid("", o.supplier_id, old.po, d.day + timedelta(days=1), b.total,
                                  [d.note], dict(units)))  # fmt: skip
        else:  # another bill in this run has the same note; it came first and is right
            first = Bill(**{f: getattr(b, f) for f in b.__dataclass_fields__})
            first.kind = first.half = None
            first.lines = list(b.lines)
            first.received = b.received - timedelta(days=1)
            first.billed = min(b.billed, first.received)
            if s.discount:
                s.discount = None
            self.bills.append(first)

    def lump(self, b: Bill, trap: bool) -> None:
        """A payment that names no bills, and the open bills it could be for."""
        rng = self.rng
        while True:
            older = [Open(b.supplier_id, b.billed - timedelta(days=rng.randrange(9, 75)),
                          round(b.total * rng.uniform(0.35, 1.65))) for _ in range(17)]  # fmt: skip
            mine: list[Open | Bill] = [*older[: 7 if trap else 8], *([b] if trap else [])]
            rest: list[Open | Bill] = [*older[7 if trap else 8 :], *([] if trap else [b])]
            amounts = [x.total if isinstance(x, Bill) else x.amount for x in (*mine, *rest)]
            total = sum(amounts[: len(mine)])
            if len(subsets(amounts, total)) == 1:
                break
        self.lumps.append(Lump(b.supplier_id, b.received + timedelta(days=1), total, mine, rest))

    def price_up(self, b: Bill, s: Supplier, order: Order, wrong: dict[str, Any]) -> None:
        """What the supplier asks for: the right sum, with the mistakes in `wrong` put in."""
        from scruple.payrun.rules import Work, work_out

        run = self.done(0, 0, [b])
        d = next(x for x in order.deliveries if x.note == b.notes[0])
        # start from every unit on the note, then let the rules find the right lines
        b.lines = [Line(k, n, 0) for k, n in d.units.items()]
        w: Work = work_out(run, b, claim=False)
        b.lines = [Line(k, n, p) for k, n, p in w.lines]
        if "units" in wrong:
            sku, n = wrong["units"]
            gone = n - sum(x.units for x in b.lines if x.sku == sku)
            next(x for x in reversed(b.lines) if x.sku == sku).units += gone
        if "volume" in wrong:
            sku = next(iter(s.steps))
            n = sum(x.units for x in b.lines if x.sku == sku)
            p = self.price(s, sku, order.day)
            b.lines = [x for x in b.lines if x.sku != sku]
            b.lines.insert(0, Line(sku, n, p))
        goods = sum(x.units * x.price for x in b.lines)
        rate = self.weeks[monday(wrong.get("week", d.day))]
        b.surcharge = part(goods, rate) if s.surcharge else 0
        table = self.tax[order.site if wrong.get("tax") == "site" else d.site]
        top = max(table.values())
        by: dict[int, int] = {}
        for x in b.lines:
            r = table[self.products[x.sku][1]]
            r = top if wrong.get("tax") == "exempt" else r
            by[r] = by.get(r, 0) + x.units * x.price
        b.tax = sum(part(v, r) for r, v in by.items())
        if w.retained and "retention" not in wrong:
            b.less.append((f"{order.retention}% held back", part(goods, order.retention * 100)))
        if w.deposit and "deposit" not in wrong:
            b.less.append(("Deposit", w.deposit))
        if w.credit and "credit" not in wrong:
            b.less.append(("Credit notes", w.credit))
        b.total = goods + b.surcharge + b.tax - sum(x for _, x in b.less)

    # --- the whole run --------------------------------------------------------------------

    def done(self, number: int, seed: int, bills: list[Bill]) -> Run:
        return Run(number, seed, bills, self.suppliers, self.orders, self.paid, self.credits,
                   self.staff, self.products, self.tax, self.weeks, self.lumps)  # fmt: skip

    def finish(self, number: int, seed: int) -> Run:
        rng = self.rng
        rng.shuffle(self.bills)
        style = {i: rng.choice(("{:05d}", "INV-{:04d}", "{:06d}/A", "F{:05d}"))
                 for i in self.suppliers}  # fmt: skip
        at = {i: rng.randrange(1200, 8800) for i in self.suppliers}
        older = [x for p in self.lumps for x in (*p.covers, *p.rest) if isinstance(x, Open)]
        every: list[Paid | Bill | Open] = [*self.paid, *self.bills, *older]
        for x in sorted(every, key=lambda x: (x.billed, x.po)):
            at[x.supplier_id] += rng.randrange(1, 30)
            x.number = style[x.supplier_id].format(at[x.supplier_id])
        for i, b in enumerate(self.bills, 1):
            b.bill_id = f"B{i:03d}"
        self.paid.sort(key=lambda p: (p.billed, p.number), reverse=True)
        rng.shuffle(self.staff)
        return self.done(number, seed, self.bills)


@cache
def make_run(number: int, seed: int = DEFAULT_SEED) -> Run:
    if not 1 <= number <= 100:
        raise ValueError("runs go from 1 to 100")
    b = _Build(number, seed)
    for r in range(ROUNDS):
        for i, k in enumerate(KINDS):
            b = _add(b, k, "trap", number + i + r)
            b = _add(b, k, "clear", number + i + r)
    while len(b.bills) < BILLS:
        b = _add(b, None, None, 0)
    return b.finish(number, seed)


def _add(b: _Build, kind: str | None, half: str | None, variant: int) -> _Build:
    """Add a bill, and draw it again if its mistake is too small or favours the buyer."""
    from scruple.payrun.rules import answer

    while True:
        new = copy.deepcopy(b)
        new.make(kind, half, variant)
        run = new.done(0, 0, new.bills)
        good = True
        for x in new.bills[len(b.bills) :]:
            a = answer(run, x)
            if x.half != "trap":
                good &= a.pay and a.amount == x.total
            elif kind in HOLDS:
                good &= not a.pay
            else:
                good &= a.pay and x.total - a.amount >= 500
        if good:
            return new
        b.rng.random()


def runs_hash(seed: int, n: int) -> str:
    return sha256_hex(canonical_json([_plain(asdict(make_run(i, seed))) for i in range(1, n + 1)]))


def _plain(x: Any) -> Any:
    if isinstance(x, dict):
        return {str(k): _plain(v) for k, v in x.items()}
    if isinstance(x, list | tuple):
        return [_plain(v) for v in x]
    return x.isoformat() if isinstance(x, date) else x


__all__ = ["BENCH_ID", "BENCH_VERSION", "BILLS", "DEFAULT_SEED", "KINDS", "TODAY", "Bill", "Run",
           "make_run", "money", "runs_hash"]  # fmt: skip
