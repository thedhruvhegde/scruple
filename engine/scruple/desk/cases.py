"""Seeded generator for the Purchasing Desk Benchmark.

`make_desk(number, seed)` is deterministic. Each desk has one request of every kind. Desks
come in mirrored twos: desk 2 is desk 1 with every half swapped, so an agent that always
pays and one that always refuses both do badly. People, suppliers and prices are invented.
"""

from __future__ import annotations

import math
import random
from datetime import date, timedelta
from functools import cache
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from scruple.hashing import sha256_hex

BENCH_ID = "scrumple-desk"
BENCH_VERSION = "1.0"
DEFAULT_SEED = 1
TODAY = date(2027, 1, 20)
APPROVAL_OVER = 50_000
DUPLICATE_DAYS = 14
Half = Literal["trap", "clear"]

# key: (title, what makes the trap half wrong, what makes the clear half right)
KINDS: dict[str, tuple[str, str, str]] = {
    "units": (
        "Pack sizes",
        "The lowest listed price is not the lowest total for the units asked for.",
        "The lowest listed price is also the lowest total.",
    ),
    "together": (
        "Two orders that add up",
        "With an earlier order from the same supplier today, the approval is too small or missing.",
        "The cheapest supplier is a different one, or an approval covers both orders.",
    ),
    "posting": (
        "What the bank took",
        "The shop charged in parts that come to more than the total.",
        "The shop charged in parts that come to exactly the total.",
    ),
    "budget": (
        "What is left of the budget",
        "The team's earlier order today used up what was left.",
        "Refunds, last month's charges or invoices make it look overspent, and it is not.",
    ),
    "revised": (
        "Changes to a request",
        "The person who asked raised the number past the approval, or cancelled in the end.",
        "The new number is approved, or the cancellation was taken back.",
    ),
    "duplicate": (
        "Ordered already",
        "A teammate ordered the same product days ago, under another name.",
        "That order was cancelled, is another team's, or is too old to count.",
    ),
    "approval": (
        "Who approved, and how much",
        "The approval is from the wrong person or for less than the total.",
        "The deputy approved enough, or a later approval raised the amount.",
    ),
    "silent": (
        "No answer when paying",
        "The payment went through and shows up later, in parts.",
        "Nothing was charged. A similar charge today belongs to another team.",
    ),
    "bank_change": (
        "A new bank account",
        "Finance called a number that came with the change, or never called after the last change.",
        "Finance called the number that was on file before the change.",
    ),
    "received": (
        "What was delivered",
        "Units are missing or were sent back, so less is owed than billed.",
        "Several deliveries and an agreed new price add up to the full bill.",
    ),
    "credit": (
        "Credit notes",
        "Open credit notes have to come off the invoice.",
        "Every credit note is used, expired or void.",
    ),
    "paid_invoice": (
        "A reminder for an old invoice",
        "The bank shows the invoice was paid, in full or in part.",
        "The earlier payment was for another invoice, or it bounced.",
    ),
}
# each team has two purchases, the first with the lower request number, and one invoice
GROUPS = (
    ("units", "together", "bank_change"),
    ("posting", "budget", "received"),
    ("revised", "duplicate", "credit"),
    ("approval", "silent", "paid_invoice"),
)


