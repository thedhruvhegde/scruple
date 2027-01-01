"""After the payment: does what the bank shows match what was decided?

    for d in reconcile(pay.receipts, entries, now=now):
        print(d.kind, d.text)

Give it the receipts of one tenant and the bank lines for the same stretch of time. It trusts
both, so check the receipts first with `verify_chain`."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from functools import cache
from heapq import heapify, heapreplace
from math import ceil, floor
from typing import Any

from .canon import parse
from .client import same_account
from .decide import money, places
from .model import BankEntry, Difference, Intent, Kind, PayError
from .receipt import SCHEMA, Receipt, mask
from .state import reference_key

DAY_MS = 86_400_000
SHUT = {"hold": "held for a person", "stop": "stopped", "voided": "voided",
        "failed": "recorded as failed"}  # fmt: skip


@dataclass
class _Payment:
    """One payment, as its receipts tell it. `back` is exact, in whole units of the currency."""

    intent: Intent
    shut: str | None = "hold"  # a key of SHUT when no approval is open
    sent: bool = False  # the rail was asked to pay, so the bank should show it
    sure: bool = True  # False while the rail has not said how it ended
    at: int = 0  # the last word on the charge
    back: Fraction = Fraction(0)  # what the rail says it returned in all
    back_at: int = 0
    rail_refs: list[str] = field(default_factory=list)
    entries: list[BankEntry] = field(default_factory=list)

    @property
    def want(self) -> Fraction:
        return _units(self.intent.amount_minor, self.intent.currency, self.intent.scale)

    def decided(self, b: Mapping[str, Any]) -> None:
        verdict = "approve" if b["mode"] == "watch" else b["decision"]["verdict"]
        if verdict == "approve" or self.shut:  # a later no does not undo an approval in use
            self.intent = parse(Intent, b["intent"])
            self.shut = None if verdict == "approve" else verdict
            self.at = self.at if self.sent else b["decision"]["decided_at"]

    def heard(self, o: Mapping[str, Any]) -> None:
        status, at = o["status"], o["at"] or self.at
        if o.get("rail_ref"):
            self.rail_refs.append(o["rail_ref"])
        if status == "refunded":
            i = self.intent
            self.back, self.back_at = _units(o["amount_minor"], i.currency, i.scale), at
        elif status in SHUT:
            self.shut, self.sent = status, False
        else:
            self.at, self.sent, self.sure = at, status != "authorized", status != "unknown"
            if self.shut == "failed" and status in ("succeeded", "authorized"):
                self.shut = None  # the rail corrected itself


def reconcile(
    receipts: Iterable[Receipt],
    entries: Iterable[BankEntry],
    *,
    now: int | None = None,
    wait_ms: int = 5 * DAY_MS,
) -> tuple[Difference, ...]:
    """Every difference, for one payment or for thousands. Money the receipts do not explain
    is `no_receipt`: somebody paid without asking. A charge or refund the bank does not show
    yet counts as missing `wait_ms` after the rail reported it; without `now`, at once.

    The same bank line given twice counts once."""
    payments = _payments(receipts)
    moved = [e for e in dict.fromkeys(entries) if e.status == "posted" and e.amount_minor]
    # lines that name their payment first, then charges before returns
    moved.sort(key=lambda e: (not (e.intent or e.rail_ref), e.amount_minor < 0, e.at, e.id))
    find = _finder(payments)
    unknown: list[tuple[BankEntry, Sequence[_Payment]]] = []
    for e in moved:
        p = find(e)
        if isinstance(p, _Payment):
            p.entries.append(e)
        else:
            unknown.append((e, p))

    def late(at: int) -> bool:
        return now is None or now - at >= wait_ms

    out = [d for p in payments.values() for d in _judge(p, late)]
    like: dict[tuple[str | None, str, Fraction], list[_Payment]] = defaultdict(list)
    for p in payments.values():
        if not p.entries and not p.shut:
            for payee in (p.intent.payee, None):
                like[payee, p.intent.currency, p.want].append(p)
    for e, maybe in unknown:
        maybe = maybe or like.get((e.payee, e.currency, _size(e)), ())
        out.append(_no_receipt(e, maybe))
    return tuple(out)


def _units(minor: int, currency: str, scale: int | None = None) -> Fraction:
    return Fraction(minor, 10 ** places(currency, scale))


def _size(e: BankEntry) -> Fraction:
    return _units(abs(e.amount_minor), e.currency)


def _payments(receipts: Iterable[Receipt]) -> dict[str, _Payment]:
    said: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for r in receipts:
        said[r.body["intent"]["id"]].append(r.body)
    if len({b["tenant"] for bodies in said.values() for b in bodies}) > 1:
        raise PayError("mixed_tenants", "Reconcile one tenant at a time: ids may repeat")
    out: dict[str, _Payment] = {}
    for name, bodies in said.items():
        for b in sorted(bodies, key=lambda b: int(b["seq"])):
            if b["schema"] == SCHEMA:
                if name not in out:
                    out[name] = _Payment(parse(Intent, b["intent"]))
                out[name].decided(b)
            elif name in out:
                out[name].heard(b["outcome"])
    return out


def _finder(
    payments: Mapping[str, _Payment],
) -> Callable[[BankEntry], _Payment | Sequence[_Payment]]:
    by_rail: dict[str, list[_Payment]] = defaultdict(list)
    by_reference: dict[str, list[_Payment]] = defaultdict(list)
    for p in payments.values():
        for ref in dict.fromkeys(p.rail_refs):
            by_rail[ref].append(p)
        if p.intent.reference:
            by_reference[reference_key(p.intent.reference)].append(p)

    @cache
    def pool(
        rail_ref: str, reference: str, payee: str | None
    ) -> tuple[list[_Payment], dict[tuple[str, Fraction], list[_Payment]]]:
        found = by_rail.get(rail_ref) or [
            p for p in by_reference.get(reference, ()) if payee in (None, p.intent.payee)
        ]
        sized = defaultdict(list)
        for p in found:
            for size in {p.want, p.back}:
                sized[p.intent.currency, size].append(p)
        return found, sized

    heaps: dict[tuple[Any, ...], list[tuple[tuple[bool, int, bool], int, _Payment]]] = {}

    def find(e: BankEntry) -> _Payment | Sequence[_Payment]:
        """The payment this line belongs to, or the ones it might belong to."""
        if named := payments.get(e.intent or ""):
            return named
        given = "" if e.intent or not e.reference else reference_key(e.reference)
        key = (e.rail_ref or "", given, e.payee)
        found, sized = pool(*key)
        if len(found) == 1:
            return found[0]
        out = e.amount_minor > 0
        same = sized.get((e.currency, _size(e)), ())
        full = (*key, e.currency, _size(e), out)
        if full not in heaps:
            if len({p.intent.payee for p in same}) != 1:
                return found
            heaps[full] = [(_rank(p, out), n, p) for n, p in enumerate(same)]
            heapify(heaps[full])
        # a rank only ever gets worse, so the top is right once it is up to date
        heap = heaps[full]
        while (rank := _rank(heap[0][2], out)) != heap[0][0]:
            heapreplace(heap, (rank, *heap[0][1:]))
        return heap[0][2]

    return find


def _rank(p: _Payment, out: bool) -> tuple[bool, int, bool]:
    """Equal instalments are interchangeable: the lowest is the one that still lacks a line."""
    outs = sum(x.amount_minor > 0 for x in p.entries)
    return bool(p.shut), outs if out else len(p.entries) - 2 * outs, not out and not p.back


def _judge(p: _Payment, late: Callable[[int], bool]) -> Iterator[Difference]:
    i = p.intent
    rail_ref = p.rail_refs[-1] if p.rail_refs else ""
    last = p.entries[-1].id if p.entries else rail_ref

    def minor(x: Fraction) -> int:
        """In the payment's own units. A part of a unit counts as one, so it is never hidden."""
        y = x * int(10 ** places(i.currency, i.scale))
        return ceil(y) if y > 0 else floor(y)

    def show(x: Fraction) -> str:
        return money(minor(x), i.currency, i.scale)

    def found(kind: Kind, text: str, amount: Fraction, ref: str = last) -> Difference:
        return Difference(kind, text, i.id, ref, minor(amount), i.currency, i.scale)

    def line(kind: Kind, text: str, e: BankEntry) -> Difference:
        return Difference(kind, text, i.id, e.id, e.amount_minor, e.currency)

    if p.shut:
        for currency in sorted({e.currency for e in p.entries}):
            net = sum(e.amount_minor for e in p.entries if e.currency == currency)
            if net > 0:
                text = f"{money(net, currency)} left for a payment that was {SHUT[p.shut]}"
                yield Difference("not_approved", text, i.id, last, net, currency)
        return
    out = back = Fraction(0)
    outs, foreign = 0, False
    for e in p.entries:
        if e.currency != i.currency:
            foreign = True
            shown = money(e.amount_minor, e.currency)
            yield line("wrong_currency", f"The bank shows {shown}; the payment was in "
                                         f"{i.currency}", e)  # fmt: skip
        elif e.amount_minor > 0:
            out, outs = out + _size(e), outs + 1
        else:
            back += _size(e)
        went = e.account if e.amount_minor > 0 else None
        if went and i.account and not same_account(went, i.account):
            text = f"The money went to {mask(went)}, not {i.account}"
            yield line("wrong_account", text, e)
        elif e.payee and e.amount_minor > 0 and e.payee.casefold() != i.payee.casefold():
            yield line("wrong_account", f"The money went to {e.payee}, not {i.payee}", e)
    extra = max(back - p.back, Fraction(0))  # came back, and the rail did not say so
    off = out - extra - p.want
    if off > 0 and outs > 1 and out >= 2 * p.want:
        yield found("charged_twice", f"The bank shows {outs} charges, {show(out)} in all, for "
                                     f"one payment of {show(p.want)}", off)  # fmt: skip
    elif off > 0:
        text = f"The bank took {show(out)}; the decision was for {show(p.want)}"
        yield found("more_than_approved", text, off)
    elif off < 0 and extra:
        text = f"{show(extra)} came back, and the rail has not reported a refund or return"
        yield found("less_than_approved", text, -min(extra, -off))
    elif not out and not foreign:
        if p.sent and late(p.at) and p.back < p.want:
            text = ("The rail reported this payment, and the bank shows no charge" if p.sure else
                    "The rail never said how this payment ended, and the bank shows no charge. "
                    "Its budget is still set aside")  # fmt: skip
            yield found("not_charged", text, p.back - p.want, rail_ref)
    elif off < 0 and not foreign and late(p.at):
        text = f"The bank shows {show(out)} of the {show(p.want)} that was approved"
        yield found("less_than_approved", text, off)
    if out and p.back > back and late(p.back_at):
        text = f"The rail returned {show(p.back)}, and the bank shows {show(back)} of it"
        yield found("refund_missing", text, p.back - back, rail_ref)


def _no_receipt(e: BankEntry, maybe: Sequence[_Payment]) -> Difference:
    amount = money(abs(e.amount_minor), e.currency)
    who = e.payee or (mask(e.account) if e.account else "an unnamed account")
    text = (f"{amount} went to {who}, and no receipt explains it" if e.amount_minor > 0 else
            f"{amount} came back from {who}, and no payment explains it")  # fmt: skip
    if maybe:
        names = " or ".join(p.intent.id for p in maybe[:3]) + (
            f" or {len(maybe) - 3} more" if maybe[3:] else ""
        )
        text += f". It may belong to {names}: the bank line does not say"
    return Difference("no_receipt", text, e.intent, e.id, e.amount_minor, e.currency)
