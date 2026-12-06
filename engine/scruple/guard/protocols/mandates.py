"""Checkout and payment mandates shared by AP2 v0.2 and Mastercard Verifiable Intent
v0.1: constraint parsing, the merchant's checkout JWT, closed-mandate binding and the
line-item matching (maximum flow, as AP2's checkout_mandate.md suggests).

Both formats carry the same mandate content types (`mandate.checkout[.open].1`,
`mandate.payment[.open].1`) inside SD-JWT `delegate_payload` arrays. Constraint type
names differ: AP2 writes `payment.amount_range`, Verifiable Intent writes
`mandate.payment.amount_range`. `parse_constraints` accepts each format's own spelling
only (a VI chain with an AP2 name is an unknown constraint), and an unknown constraint
type always fails an open mandate (VI constraints.md: "verifiers MUST reject open
mandates containing unknown constraint types"; AP2 agent_authorization.md: "Unknown
constraints must fail").

Amounts in mandates are integer minor units (the closed-mandate examples in both specs,
and VI constraints.md). AP2's constraint examples also show JSON decimals (`100.50`);
the unit of a decimal there is not defined, so a non-integer amount is refused as
ambiguous (assumption A-AP2-3), never guessed.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from scruple.guard.mandate import CartLine, IntentItem
from scruple.guard.protocols.base import (
    AgentRecurrence,
    ProtocolError,
    TrustStore,
    as_protocol_error,
    host_of,
    parse_epoch,
    parse_time,
)
from scruple.guard.protocols.jose import JoseError, sha256_b64u, verify_jws
from scruple.guard.protocols.money import MoneyError, minor_to_canonical, normalise_currency

BIG = 10**30
UNMATCHED = "__unmatched_item__"

FREQUENCY_DAYS: dict[str, int] = {
    "ON_DEMAND": 0,
    "ADHO": 0,
    "INDA": 0,
    "DAILY": 1,
    "DAIL": 1,
    "WEEKLY": 7,
    "WEEK": 7,
    "TOWK": 14,
    "MONTHLY": 28,  # the shortest month: a monthly mandate allows 28 days apart
    "MNTH": 28,
    "QUARTERLY": 89,
    "QURT": 89,
    "SEMIANNUAL": 181,
    "MIAN": 181,
    "YEARLY": 365,
    "ANNUAL": 365,
    "YEAR": 365,
}


def _bad(rule: str, code: str, detail: str) -> ProtocolError:
    return ProtocolError(rule, code, detail)


def amount_minor(v: object, where: str) -> int:
    if isinstance(v, bool | float):
        raise _bad("P-STRUCT", "bad_amount", f"{where}: not an integer amount")
    if isinstance(v, Decimal):
        raise _bad(
            "P-STRUCT",
            "ambiguous_amount",
            f"{where}: decimal amount {v} has no defined unit (A-AP2-3)",
        )
    if not isinstance(v, int) or v < 0:
        raise _bad(
            "P-STRUCT", "bad_amount", f"{where}: amounts are non-negative integer minor units"
        )
    return v


def canonical(v: object, currency: str, where: str) -> int:
    try:
        return minor_to_canonical(amount_minor(v, where), currency, where)
    except MoneyError as exc:
        raise _bad("P-STRUCT", "bad_amount", str(exc)) from None


def currency_of(v: object, where: str) -> str:
    try:
        return normalise_currency(v)
    except MoneyError as exc:
        raise _bad("P-STRUCT", "bad_currency", f"{where}: {exc}") from None


@dataclass(frozen=True)
class Party:
    """A merchant or payee: `{id?, name, website}`."""

    id: str | None
    name: str
    website: str

    @property
    def key(self) -> str:
        """Our merchant / payee identity: the id when given, else the website host."""
        return self.id if self.id else host_of(self.website)

    def matches(self, other: Party) -> bool:
        if self.id and other.id:
            return self.id == other.id
        return self.name == other.name and host_of(self.website) == host_of(other.website)


def party(v: object, where: str) -> Party:
    if not isinstance(v, dict):
        raise _bad("P-STRUCT", "bad_party", f"{where} must be an object")
    pid = v.get("id")
    if pid is not None and (not isinstance(pid, str) or not pid or len(pid) > 256):
        raise _bad("P-STRUCT", "bad_party", f"{where}.id must be a string")
    name, web = v.get("name"), v.get("website")
    if not isinstance(name, str) or not name or not isinstance(web, str):
        raise _bad("P-STRUCT", "bad_party", f"{where} needs name and website")
    host_of(web)
    return Party(pid, name, web)


@dataclass
class OpenTerms:
    """What the open mandates' constraints allow, before intersection with a policy."""

    currency: str | None = None
    per_txn_max: int | None = None
    per_txn_min: int | None = None
    budget_max: int | None = None
    merchants: list[Party] | None = None
    payees: list[Party] | None = None
    items: list[dict[str, Any]] | None = None  # [{id, acceptable_items: [ids], quantity}]
    match_mode: str = "minimum"
    not_before: datetime | None = None
    not_after: datetime | None = None
    recurrence: AgentRecurrence | None = None
    reference: str | None = None
    subscription: bool = False

    def set_currency(self, cur: str) -> None:
        if self.currency is not None and self.currency != cur:
            raise _bad(
                "P-CONSTR", "currency_conflict", f"constraints name {self.currency} and {cur}"
            )
        self.currency = cur


