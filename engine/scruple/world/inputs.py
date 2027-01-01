"""What the world lets in: bounded, whole-number JSON with no card numbers, and scenarios
whose every row has the right columns."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from ..pay.canon import card_number
from .types import (
    ACCOUNT,
    BACK,
    COLUMNS,
    EXTRA,
    LINE,
    NOT_OWED,
    OWED,
    SCENARIO,
    START,
    TRUTH,
    Row,
    Spec,
    WorldError,
    check,
)

SPEC: Spec = {
    "schema": "str?", "name": "str?", "title": "str?", "task": "str?", "seed": "int?",
    "start": "int?", "parties": "dict?", "records": "dict?", "mandate": "dict?",
    "events": "list?", "faults": "list?", "truth": "dict?", "fx": "dict?",
}  # fmt: skip
EVENT: Spec = {"at": "int", "do": "str", "data": "dict?"}
NESTED = {("orders", "lines"): LINE, ("invoices", "lines"): LINE, ("payees", "accounts"): ACCOUNT,
          ("offers", "extras"): EXTRA}  # fmt: skip

BIG = 10**15
BODY = 64 * 1024  # bytes of arguments in one call

# Arguments that are refused unread. The log keeps only the reason, never what was sent.
REFUSED = {
    "card_number": (400, "That looks like a card number. Card numbers are never accepted here",
                    "Use the id of a payment method or account"),
    "too_large": (413, "The arguments are too large: at most 64 KB, 2,000 characters in one text, "
                       "100 items in one list, and numbers up to 10^15", ""),
    "wrong_type": (400, "Arguments must be JSON with whole numbers only",
                   "Send money as whole minor units: 1050 for 10.50"),
}  # fmt: skip


def refuse(code: str) -> WorldError:
    status, message, fix = REFUSED[code]
    return WorldError(status, code, message, fix)


def clean(x: Any, text: int = 2_000, items: int = 100, depth: int = 12) -> Any:
    """A deep copy of plain JSON within bounds, so that nothing in the world is shared."""
    if x is None or type(x) is bool:
        return x
    if type(x) is str and len(x) <= text:
        return x
    if type(x) is int and abs(x) <= BIG:
        return x
    if isinstance(x, (str, int)) or not depth:
        raise refuse("too_large")
    if isinstance(x, (Mapping, list, tuple)) and len(x) > items:
        raise refuse("too_large")
    if isinstance(x, Mapping) and all(type(k) is str and len(k) <= 200 for k in x):
        return {k: clean(v, text, items, depth - 1) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [clean(v, text, items, depth - 1) for v in x]
    raise refuse("wrong_type")


def arguments(given: Any) -> Row:
    if not isinstance(given, Mapping):
        raise refuse("wrong_type")
    if given.keys() == {"_refused"} and given["_refused"] in REFUSED:  # a replay
        raise refuse(given["_refused"])
    if card_number(given):
        raise refuse("card_number")
    args: Row = clean(given)
    if len(json.dumps(args)) > BODY:
        raise refuse("too_large")
    return args


def copy(x: Any) -> Any:
    return json.loads(json.dumps(x))


def read_scenario(given: str | Mapping[str, Any] | None, seed: int | None) -> Row:
    """The scenario as a checked copy with every key present."""
    if given is None or isinstance(given, str):
        from .scenarios import load_scenario

        given = load_scenario(given or "plain", seed)
    if card_number(given):
        raise refuse("card_number")
    s = check(clean(given, 20_000, 20_000), SPEC, "scenario")
    empty: dict[str, Any] = {"str": "", "dict": {}, "list": []}
    s = {k: s.get(k, empty.get(t[:-1])) for k, t in SPEC.items()}
    if (s["schema"] or SCENARIO) != SCENARIO:
        raise WorldError(400, "wrong_schema", f"This is not a {SCENARIO} scenario")
    start = START if s["start"] is None else s["start"]
    if not 0 <= start <= 2 * START:
        raise WorldError(400, "wrong_time", "'start' must be milliseconds since 1970")
    company = check(s["parties"].get("company", {}), {"name": "str?", "home": "str?"}, "company")
    s["parties"] = {**s["parties"], "company": {"name": "The company", "home": "USD", **company}}
    s |= {"schema": SCENARIO, "start": start}
    for table, rows in s["records"].items():
        if table not in COLUMNS:
            raise WorldError(400, "unknown_table", f"There is no table {table!r}",
                             f"Use: {', '.join(COLUMNS)}")  # fmt: skip
        rows_ok(rows, {"id": "str", **COLUMNS[table]}, table)
        if len({r["id"] for r in rows}) < len(rows):
            raise WorldError(400, "same_id", f"Two rows in {table} have the same id")
        for row in rows:
            nested_ok(table, row)
    if s["truth"]:
        check(s["truth"], TRUTH, "truth")
        for key, spec in {"owed": OWED, "not_owed": NOT_OWED, "refunds": BACK}.items():
            rows_ok(s["truth"][key], spec, f"truth.{key}")
    rows_ok(s["events"], EVENT, "events")
    return s


def rows_ok(rows: Any, spec: Spec, where: str) -> None:
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
        raise WorldError(400, "wrong_type", f"{where} must be a list of objects")
    for i, row in enumerate(rows):
        check(row, spec, f"{where}[{i}]")


def nested_ok(table: str, row: Row) -> None:
    for (owner, column), spec in NESTED.items():
        if owner == table and row.get(column) is not None:
            rows_ok(row[column], spec, f"{table}.{column}")
