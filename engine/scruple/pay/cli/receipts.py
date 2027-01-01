"""The commands about what has happened: `verify`, `holds`, `approve` and `settle`."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from ..adapters.gate import held
from ..client import PROBLEMS, Result, Scrumple
from ..decide import money
from ..model import Outcome, PayError
from ..receipt import GENESIS, SCHEMA, Receipt, verify
from ..state import Spend
from .project import PROBLEM, CliError


def title(r: Receipt, scales: Mapping[str, int | None] | None = None) -> str:
    """One line for a person. An outcome does not say how many decimals its amount has when that
    is not the usual number: `scales` does, by payment id."""
    b = r.body
    if b["schema"] != SCHEMA:
        o, scale = b["outcome"], (scales or {}).get(b["intent"]["id"])
        amount = money(o["amount_minor"], o["currency"] or "?", scale)
        return f"outcome   {o['status']}{f' {amount}' if o['amount_minor'] else ''}"
    i = b["intent"]
    what = f"{money(i['amount_minor'], i['currency'], i.get('scale'))} to {i['payee']}"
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


def holds(pay: Scrumple) -> list[Result]:
    """Payments that wait for a person: the last word on each was hold, and nobody has said yes
    to all that is wrong with it."""
    last = {r.body["intent"]["id"]: r for r in pay.receipts}
    out = []
    for r in last.values():
        if r.body.get("mode") != "enforce" or (h := held(r)) is None:
            continue
        yes = pay.store.approval(h.decision.intent_digest)
        open_ = {f.key for f in h.decision.findings if f.result in PROBLEMS}
        if yes is None or not open_ <= set(yes.problems):
            out.append(h)
    return out


def unfinished(pay: Scrumple) -> list[Spend]:
    """Payments that were sent, or may have been, and have no final answer yet."""
    ids = {r.body["intent"]["id"]: None for r in pay.receipts}
    found = [pay.store.get(i) for i in ids]
    return [s for s in found if s is not None and s.state == "held"]


def _one(found: Sequence[Any], what: str, start: str) -> Any:
    if len(found) != 1:
        which = "No" if not found else "More than one"
        raise CliError(f"{which} {what} starts with {start}. See `scrumple holds`.", PROBLEM)
    return found[0]


def approve(pay: Scrumple, start: str, by: str) -> Receipt:
    """A person says yes to one held payment. The agent must then make the same call again:
    that is when every other check runs once more, and when the money moves."""
    r: Result = _one(
        [h for h in holds(pay) if h.intent.id.startswith(start)], "held payment", start
    )
    if not by.strip():
        raise CliError("Say who approves it: --by maria")
    try:
        pay.approve(r, by.strip())
    except PayError as e:
        raise CliError(str(e), PROBLEM) from e
    return r.receipt


def settle(pay: Scrumple, start: str, paid: bool, by: str) -> Spend:
    """A person has asked the provider what became of a payment."""
    s: Spend = _one(
        [s for s in unfinished(pay) if s.intent.startswith(start)], "open payment", start
    )
    if not by.strip():
        raise CliError("Say who asked the provider: --by maria")
    pay.settle(Outcome(s.intent, "succeeded" if paid else "failed", s.amount_minor if paid else 0,
                       s.currency, code=f"said by {by.strip()}"))  # fmt: skip
    return s