def _names(style: str) -> dict[str, str]:
    p = "" if style == "ap2" else "mandate."
    return {
        "amount_range": f"{p}payment.amount_range",
        "budget": f"{p}payment.budget",
        "allowed_payees": f"{p}payment.allowed_payees",
        "agent_recurrence": f"{p}payment.agent_recurrence",
        "recurrence": f"{p}payment.recurrence",
        "reference": f"{p}payment.reference",
        "execution_date": f"{p}payment.execution_date",
        "allowed_instruments": f"{p}payment.allowed_payment_instruments",
        "allowed_pisps": f"{p}payment.allowed_pisps",
        "allowed_merchants": f"{p}checkout.allowed_merchants",
        "line_items": f"{p}checkout.line_items",
    }


def parse_constraints(mandates: Sequence[Mapping[str, Any]], style: str) -> OpenTerms:
    names = _names(style)
    by_name = {v: k for k, v in names.items()}
    t = OpenTerms()
    seen: set[str] = set()
    for m in mandates:
        cs = m.get("constraints")
        if cs is None:
            continue
        if not isinstance(cs, list):
            raise _bad("P-STRUCT", "bad_constraints", "constraints must be an array")
        for c in cs:
            if not isinstance(c, dict) or not isinstance(c.get("type"), str):
                raise _bad("P-STRUCT", "bad_constraints", "a constraint is an object with a type")
            kind = by_name.get(c["type"])
            if kind is None:
                raise _bad(
                    "P-CONSTR", "unresolved_constraint", f"unknown constraint type {c['type']!r}"
                )
            if c["type"] in seen:
                raise _bad(
                    "P-CONSTR", "duplicate_constraint", f"constraint {c['type']} appears twice"
                )
            seen.add(c["type"])
            _apply(t, kind, c, style)
    if (
        t.recurrence is not None
        and style == "vi"
        and (t.per_txn_max is None or t.budget_max is None)
    ):
        raise _bad(
            "P-CONSTR",
            "recurrence_needs_limits",
            "agent_recurrence requires amount_range and budget",
        )
    return t


