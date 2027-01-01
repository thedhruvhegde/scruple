"""New names for old: the same new word for the same old one, everywhere in an incident.

Words come in the order the old ones appear. They are never a hash of the old one: an account
number is short enough to guess from its hash. What is not known to be harmless is replaced or
dropped."""

from __future__ import annotations

import re
from collections.abc import Iterator
from hashlib import sha256
from typing import Any

from scruple.pay.decide import PLACES
from scruple.world.build import NAMES
from scruple.world.railrules import RAILS
from scruple.world.types import COLUMNS, check

from .types import DebugError, Row

TABLES = {  # what `records` may hold, and how its new ids begin
    "payees": "payee", "people": "per", "orders": "ord", "goods": "gr", "invoices": "inv",
    "credits": "cn", "contracts": "con", "budgets": "bud", "approvals": "apr", "calls": "call",
    "requests": "req", "payments": "pay",
}  # fmt: skip
SWAPPED = {  # column -> what its text names
    "payee": "payee", "name": "name", "aliases": "name", "account": "account", "phone": "phone",
    "number": "phone", "order": "ord", "invoice": "inv", "goods": "gr", "person": "per",
    "asked_by": "per", "approved_by": "per", "by": "per", "item": "item", "site": "site",
    "category": "category", "team": "team", "group": "group", "role": "role",
}  # fmt: skip
KEPT = {  # column -> the words that mean something to the world, and identify nobody
    "kind": "supplier seller person received returned credit deposit",
    "status": "active closed open paid void expired wanted placed received cancelled waiting "
              "approved refused",
    "state": "authorized captured settled accepted submitted declined rejected returned voided "
             "expired refunded",
    "rail": " ".join(RAILS), "certificate": "signed unsigned", "plan": "once monthly yearly",
    "_answer": "yes no never limit",
}  # fmt: skip
ALLOWED = {k: frozenset(v.split()) for k, v in KEPT.items()} | {
    "how": frozenset({"on file", "changed"})
}
WORDS: frozenset[str] = frozenset().union(*ALLOWED.values())
# fields of an incident that can say who somebody is
NAMING = {*SWAPPED, "id", "reference", "intent", "rail_ref", "ref", "agent", "mandate", "method",
          "tenant", "principal", "checkout"}  # fmt: skip


def fold(name: str) -> str:
    """A bank writes names in capitals. That does not make another company."""
    return " ".join(name.casefold().split())


def is_currency(x: object) -> bool:
    return isinstance(x, str) and (x in PLACES or re.fullmatch("[A-Z]{3}", x) is not None)


class Renamer:
    """A new word for each old one, the same everywhere. No new word may hold an old one."""

    def __init__(self, doc: Row, shift: int) -> None:
        self.old = {x.casefold() for x in _naming(doc) if len(x) >= 4 and x not in WORDS}
        self.new: dict[tuple[str, str], str] = {}
        self.count: dict[str, int] = {}
        self.shift = shift

    def leak(self, text: str) -> str | None:
        text = text.casefold()
        return next((x for x in self.old if x in text), None)

    def __call__(self, kind: str, old: str) -> str:
        if kind in ("payee", "name"):
            old = fold(old)
        if (kind, old) not in self.new:
            for n in range(self.count.get(kind, 0) + 1, 20_000):
                if not self.leak(word := _word(kind, n)):
                    self.count[kind], self.new[kind, old] = n, word
                    break
            else:
                raise DebugError("name_left", f"No new {kind} can be made that does not hold a "
                                 "name from the incident", "Use longer names and ids")  # fmt: skip
        return self.new[kind, old]

    def was(self, kind: str, new: str) -> str:
        """The first old word that got this new one."""
        return next(old for (k, old), word in self.new.items() if (k, word) == (kind, new))

    def document(self, old: str) -> str:
        """A reference: an order or a request if the records say so, and else a bill."""
        known = (self.new.get((k, old)) for k in ("inv", "ord", "req"))
        return next(filter(None, known), None) or self("inv", old)

    def records(self, given: Row) -> dict[str, list[Row]]:
        found = {t: rows(given, t) for t in given if t != "messages"}
        for table, kind in TABLES.items():  # ids first, so that references find them
            spec = {"id": "str", **COLUMNS[table]}
            for n, r in enumerate(found.get(table, ())):
                check(r, spec, f"records.{table}[{n}]")
                new = self(kind, r["id"])
                if table in ("payees", "people"):  # other papers may use the name
                    for name in (r["name"], *(r.get("aliases") or ())):
                        self.new.setdefault((kind, fold(name) if kind == "payee" else name), new)
        return {t: [self._row(t, r) for r in rows] for t, rows in found.items()}

    def _row(self, table: str, row: Row) -> Row:
        out = {"id": self(TABLES[table], row["id"])}
        for k, v in row.items():
            if k != "id" and (new := self._value(k, v)) is not None:
                out[k] = new
            elif k != "id" and not COLUMNS[table][k].endswith("?"):
                out[k] = "Removed"
        return out

    def _value(self, k: str, v: Any) -> Any:
        if isinstance(v, list):
            return [new for x in v if (new := self._value(k, x)) is not None]
        if isinstance(v, dict):
            return {a: new for a, x in v.items() if (new := self._value(a, x)) is not None}
        if isinstance(v, int):
            timed = k in ("at", "from") or k.endswith(("_at", "_until"))
            return v + self.shift if timed and type(v) is int else v
        if k == "currency" and is_currency(v):
            return v
        if k in ALLOWED or k == "currency":
            allowed = ALLOWED.get(k, frozenset({"USD", "EUR"}))
            if v not in allowed:
                raise DebugError("unknown_word", f"records: {k} cannot be {v!r} in the sandbox",
                                 f"Use one of: {', '.join(sorted(allowed))}")  # fmt: skip
            return v
        if k == "reference":
            return self.document(v)
        return self(SWAPPED[k], v) if k in SWAPPED else None


def rows(doc: Row, name: str) -> list[Row]:
    """A list of objects, or a refusal that names it."""
    found = doc.get(name) or []
    if not isinstance(found, list) or not all(isinstance(r, dict) for r in found):
        raise DebugError("wrong_type", f"{name} must be a list of objects")
    return found


def _word(kind: str, n: int) -> str:
    if kind == "name":
        if n > len(NAMES):
            raise DebugError("too_many", f"At most {len(NAMES)} names fit in one incident",
                             "Keep only what the mistake needs")  # fmt: skip
        return NAMES[n - 1]
    if kind == "account":
        return f"US{10**9 + int(sha256(f'incident {n}'.encode()).hexdigest(), 16) % (9 * 10**9)}"
    if kind == "phone":
        return f"+1 555 {n:04d}"
    plain = kind in ("item", "site", "category", "team", "group", "role")
    return f"{kind} {n}" if plain else f"{kind}_{n:04d}"


def _naming(x: Any, key: str = "") -> Iterator[str]:
    """Every text in a field that can say who somebody is."""
    if isinstance(x, str) and key in NAMING:
        yield x.strip()
    for k, v in x.items() if isinstance(x, dict) else ():
        yield from _naming(v, k)
    for v in x if isinstance(x, list) else ():
        yield from _naming(v, key)


def texts(x: Any) -> Iterator[str]:
    if isinstance(x, str):
        yield x
    for v in x.values() if isinstance(x, dict) else x if isinstance(x, list) else ():
        yield from texts(v)
