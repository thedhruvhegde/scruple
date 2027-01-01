"""The commands about what has happened: `verify`, `holds` and `approve`."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ..client import PROBLEMS, Result, Scrumple
from ..decide import money
from ..model import Decision, Finding, Intent, PayError
from ..receipt import GENESIS, SCHEMA, Receipt, verify
from .project import PROBLEM, CliError


def title(r: Receipt) -> str:
    """One line for a person."""
    b = r.body
    if b["schema"] != SCHEMA:
        o = b["outcome"]
        return f"outcome   {o['status']} {money(o['amount_minor'], o['currency'] or '?')}"
    i = b["intent"]
    what = f"{money(i['amount_minor'], i['currency'])} to {i['payee']}"
    ref = f" for {i['reference']}" if "reference" in i else ""
    return f"{b['decision']['verdict']:<9} {what}{ref}"


def reasons(r: Receipt) -> list[str]:
    found = r.body["decision"]["findings"] if r.body["schema"] == SCHEMA else []
    return [f["text"] for f in found if f["result"] in PROBLEMS]


def find(receipts: Sequence[Receipt], start: str) -> Receipt:
    """The receipt whose digest starts like this."""
    found = [r for r in receipts if r.digest.startswith(start)]
    if len(found) != 1:
        which = "No receipt" if not found else "More than one receipt"
        raise CliError(f"{which} starts with {start}", PROBLEM)
    return found[0]


def from_file(path: Path) -> list[Receipt]:
    """One receipt, a JSON list of them, or one per line."""
    try:
        text = path.read_text("utf-8")
        try:
            doc = json.loads(text)
        except ValueError:
            doc = [json.loads(line) for line in text.splitlines() if line.strip()]
        rows = doc if isinstance(doc, list) else [doc]
        return [Receipt(r["body"], r["kid"], r["signature"]) for r in rows]
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise CliError(f"{path} does not hold a receipt: {type(e).__name__}") from e


def wrong(receipts: Sequence[Receipt], public: str, whole: bool) -> int | None:
    """The first receipt that is not as it was signed, or that does not follow the one before
    it. `whole`: the list starts at the first receipt of the chain."""
    head = GENESIS if whole else None
    for n, r in enumerate(receipts):
        if not verify(r, public) or (head is not None and r.body.get("prev") != head):
            return n
        head = r.digest
    return None


def holds(pay: Scrumple) -> list[Receipt]:
    """Payments that wait for a person: the last word on each was hold, and nobody has said yes."""
    last: dict[str, Receipt] = {}
    for r in pay.receipts:
        last[r.body["intent"]["id"]] = r
    return [r for r in last.values()
            if r.body["schema"] == SCHEMA and r.body["mode"] == "enforce"
            and r.body["decision"]["verdict"] == "hold"
            and pay.store.approval(r.body["decision"]["intent_digest"]) is None]  # fmt: skip


def approve(pay: Scrumple, start: str, by: str) -> Receipt:
    """A person says yes to one held payment. The agent must then make the same call again:
    that is when every other check runs once more, and when the money moves."""
    found = [r for r in holds(pay) if r.body["intent"]["id"].startswith(start)]
    if len(found) != 1:
        which = "No held payment" if not found else "More than one held payment"
        raise CliError(f"{which} starts with {start}. See `scrumple holds`.", PROBLEM)
    if not by.strip():
        raise CliError("Say who approves it: --by maria")
    i, d = found[0].body["intent"], found[0].body["decision"]
    names = ("id", "agent", "mandate", "amount_minor", "currency", "payee")
    lists: dict[str, Any] = {k: tuple(d[k]) for k in ("covered", "confirmed")}
    lists["findings"] = tuple(Finding(**f) for f in d["findings"])
    try:
        pay.approve(Result(Intent(**{n: i[n] for n in names}), Decision(**(d | lists)), found[0]),
                    by.strip())  # fmt: skip
    except PayError as e:
        raise CliError(str(e), PROBLEM) from e
    return found[0]