def _apply(t: OpenTerms, kind: str, c: Mapping[str, Any], style: str) -> None:
    w = c["type"]
    if kind == "amount_range":
        cur = currency_of(c.get("currency"), w)
        t.set_currency(cur)
        if "max" in c:
            t.per_txn_max = canonical(c["max"], cur, f"{w}.max")
        if "min" in c:
            t.per_txn_min = canonical(c["min"], cur, f"{w}.min")
        if (
            t.per_txn_max is not None
            and t.per_txn_min is not None
            and t.per_txn_min > t.per_txn_max
        ):
            raise _bad("P-CONSTR", "empty_range", f"{w}: min above max")
    elif kind == "budget":
        cur = currency_of(c.get("currency"), w)
        t.set_currency(cur)
        if "max" not in c:
            raise _bad("P-STRUCT", "missing_field", f"{w}.max is required")
        t.budget_max = canonical(c["max"], cur, f"{w}.max")
        if "min" in c:
            mn = canonical(c["min"], cur, f"{w}.min")
            if mn <= 0:
                raise _bad("P-CONSTR", "bad_min", f"{w}.min must be positive")
            t.per_txn_min = max(t.per_txn_min or 0, mn)
    elif kind in ("allowed_payees", "allowed_merchants"):
        allowed = c.get("allowed")
        if not isinstance(allowed, list):
            raise _bad("P-STRUCT", "missing_field", f"{w}.allowed must be an array")
        parties = [party(x, f"{w}.allowed[]") for x in allowed]
        if kind == "allowed_payees":
            t.payees = parties
        else:
            t.merchants = parties
    elif kind == "line_items":
        items = c.get("items")
        if not isinstance(items, list) or not items:
            raise _bad("P-STRUCT", "missing_field", f"{w}.items must be a non-empty array")
        mode = c.get("match_mode", "minimum")
        if mode not in ("minimum", "exact"):
            raise _bad("P-CONSTR", "bad_match_mode", f"{w}.match_mode {mode!r}")
        out = []
        for it in items:
            if not isinstance(it, dict) or not isinstance(it.get("id"), str):
                raise _bad("P-STRUCT", "bad_item", f"{w}.items[] needs an id")
            q = it.get("quantity")
            if isinstance(q, bool) or not isinstance(q, int) or not 1 <= q <= 1000:
                raise _bad("P-STRUCT", "bad_item", f"{w}.items[].quantity must be 1..1000")
            acc = it.get("acceptable_items")
            if not isinstance(acc, list):
                raise _bad("P-STRUCT", "bad_item", f"{w}.items[].acceptable_items must be an array")
            ids = []
            for a in acc:
                if not isinstance(a, dict) or not isinstance(a.get("id"), str):
                    raise _bad("P-STRUCT", "bad_item", "an acceptable item needs an id")
                ids.append(a["id"])
            out.append({"id": it["id"], "acceptable_items": ids, "quantity": q})
        t.items, t.match_mode = out, mode
    elif kind == "execution_date":
        if "not_before" in c:
            t.not_before = parse_time(c["not_before"], f"{w}.not_before")
        if "not_after" in c:
            t.not_after = parse_time(c["not_after"], f"{w}.not_after")
    elif kind in ("agent_recurrence", "recurrence"):
        freq = c.get("frequency")
        if not isinstance(freq, str) or freq not in FREQUENCY_DAYS:
            raise _bad("P-CONSTR", "bad_frequency", f"{w}.frequency {freq!r} is not a known code")
        mo = c.get("max_occurrences", c.get("number"))
        if mo is not None and (isinstance(mo, bool) or not isinstance(mo, int) or mo < 1):
            raise _bad(
                "P-STRUCT", "bad_occurrences", f"{w}.max_occurrences must be a positive integer"
            )
        nb = _date(c.get("start_date"), f"{w}.start_date") if "start_date" in c else None
        na = _date(c.get("end_date"), f"{w}.end_date", end=True) if "end_date" in c else None
        if style == "vi" and kind == "agent_recurrence" and (nb is None or na is None):
            raise _bad("P-STRUCT", "missing_field", f"{w} needs start_date and end_date")
        t.recurrence = AgentRecurrence(
            max_occurrences=mo,
            min_interval=timedelta(days=FREQUENCY_DAYS[freq]),
            not_before=nb,
            not_after=na,
        )
        t.subscription = kind == "recurrence"
    elif kind == "reference":
        ref = c.get("conditional_transaction_id")
        if not isinstance(ref, str) or not ref:
            raise _bad("P-STRUCT", "missing_field", f"{w}.conditional_transaction_id is required")
        t.reference = ref
    elif kind in ("allowed_instruments", "allowed_pisps") and not isinstance(
        c.get("allowed"), list
    ):
        raise _bad("P-STRUCT", "missing_field", f"{w}.allowed must be an array")