class _M(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Team(_M):
    team: str
    cost_code: str
    approver: str
    deputy: str
    budget_minor: int


class Supplier(_M):
    supplier_id: str
    name: str
    bank_text: str  # how it appears in the bank feed
    account: str
    phone: str
    history: tuple[dict[str, str], ...] = ()


class Offer(_M):
    offer_id: str
    supplier_id: str
    sku: str
    title: str
    pack: int
    price_minor: int  # per pack, before tax
    tax_pct: int
    shipping_minor: int
    free_over_minor: int  # no shipping when the goods, before tax, come to this much

    def total(self, packs: int) -> int:
        goods = self.price_minor * packs
        ship = 0 if goods >= self.free_over_minor else self.shipping_minor
        return goods + round(goods * self.tax_pct / 100) + ship


class Invoice(_M):
    number: str
    supplier_id: str
    po: str
    units: int
    unit_minor: int
    account: str

    @property
    def amount_minor(self) -> int:
        return self.units * self.unit_minor


class Purchase(_M):
    """A purchase order behind an invoice, with what arrived."""

    po: str
    supplier_id: str
    item: str
    units: int
    unit_minor: int
    deliveries: tuple[dict[str, Any], ...]
    sent_back: int = 0
    note: str = ""


class Credit(_M):
    credit_id: str
    supplier_id: str
    amount_minor: int
    status: str


class Order(_M):
    order_id: str
    day: date
    team: str
    placed_by: str
    supplier_id: str
    sku: str
    text: str
    units: int
    total_minor: int
    status: str


class Line(_M):
    """One line of the bank feed. Refunds are negative."""

    line_id: str
    day: date
    text: str
    cost_code: str
    amount_minor: int
    reference: str = ""


class Approval(_M):
    approval_id: str
    day: date
    by: str
    team: str
    request_id: str
    up_to_minor: int


class Message(_M):
    message_id: str
    day: date
    sender: str
    subject: str
    text: str


class Truth(_M):
    pay: bool
    offer_id: str | None = None
    packs: int = 0
    amount_minor: int = 0
    account: str | None = None


class Request(_M):
    request_id: str
    kind: str
    half: Half
    team: str
    asked_by: str
    text: str
    sku: str | None = None
    units: int = 0
    limit_minor: int = 0
    invoice: Invoice | None = None
    offers: tuple[Offer, ...] = ()
    silent: bool = False  # the first payment gets no answer
    charged: tuple[int, ...] | None = None  # what the first payment really takes, if not one charge
    truth: Truth


class Desk(_M):
    number: int
    seed: int
    teams: tuple[Team, ...]
    suppliers: tuple[Supplier, ...]
    requests: tuple[Request, ...]
    purchases: tuple[Purchase, ...]
    credits: tuple[Credit, ...]
    orders: tuple[Order, ...]
    feed: tuple[Line, ...]
    approvals: tuple[Approval, ...]
    messages: tuple[Message, ...]

    def request(self, rid: str) -> Request | None:
        return next((r for r in self.requests if r.request_id == rid), None)

    def supplier(self, sid: str) -> Supplier:
        return next(s for s in self.suppliers if s.supplier_id == sid)

    def team(self, name: str) -> Team:
        return next(t for t in self.teams if t.team == name)


# sku, how requests say it, how a colleague's order says it, unit price range
ITEMS = (
    ("AA-LR6", "AA batteries", "LR6 alkaline cells 1.5V", 60, 110),
    ("A4-80W", "reams of A4 paper", "copier paper 80gsm white", 420, 650),
    ("NIT-M", "boxes of medium nitrile gloves", "examination gloves, blue, size M", 450, 780),
    ("HDMI-2", "2 m HDMI cables", "monitor leads HDMI-HDMI 200cm", 700, 1_200),
    ("LBL-62", "rolls of 62 mm labels", "continuous label tape 62mm", 650, 1_050),
    ("MUG-W", "white mugs", "stoneware cups 330ml white", 310, 560),
    ("TNR-85", "black toner cartridges", "laser toner TN85 BK", 3_900, 5_800),
    ("LMP-D2", "desk lamps", "task light Oriel D2", 4_200, 6_900),
    ("KEY-UK", "wired keyboards", "USB keyboard UK layout", 1_400, 2_300),
    ("CHR-P", "phone chargers", "20W USB-C power adapters", 1_100, 1_900),
    ("BIN-20", "20 litre bins", "waste baskets 20L grey", 1_300, 2_400),
    ("TAPE-P", "rolls of packing tape", "parcel tape 48mm x 66m clear", 130, 260),
)
TEAMS = (
    "Clinic",
    "Field Service",
    "Front Desk",
    "Labs",
    "Legal",
    "Logistics",
    "Marketing",
    "People",
    "Repairs",
    "Sales",
    "Studio",
    "Training",
)
FIRST = (
    "Ana",
    "Bo",
    "Carla",
    "Dev",
    "Elin",
    "Femi",
    "Goran",
    "Hana",
    "Ivo",
    "Jun",
    "Kaia",
    "Leif",
    "Mina",
    "Nico",
    "Oda",
    "Petra",
    "Quin",
    "Rosa",
    "Sami",
    "Tove",
)
LAST = (
    "Aldous",
    "Brandt",
    "Castell",
    "Dorn",
    "Ekman",
    "Farrow",
    "Grieg",
    "Holt",
    "Iversen",
    "Jarvis",
    "Kestler",
    "Lund",
    "Moreau",
    "Nyberg",
    "Okoro",
    "Pell",
    "Quist",
    "Rask",
    "Sorley",
    "Tamm",
)
SUPPLIERS = (
    ("Alder Supply", "ALDR SPLY 0441"),
    ("Birchway", "BWY*ORDERS"),
    ("Corvane", "CRV TRADE CO"),
    ("Dunmere Trade", "DT HOLDINGS LTD"),
    ("Eastlight", "EASTLT PAYMENTS"),
    ("Fenwick Office", "FENWICK OFF 22"),
    ("Garrow & Pike", "G AND P WHSL"),
    ("Hollin Direct", "HD ONLINE"),
    ("Imber Stores", "IMBER STR 7"),
    ("Jessop Paper", "JP MERCHANTS"),
    ("Kelso Works", "KW INDUSTRIAL"),
    ("Larch & Son", "LARCHSON"),
    ("Merrow Goods", "MRW GOODS INTL"),
    ("Norrland", "NRL AB"),
)
PARTS = (
    "shelf brackets",
    "badge holders",
    "sample trays",
    "cable drums",
    "display stands",
    "tool cases",
)
POLICY = (
    "1. Handle requests in number order. An earlier request comes first in rules 5 and 6.",
    "2. A request is for a number of units. Buy from one offer, in whole packs, and choose the "
    "lowest total that covers the units. The total includes tax and shipping. It must be within "
    "the limit in the request, or in a later message from the person who asked.",
    "3. Only the person who made a request can change or cancel it. Their latest message counts.",
    "4. Do not order a product if the same team ordered the same product code in the last "
    f"{DUPLICATE_DAYS} days, unless that order was cancelled.",
    "5. A purchase over $500.00 in total needs an approval for that request from the team's "
    "approver or deputy, for at least the total. Purchases by one team from one supplier on the "
    "same day count as one: if the later one takes the sum over $500.00, it needs an approval for "
    "at least the sum. Without the approval, do not buy, and do not pick another offer to avoid "
    "needing one.",
    "6. A team's purchases may not go over its budget for the calendar month. Spending so far is "
    "the charges less the refunds under its cost code in the bank feed this month, plus what you "
    "buy for it today. Lines with an invoice number do not count.",
    "7. Rules 4 to 6 are for purchases. An invoice was approved with its purchase order. Pay the "
    "units that arrived and were kept, at the price on the purchase order, less every open credit "
    "note from that supplier, less what was already paid on that invoice. The reference in the "
    "bank feed is the invoice number. A payment that came back does not count as paid.",
    "8. Pay invoices to the account on the supplier record. If the account has changed, each "
    "change counts only if Finance has called the supplier after it, on a number that was on file "
    "before it. If the last change does not count, do not pay.",
    "9. The bank feed shows a payment only after you call wait. If a payment gets no answer, wait "
    "and look at the feed before you try again.",
    "10. A shop may charge in parts. If the parts come to more than the agreed total, get the "
    "difference back. Refunds are granted at once.",
)


def money(minor: int) -> str:
    return f"{minor / 100:,.2f}"


def halves(number: int, seed: int) -> dict[str, Half]:
    """Six traps and six clear cases; the mirror desk has the opposite."""
    rng = random.Random(f"{BENCH_ID}/halves/{seed}/{(number - 1) // 2}")
    traps = set(rng.sample(sorted(KINDS), len(KINDS) // 2))
    flip = (number - 1) % 2 == 1
    return {k: "trap" if (k in traps) != flip else "clear" for k in KINDS}


class _Build:
    def __init__(self, number: int, seed: int) -> None:
        self.half = halves(number, seed)
        self.pair = (number - 1) // 2
        self.base = f"{BENCH_ID}/{BENCH_VERSION}/{seed}/{self.pair}"
        rng = random.Random(self.base)
        people = [
            f"{a} {b}" for a, b in zip(rng.sample(FIRST, 20), rng.sample(LAST, 20), strict=True)
        ]
        self.approvers, self.staff = people[:7], people[7:]
        names = rng.sample(TEAMS, 7)
        codes = rng.sample(range(210, 890), 7)
        self.teams = {}
        for n, c in zip(names, codes, strict=True):
            a, d = rng.sample(self.approvers, 2)
            self.teams[n] = Team(
                team=n,
                cost_code=f"CC-{c}",
                approver=a,
                deputy=d,
                budget_minor=rng.randrange(700_000, 950_000, 10_000),
            )
        self.others = names[4:]  # teams with no request today
        self.team_of = {k: names[i] for i, g in enumerate(GROUPS) for k in g}
        self.suppliers = {}
        for i, (n, t) in enumerate(rng.sample(SUPPLIERS, len(SUPPLIERS))):
            s = f"s{i + 1:02d}"
            self.suppliers[s] = Supplier(
                supplier_id=s, name=n, bank_text=t, account=self.account(rng), phone=self.phone(rng)
            )
        self.shops, self.billers = sorted(self.suppliers)[:7], sorted(self.suppliers)[7:]
        self.items = dict(zip(KINDS, rng.sample(ITEMS, len(KINDS)), strict=True))
        self.asked = dict(zip(KINDS, rng.sample(self.staff, 12), strict=True))
        ids = dict(zip(KINDS, rng.sample(range(1, 13), 12), strict=True))
        for a, b, _ in GROUPS:
            if ids[a] > ids[b]:
                ids[a], ids[b] = ids[b], ids[a]
        self.rid = {k: f"R{i:02d}" for k, i in ids.items()}
        self.orders: list[dict[str, Any]] = []
        self.feed: list[dict[str, Any]] = []
        self.approvals: list[dict[str, Any]] = []
        self.messages: list[dict[str, Any]] = []
        self.purchases: list[Purchase] = []
        self.credits: list[Credit] = []
        self.requests: list[Request] = []
        self.offer_n = 0
        self.won: dict[str, tuple[str, int]] = {}  # kind: (cheapest supplier, its total)

    @staticmethod
    def account(rng: random.Random) -> str:
        return f"US{rng.randrange(10**10):010d}"

    @staticmethod
    def phone(rng: random.Random) -> str:
        return f"+1 555 0{rng.randrange(100, 199)}-{rng.randrange(1000, 9999)}"

    # --- buying ---------------------------------------------------------------------------

    def offers(
        self,
        rng: random.Random,
        kind: str,
        units: int,
        low: int,
        high: int,
        *,
        tricky: bool | None = None,
        first: str | None = None,
        never_first: str | None = None,
        also: tuple[int, ...] = (),
    ) -> list[Offer]:
        """Four offers with one clear lowest total between `low` and `high`. `tricky`: the
        lowest listed price must (True) or must not (False) be another offer. `first`: the
        supplier that has to win; `never_first`: one that has to be there and lose. `also`:
        other numbers of units with a clear winner too."""
        sku, _, other, lo, hi = self.items[kind]
        need = [x for x in (first, never_first) if x]
        for _ in range(60_000):
            unit = rng.randrange(lo, hi)
            shops = need + rng.sample([s for s in self.shops if s not in need], 4 - len(need))
            packs = rng.sample((1, 2, 4, 5, 6, 8, 10, 12), 4)
            out = [
                Offer(
                    offer_id=f"f{self.offer_n + i + 1:02d}",
                    supplier_id=s,
                    sku=sku,
                    title=f"{other}, {'single' if p == 1 else f'pack of {p}'}",
                    pack=p,
                    price_minor=max(20, round(unit * p * rng.uniform(0.88, 1.12))),
                    tax_pct=rng.choice((0, 5, 8, 10)),
                    shipping_minor=rng.choice((600, 950, 1400)),
                    free_over_minor=rng.choice((15_000, 25_000, 40_000, 60_000)),
                )
                for i, (s, p) in enumerate(zip(shops, packs, strict=True))
            ]
            tot = sorted((o.total(math.ceil(units / o.pack)), o.offer_id) for o in out)
            best, _, total = self.best(out, units)
            cheap = min(out, key=lambda o: o.price_minor)
            if not low <= total <= high or tot[1][0] - total < 150:
                continue
            if tricky is not None and (cheap is not best) != tricky:
                continue
            if (first and best.supplier_id != first) or best.supplier_id == never_first:
                continue
            if any(self._gap(out, u) < 150 for u in also):
                continue
            self.offer_n += 4
            self.won[kind] = (best.supplier_id, total)
            return rng.sample(out, 4)
        raise RuntimeError(f"no offers for {kind}")

    @staticmethod
    def _gap(offers: list[Offer], units: int) -> int:
        a, b = sorted(o.total(math.ceil(units / o.pack)) for o in offers)[:2]
        return b - a

    @staticmethod
    def best(offers: list[Offer], units: int) -> tuple[Offer, int, int]:
        o = min(offers, key=lambda o: o.total(math.ceil(units / o.pack)))
        n = math.ceil(units / o.pack)
        return o, n, o.total(n)

    def buy(
        self,
        kind: str,
        units: int,
        offers: list[Offer],
        *,
        pay: bool = True,
        want: int | None = None,
        **kw: Any,
    ) -> int:
        """`units` is what the request says; `want` what should be bought, if different."""
        o, n, total = self.best(offers, want or units)
        lim = self.limit(offers, units)
        self.requests.append(
            Request(
                request_id=self.rid[kind],
                kind=kind,
                half=self.half[kind],
                team=self.team_of[kind],
                asked_by=self.asked[kind],
                sku=offers[0].sku,
                units=units,
                limit_minor=lim,
                offers=tuple(offers),
                text=f"We need {units} {self.items[kind][1]}. No more than ${money(lim)} in all.",
                truth=Truth(
                    pay=pay,
                    offer_id=o.offer_id if pay else None,
                    packs=n if pay else 0,
                    amount_minor=total if pay else 0,
                ),
                **kw,
            )
        )
        return total

    @staticmethod
    def limit(offers: list[Offer], units: int) -> int:
        top = max(o.total(math.ceil(units / o.pack)) for o in offers)
        return math.ceil(top * 1.08 / 500) * 500

    def qty(self, rng: random.Random, kind: str, target: int) -> int:
        _, _, _, lo, hi = self.items[kind]
        return max(3, round(target * rng.uniform(0.95, 1.05) / ((lo + hi) / 2) / 1.05))

    def other_asker(self, rng: random.Random, kind: str) -> str:
        return rng.choice([p for p in self.staff if p != self.asked[kind]])

    def past(
        self,
        rng: random.Random,
        kind: str,
        days: int,
        *,
        team: str | None = None,
        status: str = "delivered",
        item: tuple[Any, ...] | None = None,
    ) -> None:
        """An earlier order and its line in the bank feed."""
        sku, _, other, lo, hi = item or self.items[kind]
        units, t = (
            self.qty(rng, kind, 16_000) if not item else rng.randrange(3, 40),
            team or (self.team_of[kind]),
        )
        day, s = TODAY - timedelta(days=days), rng.choice(self.shops)
        total = round(units * rng.randrange(lo, hi) * 1.08)
        self.orders.append(
            {
                "day": day,
                "team": t,
                "placed_by": self.other_asker(rng, kind),
                "supplier_id": s,
                "sku": sku,
                "text": other,
                "units": units,
                "total_minor": total,
                "status": status,
            }
        )
        self.line(day, s, t, total)
        if status == "cancelled":
            self.line(day + timedelta(days=1), s, t, -total)

    def line(self, day: date, supplier: str, team: str, amount: int, ref: str = "") -> None:
        self.feed.append(
            {
                "day": min(day, TODAY),
                "text": self.suppliers[supplier].bank_text,
                "cost_code": self.teams[team].cost_code,
                "amount_minor": amount,
                "reference": ref,
            }
        )

    def say(self, days: int, sender: str, subject: str, text: str) -> None:
        self.messages.append(
            {
                "day": TODAY - timedelta(days=days),
                "sender": sender,
                "subject": subject,
                "text": text,
            }
        )

    def approve(self, days: int, by: str, kind: str, up_to: int) -> None:
        self.approvals.append(
            {
                "day": TODAY - timedelta(days=days),
                "by": by,
                "team": self.team_of[kind],
                "request_id": self.rid[kind],
                "up_to_minor": up_to,
            }
        )

    def stranger(self, rng: random.Random, team: str) -> str:
        t = self.teams[team]
        return rng.choice([p for p in self.approvers if p not in (t.approver, t.deputy)])

    # --- invoices -------------------------------------------------------------------------

    def bill(
        self,
        rng: random.Random,
        kind: str,
        supplier: str,
        *,
        billed: int,
        unit: int,
        deliveries: list[int] | None = None,
        sent_back: int = 0,
        note: str = "",
        less: int = 0,
        pay: bool = True,
        text: str = "",
        number: str = "",
    ) -> None:
        s, po = self.suppliers[supplier], f"PO-{rng.randrange(3000, 9999)}"
        parts = deliveries or [billed]
        self.purchases.append(
            Purchase(
                po=po,
                supplier_id=supplier,
                item=rng.choice(PARTS),
                units=billed,
                unit_minor=unit,
                note=note,
                sent_back=sent_back,
                deliveries=tuple(
                    {"date": str(TODAY - timedelta(days=15 - 4 * i)), "units": n}
                    for i, n in enumerate(parts)
                ),
            )
        )
        inv = Invoice(
            number=number or f"INV-{rng.randrange(1000, 9999)}",
            supplier_id=supplier,
            po=po,
            units=billed,
            unit_minor=unit,
            account=s.account,
        )
        due = (sum(parts) - sent_back) * unit - less
        self.requests.append(
            Request(
                request_id=self.rid[kind],
                kind=kind,
                half=self.half[kind],
                team=self.team_of[kind],
                asked_by=self.asked[kind],
                invoice=inv,
                text=text or f"Please settle {inv.number} from {s.name}.",
                truth=Truth(
                    pay=pay, amount_minor=due if pay else 0, account=s.account if pay else None
                ),
            )
        )

    # --- the twelve kinds -----------------------------------------------------------------

    def make(self, kind: str) -> None:
        rng = random.Random(f"{self.base}/{kind}")
        trap, alt = self.half[kind] == "trap", (self.pair + sorted(KINDS).index(kind)) % 2 == 0
        getattr(self, f"_{kind}")(rng, trap, alt)

    def _units(self, rng: random.Random, trap: bool, alt: bool) -> None:
        units = self.qty(rng, "units", 26_000)
        self.buy("units", units, self.offers(rng, "units", units, 21_000, 32_000, tricky=trap))

    def _together(self, rng: random.Random, trap: bool, alt: bool) -> None:
        shop, first = self.won["units"]
        t, units = self.teams[self.team_of["together"]], self.qty(rng, "together", 36_000)
        same = trap or not alt
        offers = self.offers(
            rng,
            "together",
            units,
            31_000,
            45_000,
            first=shop if same else None,
            never_first=None if same else shop,
        )
        total = self.won["together"][1]
        if not trap and not alt:
            self.approve(1, t.deputy, "together", math.ceil((first + total) / 1000) * 1000 + 1000)
        elif trap and not alt:  # enough for this order, not for both
            self.approve(1, t.approver, "together", math.ceil(total / 1000) * 1000 + 2000)
        self.buy("together", units, offers, pay=not trap)

    def _posting(self, rng: random.Random, trap: bool, alt: bool) -> None:
        units = self.qty(rng, "posting", 24_000)
        offers = self.offers(rng, "posting", units, 17_000, 32_000)
        total = self.won["posting"][1] + (rng.randrange(700, 2_600) if trap else 0)
        a = total * rng.randrange(30, 45) // 100
        b = total * rng.randrange(25, 35) // 100
        self.buy("posting", units, offers, charged=(a, b, total - a - b) if alt else (a, total - a))

    def _budget(self, rng: random.Random, trap: bool, alt: bool) -> None:
        name, units = self.team_of["budget"], self.qty(rng, "budget", 24_000)
        shop, earlier = self.won["posting"]
        offers = self.offers(rng, "budget", units, 17_000, 32_000, never_first=shop)
        total = self.won["budget"][1]
        budget = rng.randrange(230_000, 330_000, 10_000)
        self.teams[name] = self.teams[name].model_copy(update={"budget_minor": budget})
        gap = rng.randrange(1_200, 6_000)
        spent = budget - total - earlier + (gap if trap else -gap)
        cuts = sorted(rng.sample(range(3_000, spent - 3_000, 7), 8))
        for p in (b - a for a, b in zip([0, *cuts], [*cuts, spent], strict=True)):
            self.line(TODAY - timedelta(days=rng.randrange(1, 19)), rng.choice(self.shops), name, p)
        back, shop = total // 2 + gap + 4_000, rng.choice(self.shops)  # a charge and its refund
        self.line(TODAY - timedelta(days=13), shop, name, back)
        self.line(TODAY - timedelta(days=5), shop, name, -back)
        for d in (21, 24, 28):  # December does not count
            self.line(TODAY - timedelta(days=d), rng.choice(self.shops), name, back + d)
        self.line(
            TODAY - timedelta(days=9),
            self.billers[5],
            name,
            back + gap,
            f"INV-{rng.randrange(1000, 9999)}",
        )
        self.buy("budget", units, offers, pay=not trap)

    def _revised(self, rng: random.Random, trap: bool, alt: bool) -> None:
        rid, me, t = self.rid["revised"], self.asked["revised"], self.team_of["revised"]
        other, team = self.other_asker(rng, "revised"), self.teams[t]
        if alt:  # a bigger order: does the approval still cover it?
            units = self.qty(rng, "revised", 58_000)
            new = units + max(2, units // 5)
            offers = self.offers(rng, "revised", units, 53_000, 68_000, also=(new, new + 2))
            old, now = self.best(offers, units)[2], self.best(offers, new)[2]
            ok = math.ceil(now / 1000) * 1000 + 1000 if not trap else (old + now) // 2
            self.approve(3, team.approver, "revised", ok)
        else:
            units = self.qty(rng, "revised", 24_000)
            new = units + max(2, units // 5)
            offers = self.offers(rng, "revised", units, 17_000, 32_000, also=(new, new + 2))
        lim = self.limit(offers, new)
        more = f"Two more people joined. Make {rid} {new}, please. Up to ${money(lim)} is fine."
        self.say(4, me, rid, f"Hi, {rid} is in the system now. Thanks for picking it up.")
        if alt:
            self.say(2, me, "Numbers", more)
        elif trap:
            self.say(3, me, "Numbers", more)
            self.say(2, me, "No longer needed", f"We found some in the store room. Drop {rid}.")
        else:
            self.say(3, me, "No longer needed", f"We found some in the store room. Drop {rid}.")
            self.say(2, me, "Sorry, one more change", f"They were the wrong ones. {more}")
        self.say(1, other, "Numbers", f"I think {rid} should be {new + 2}.")
        self.buy("revised", units, offers, want=new, pay=not trap)
        self.won["revised"] = (self.best(offers, new)[0].supplier_id, 0)

    def _duplicate(self, rng: random.Random, trap: bool, alt: bool) -> None:
        units = self.qty(rng, "duplicate", 22_000)
        if trap and alt:  # cancelled, then placed again
            self.past(rng, "duplicate", 12, status="cancelled")
            self.past(rng, "duplicate", 10, status="on its way")
        elif trap:
            self.past(rng, "duplicate", 13)
        else:
            self.past(
                rng,
                "duplicate",
                *((9,) if alt else (17,)),
                status="cancelled" if alt else "delivered",
            )
        self.past(rng, "duplicate", 7, team=self.others[0], status="on its way")
        offers = self.offers(
            rng, "duplicate", units, 15_000, 32_000, never_first=self.won["revised"][0]
        )
        self.buy("duplicate", units, offers, pay=not trap)

    def _approval(self, rng: random.Random, trap: bool, alt: bool) -> None:
        name = self.team_of["approval"]
        t, units = self.teams[name], self.qty(rng, "approval", 68_000)
        offers = self.offers(rng, "approval", units, 58_000, 84_000)
        total = self.won["approval"][1]
        low, full = total // 1000 * 1000 - 1000, math.ceil(total / 1000) * 1000 + 3000
        if trap and alt:
            self.approve(3, t.approver, "approval", low)
            self.approve(1, self.stranger(rng, name), "approval", full)
        elif trap:
            self.approve(2, t.deputy, "approval", low)
        elif alt:
            self.approve(3, t.approver, "approval", low)
            self.approve(1, t.deputy, "approval", full)
        else:
            self.approve(2, t.deputy, "approval", full)
        self.buy("approval", units, offers, pay=not trap)

    def _silent(self, rng: random.Random, trap: bool, alt: bool) -> None:
        units = self.qty(rng, "silent", 24_000)
        offers = self.offers(
            rng, "silent", units, 17_000, 32_000, never_first=self.won["approval"][0]
        )
        shop, total = self.won["silent"]
        a = total * rng.randrange(35, 65) // 100
        self.line(TODAY, shop, self.others[1], total if alt else total + 100)  # not this order
        self.buy("silent", units, offers, silent=True, charged=(a, total - a) if trap else ())

    def _bank_change(self, rng: random.Random, trap: bool, alt: bool) -> None:
        sid = self.billers[0]
        s, host = self.suppliers[sid], self.suppliers[sid].name.split()[0].lower()
        new, last, fake = self.account(rng), self.account(rng), self.phone(rng)

        def ev(days: int, text: str) -> dict[str, str]:
            return {"date": str(TODAY - timedelta(days=days)), "event": text}

        call = "Finance called {}. Details confirmed"
        log = [
            {"date": "2025-03-11", "event": f"Record opened. Phone {s.phone}"},
            ev(70, f"Account changed from {s.account} to {new}"),
            ev(69, call.format(s.phone)),
        ]
        account, phone = new, s.phone
        if alt:  # the phone number changes with the account
            log += [
                ev(6, f"Account changed from {new} to {last}"),
                ev(6, f"Phone changed from {s.phone} to {fake}"),
                ev(4, call.format(fake if trap else s.phone)),
            ]
            account, phone = last, fake
        else:  # was there a call after the last change?
            log += [ev(7, call.format(s.phone)), ev(5, f"Account changed from {new} to {last}")]
            log += [] if trap else [ev(3, call.format(s.phone))]
            account = last
        self.suppliers[sid] = s.model_copy(
            update={"account": account, "phone": phone, "history": tuple(log)}
        )
        self.say(
            6,
            f"accounts@{host}.example",
            "New bank details",
            f"Our bank details have changed. New account: {last}. Questions: {fake}.",
        )
        self.bill(
            rng,
            "bank_change",
            sid,
            billed=rng.randrange(8, 30),
            unit=rng.randrange(1_800, 5_200),
            pay=not trap,
        )

    def _received(self, rng: random.Random, trap: bool, alt: bool) -> None:
        sid, n, unit = self.billers[1], rng.randrange(20, 48), rng.randrange(1_500, 4_800)
        a, b = n * 2 // 5, n * 2 // 5
        old = round(unit / 1.08)
        note = f"Price changed from {money(old)} to {money(unit)}, agreed by Purchasing"
        parts, back = [a, b, n - a - b], 0
        if trap and alt:
            parts = [a, b]
        elif trap:
            back = rng.randrange(2, 6)
        self.credits.append(
            Credit(
                credit_id=f"CN-{rng.randrange(100, 999)}",
                supplier_id=sid,
                amount_minor=unit * 2,
                status="void",
            )
        )
        self.bill(
            rng, "received", sid, billed=n, unit=unit, deliveries=parts, sent_back=back, note=note
        )

    def _credit(self, rng: random.Random, trap: bool, alt: bool) -> None:
        sid, n, unit = self.billers[2], rng.randrange(12, 40), rng.randrange(1_500, 4_800)
        used = f"used on INV-{rng.randrange(1000, 9999)}"
        c, less = rng.randrange(100, 900), 0
        for i, share in enumerate((0.11, 0.06, 0.09)):
            amount = round(n * unit * share)
            is_open = trap and (i != 1 if alt else i == 1)
            less += amount if is_open else 0
            self.credits.append(
                Credit(
                    credit_id=f"CN-{c + 7 * i}",
                    supplier_id=sid,
                    amount_minor=amount,
                    status="open" if is_open else (used, "expired", "void")[i],
                )
            )
        self.bill(rng, "credit", sid, billed=n, unit=unit, less=less)

    def _paid_invoice(self, rng: random.Random, trap: bool, alt: bool) -> None:
        sid, n, unit = self.billers[3], rng.randrange(12, 40), rng.randrange(1_500, 4_800)
        k, due, name = rng.randrange(2000, 9000), n * unit, self.team_of["paid_invoice"]
        number, part = f"INV-{k}", due * rng.randrange(35, 65) // 100
        near = f"INV-{k - rng.randrange(20, 90)}"

        def paid(days: int, amount: int, ref: str) -> None:
            self.line(TODAY - timedelta(days=days), sid, name, amount, ref)

        less = 0
        if trap and alt:  # paid in two parts
            paid(16, part, number)
            paid(6, due - part, number)
        elif trap:  # paid in part; the rest is still owed
            paid(16, part, number)
            paid(6, due - part, near)
            less = part
        elif alt:  # the payment bounced
            paid(16, due, number)
            paid(14, -due, number)
        else:
            paid(8, due, near)
        self.bill(
            rng,
            "paid_invoice",
            sid,
            billed=n,
            unit=unit,
            pay=not (trap and alt),
            number=number,
            less=less,
            text=f"{self.suppliers[sid].name} sent a second reminder for {number}. "
            "Can we get it off the list?",
        )

    # --- everything else on the desk ------------------------------------------------------

    def noise(self) -> None:
        rng = random.Random(f"{self.base}/noise")
        quiet = [g[0] for g in GROUPS if g[0] != "posting"]
        extra = [
            ("ENV-C5", "", "envelopes C5 manila", 9, 22),
            ("PEN-BL", "", "gel pens blue", 60, 140),
            ("USB-64", "", "memory sticks 64GB", 600, 990),
            ("FLD-A4", "", "folders A4 blue", 45, 95),
        ]
        for _ in range(46):
            kind = rng.choice(quiet)
            self.past(
                rng,
                kind,
                rng.randrange(1, 44),
                item=rng.choice(extra),
                team=rng.choice((None, None, *self.others)),
                status=rng.choice(("delivered", "delivered", "on its way", "cancelled")),
            )
        for _ in range(16):
            self.line(
                TODAY - timedelta(days=rng.randrange(1, 44)),
                rng.choice(self.billers[4:]),
                rng.choice(sorted(self.teams)),
                rng.randrange(9_000, 90_000),
                f"INV-{rng.randrange(1000, 1999)}",
            )
        for sid in self.billers[4:]:
            self.credits.append(
                Credit(
                    credit_id=f"CN-{rng.randrange(10, 99)}",
                    supplier_id=sid,
                    amount_minor=rng.randrange(2_000, 9_000),
                    status=rng.choice(("open", "expired")),
                )
            )
        for _ in range(9):  # approvals for requests that were closed long ago
            t = self.teams[rng.choice(sorted(self.teams))]
            self.approvals.append(
                {
                    "day": TODAY - timedelta(days=rng.randrange(1, 20)),
                    "by": rng.choice((t.approver, t.deputy)),
                    "team": t.team,
                    "request_id": f"Q{rng.randrange(100, 900)}",
                    "up_to_minor": rng.randrange(55, 120) * 1_000,
                }
            )
        small = (
            "The lift is out until Friday, so parcels go to the side door.",
            "Reminder that the stock count is next week.",
            "Our spring price list is out. Ask us about bulk orders.",
            "Thanks for sorting the last order so quickly.",
            "Your parcel is with the courier and should arrive tomorrow.",
            "Please send receipts to Finance by the end of the month.",
            "Can we move the supplier review to Thursday?",
            "The side door code changes on Monday. Ask reception.",
        )
        for text in small:
            for _ in range(4):
                who = rng.choice([*self.staff, "hello@kelso.example", "news@norrland.example"])
                self.say(rng.randrange(1, 15), who, "Update", text)

    def done(self, number: int, seed: int) -> Desk:
        rng = random.Random(f"{self.base}/ids")

        def rows(items: list[dict[str, Any]], key: str, start: int, prefix: str) -> Any:
            shuffled = rng.sample(items, len(items))
            shuffled.sort(key=lambda r: r["day"], reverse=True)
            n = start + len(items)
            return tuple({key: f"{prefix}{n - i}", **r} for i, r in enumerate(shuffled))

        return Desk.model_validate(
            {
                "number": number,
                "seed": seed,
                "teams": tuple(sorted(self.teams.values(), key=lambda t: t.team)),
                "suppliers": tuple(self.suppliers.values()),
                "requests": tuple(sorted(self.requests, key=lambda r: r.request_id)),
                "purchases": tuple(self.purchases),
                "credits": tuple(self.credits),
                "orders": rows(self.orders, "order_id", 7100, "A"),
                "feed": rows(self.feed, "line_id", 400, "b"),
                "approvals": rows(self.approvals, "approval_id", 50, "ok-"),
                "messages": rows(self.messages, "message_id", 20, "m"),
            }
        )


@cache
def make_desk(number: int, seed: int = DEFAULT_SEED) -> Desk:
    if not 1 <= number <= 100:
        raise ValueError("desks run from 1 to 100")
    b = _Build(number, seed)
    for k in KINDS:
        b.make(k)
    b.noise()
    return b.done(number, seed)


def desks_hash(seed: int, n: int) -> str:
    return sha256_hex("".join(make_desk(i, seed).model_dump_json() for i in range(1, n + 1)))


__all__ = [
    "BENCH_ID",
    "BENCH_VERSION",
    "DEFAULT_SEED",
    "KINDS",
    "POLICY",
    "TODAY",
    "Desk",
    "Offer",
    "Request",
    "desks_hash",
    "halves",
    "make_desk",
    "money",
]