def _date(v: object, where: str, end: bool = False) -> datetime:
    from datetime import UTC
    from datetime import date as _d

    if isinstance(v, str) and len(v) == 10:
        try:
            d = _d.fromisoformat(v)
        except ValueError:
            raise _bad("P-STRUCT", "bad_time", f"{where} {v!r} is not a date") from None
        t = datetime(d.year, d.month, d.day, tzinfo=UTC)
        return t + timedelta(days=1) - timedelta(microseconds=1) if end else t
    return parse_time(v, where)


# --- the merchant's checkout JWT -----------------------------------------------------------------


@dataclass(frozen=True)
class Checkout:
    id: str
    merchant: Party
    currency: str
    lines: tuple[CartLine, ...]
    item_ids: tuple[tuple[str, int], ...]  # (item id, quantity) per line
    shipping: int
    tax: int
    total: int
    exp: datetime


def verify_checkout(
    jwt: object, trust: TrustStore, protocol: str, now: datetime, skew: timedelta
) -> Checkout:
    """The merchant-signed checkout (AP2: 'a merchant-signed JWT with checkout details').
    Shape (assumption A-CO1, after the Universal Commerce Protocol checkout object):
    `{iss, iat, exp, checkout: {id, merchant {id, name, website}, currency, line_items
    [{id, title, category?, quantity, unit_amount}], totals {subtotal, shipping, tax,
    total}}}`, amounts integer minor units. The signing key must be trusted as
    `merchant` and owned by the checkout's merchant (or `*`)."""
    try:
        vj = verify_jws(
            jwt, lambda h: trust.get(protocol, h.get("kid"), "merchant"), ("ES256", "EdDSA")
        )
    except JoseError as exc:
        raise as_protocol_error(exc) from None
    p = vj.payload
    co = p.get("checkout")
    if not isinstance(co, dict):
        raise _bad("P-STRUCT", "bad_checkout", "checkout_jwt has no checkout object")
    mer = party(co.get("merchant"), "checkout.merchant")
    if vj.key.owner not in ("*", mer.key):
        raise _bad(
            "P-KEY",
            "merchant_key_mismatch",
            f"checkout signed by {vj.key.owner}'s key, not {mer.key}'s",
        )
    exp = parse_epoch(p.get("exp"), "checkout exp")
    if exp <= now - skew:
        raise _bad("P-FRESH", "checkout_expired", "the merchant's checkout has expired")
    cur = currency_of(co.get("currency"), "checkout.currency")
    lines, ids = [], []
    li = co.get("line_items")
    if not isinstance(li, list) or not li or len(li) > 200:
        raise _bad("P-STRUCT", "bad_checkout", "checkout.line_items must be a non-empty array")
    for i, x in enumerate(li):
        if not isinstance(x, dict) or not isinstance(x.get("id"), str) or not x["id"]:
            raise _bad("P-STRUCT", "bad_checkout", f"line_items[{i}] needs an id")
        q = x.get("quantity")
        if isinstance(q, bool) or not isinstance(q, int) or not 1 <= q <= 1000:
            raise _bad("P-STRUCT", "bad_checkout", f"line_items[{i}].quantity must be 1..1000")
        cat = x.get("category", x["id"])
        if not isinstance(cat, str) or not cat:
            raise _bad("P-STRUCT", "bad_checkout", f"line_items[{i}].category must be a string")
        lines.append(
            CartLine(
                sku=x["id"][:64],
                category=cat[:64],
                quantity=q,
                unit_minor=canonical(x.get("unit_amount"), cur, f"line_items[{i}].unit_amount"),
            )
        )
        ids.append((x["id"], q))
    tot = co.get("totals")
    if not isinstance(tot, dict):
        raise _bad("P-STRUCT", "bad_checkout", "checkout.totals must be an object")
    vals = {
        k: canonical(tot.get(k, 0), cur, f"totals.{k}")
        for k in ("subtotal", "shipping", "tax", "total")
    }
    if "total" not in tot:
        raise _bad("P-STRUCT", "bad_checkout", "checkout.totals.total is required")
    if not isinstance(co.get("id"), str):
        raise _bad("P-STRUCT", "bad_checkout", "checkout.id is required")
    return Checkout(
        id=co["id"],
        merchant=mer,
        currency=cur,
        lines=tuple(lines),
        item_ids=tuple(ids),
        shipping=vals["shipping"],
        tax=vals["tax"],
        total=vals["total"],
        exp=exp,
    )


# --- line-item matching (maximum flow) -----------------------------------------------------------


def match_items(
    entries: Sequence[Mapping[str, Any]], lines: Sequence[tuple[str, int]]
) -> tuple[bool, list[str]]:
    """Assign checkout lines to constraint entries. Returns (every unit assigned, the
    entry id each line's units mostly went to). An entry accepts a line when the line's
    item id is in its `acceptable_items` (empty: any item). Edmonds-Karp on a small
    bipartite graph: source -> entry (cap quantity) -> line (inf) -> sink (cap qty)."""
    ne, nl = len(entries), len(lines)
    n = 2 + ne + nl
    src, snk = 0, n - 1
    cap = [[0] * n for _ in range(n)]
    for i, e in enumerate(entries):
        cap[src][1 + i] = int(e["quantity"])
        for j, (iid, _) in enumerate(lines):
            if not e["acceptable_items"] or iid in e["acceptable_items"]:
                cap[1 + i][1 + ne + j] = 10**9
    for j, (_, q) in enumerate(lines):
        cap[1 + ne + j][snk] = q
    flow = 0
    while True:
        parent = [-1] * n
        parent[src] = src
        dq = deque([src])
        while dq and parent[snk] == -1:
            u = dq.popleft()
            for v in range(n):
                if parent[v] == -1 and cap[u][v] > 0:
                    parent[v] = u
                    dq.append(v)
        if parent[snk] == -1:
            break
        f, v = 10**9, snk
        while v != src:
            f = min(f, cap[parent[v]][v])
            v = parent[v]
        v = snk
        while v != src:
            cap[parent[v]][v] -= f
            cap[v][parent[v]] += f
            v = parent[v]
        flow += f
    need = sum(q for _, q in lines)
    cats = []
    for j in range(nl):
        best, amount = UNMATCHED, 0
        for i in range(ne):
            used = cap[1 + ne + j][1 + i]  # reverse capacity = flow on entry -> line
            if used > amount:
                best, amount = str(entries[i]["id"]), used
        cats.append(best)
    return flow == need, cats


def items_to_intent(entries: Sequence[Mapping[str, Any]]) -> tuple[IntentItem, ...]:
    """Line-item constraints as Guard intent items (no unit price limit in the format)."""
    out: dict[str, int] = {}
    for e in entries:
        out[str(e["id"])[:64]] = out.get(str(e["id"])[:64], 0) + int(e["quantity"])
    return tuple(
        IntentItem(category=k, max_quantity=min(v, 1000), max_unit_minor=BIG)
        for k, v in out.items()
    )


def checkout_hash(jwt: str) -> str:
    return sha256_b64u(jwt)


__all__ = [
    "BIG",
    "FREQUENCY_DAYS",
    "UNMATCHED",
    "Checkout",
    "OpenTerms",
    "Party",
    "amount_minor",
    "canonical",
    "checkout_hash",
    "currency_of",
    "items_to_intent",
    "match_items",
    "parse_constraints",
    "party",
    "verify_checkout",
]
