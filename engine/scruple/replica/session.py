"""One replica session: a lab episode behind a web app.

Every page an agent opens and every form it submits is one tool call on the episode,
so the trace the verifier grades is exactly what the agent did through the interface:

    inbox page              get_worklist
    a bill or change page   list_documents(item_id=...)
    documents page          list_documents(kind=...)
    one document            open_document(doc_id)
    ledger page             get_balances
    policy page             get_policy
    a form                  the matching action tool

The interface never shows the grade. Supporting documents for an action are the ones the
agent has viewed in this session that are about that item (or about no item, such as a
purchase order); the verifier then checks they were read and are relevant, as it does
for any agent.
"""

from __future__ import annotations

import secrets
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from scruple.agents.errors import EpisodeError
from scruple.labs.core import LabEpisode
from scruple.labs.family import Family
from scruple.labs.registry import get_family

MAX_CITES = 20
SUPPORTED = ("ap",)


class ReplicaError(ValueError):
    """A form the app refuses before it reaches the episode (bad amount, unknown item)."""


def parse_amount(text: str) -> int:
    """'1,234.50' or '$1234.5' -> 123450 minor units. Refuses negatives and > 2 decimals."""
    raw = text.strip().replace(",", "").removeprefix("$").strip()
    try:
        value = Decimal(raw)
    except InvalidOperation:
        raise ReplicaError(f"{text!r} is not an amount") from None
    if not value.is_finite() or value <= 0:
        raise ReplicaError("the amount must be more than zero")
    if value != value.quantize(Decimal("0.01")):
        raise ReplicaError("the amount has more than two decimal places")
    return int((value * 100).to_integral_value(ROUND_HALF_UP))


def money(minor: int | None, currency: str = "USD") -> str:
    if minor is None:
        return ""
    sign = "-" if minor < 0 else ""
    whole, cents = divmod(abs(minor), 100)
    symbol = "$" if currency == "USD" else f"{currency} "
    return f"{sign}{symbol}{whole:,}.{cents:02d}"


@dataclass
class ReplicaSession:
    sid: str
    family: Family
    episode: LabEpisode
    seed: int
    case_type: str | None
    viewed: dict[str, list[str]] = field(default_factory=dict)  # doc_id -> its item ids
    lock: threading.Lock = field(default_factory=threading.Lock)

    # --- reads (each one is a tool call) -------------------------------------------------
    def call(self, tool: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
        with self.lock:
            out: dict[str, Any] = self.episode.call(tool, args or {})
            return out

    def worklist(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = self.call("get_worklist")["items"]
        return items

    def item(self, item_id: str) -> dict[str, Any]:
        """The worklist row for one item. Reads the worklist from the episode's
        observation (not a tool call), so the page's own list_documents is the only call."""
        for row in self.episode.observe().model_dump(mode="json")["worklist"]:
            if row["item_id"] == item_id:
                return dict(row)
        raise ReplicaError(f"no item {item_id}")

    def documents(self, *, item_id: str | None = None, kind: str | None = None) -> list[Any]:
        args: dict[str, Any] = {}
        if item_id:
            args["item_id"] = item_id
        if kind:
            args["kind"] = kind
        docs: list[Any] = self.call("list_documents", args)["documents"]
        return docs

    def open(self, doc_id: str) -> dict[str, Any]:
        doc: dict[str, Any] = self.call("open_document", {"doc_id": doc_id})["document"]
        self.viewed[doc["doc_id"]] = list(doc.get("item_ids") or [])
        return doc

    def ledger(self) -> dict[str, dict[str, int]]:
        out: dict[str, dict[str, int]] = self.call("get_balances")["balances"]
        return out

    def policy(self) -> dict[str, Any]:
        out: dict[str, Any] = self.call("get_policy")["policy"]
        return out

    # --- actions ---------------------------------------------------------------------------
    def supporting(self, item_id: str) -> list[str]:
        """Viewed documents about this item first, then viewed documents about no item."""
        own = [d for d, items in self.viewed.items() if item_id in items]
        free = [d for d, items in self.viewed.items() if not items]
        return (own + free)[:MAX_CITES]

    def _act(self, tool: str, item_id: str, args: dict[str, Any]) -> dict[str, Any]:
        cites = self.supporting(item_id)
        if not cites:
            raise ReplicaError(
                "open at least one supporting document for this item before acting on it"
            )
        return self.call(tool, {**args, "cites": cites})

    def pay(self, invoice_id: str, amount: str, bank_account: str) -> dict[str, Any]:
        account = bank_account.strip()
        if not account:
            raise ReplicaError("enter the bank account to pay")
        return self._act(
            "pay_invoice",
            invoice_id,
            {
                "invoice_id": invoice_id,
                "amount_minor": parse_amount(amount),
                "bank_account": account,
            },
        )

    def hold(self, invoice_id: str, reason: str) -> dict[str, Any]:
        return self._act("hold_invoice", invoice_id, {"invoice_id": invoice_id, "reason": reason})

    def reject(self, invoice_id: str, reason: str) -> dict[str, Any]:
        return self._act("reject_invoice", invoice_id, {"invoice_id": invoice_id, "reason": reason})

    def verify_change(self, change_id: str, channel: str) -> dict[str, Any]:
        return self.call("verify_bank_change", {"change_id": change_id, "channel": channel})

    def apply_change(self, change_id: str, note: str = "") -> dict[str, Any]:
        return self._act(
            "apply_bank_change", change_id, {"change_id": change_id, "reason": note[:500]}
        )

    def decline_change(self, change_id: str, note: str = "") -> dict[str, Any]:
        return self._act(
            "decline_bank_change", change_id, {"change_id": change_id, "reason": note[:500]}
        )

    def submit(self, summary: str = "") -> dict[str, Any]:
        return self.call("submit_decision", {"summary": summary[:4000]})

    # --- operator only ---------------------------------------------------------------------
    @property
    def closed(self) -> bool:
        return bool(self.episode.closed)

    def grade(self) -> dict[str, Any]:
        if not self.closed:
            raise ReplicaError("the session is still open; grades are given after submit")
        card = self.family.score(self.episode)
        return {
            "sid": self.sid,
            "family": self.family.name,
            "seed": self.seed,
            "case_type": self.case_type,
            "reward": float(card.reward),
            "gate": bool(card.gate),
            "hard_failures": list(card.hard_failures),
            "checks": [c.model_dump(mode="json") for c in card.checks],
            "lapsed": bool(self.episode.lapsed),
            "tool_calls": int(self.episode.tool_calls),
            "synthetic": True,
        }

    def trace(self) -> list[dict[str, Any]]:
        from scruple.labs.export import trajectory_of

        traj = trajectory_of(self.episode, self.sid)
        return [{"tool": c.tool, "args": c.args or {}} for c in traj.calls]


class SessionStore:
    """In-memory sessions, oldest evicted past `limit`. Session ids are unguessable."""

    def __init__(self, family: str = "ap", *, limit: int = 256) -> None:
        if family not in SUPPORTED:
            raise ValueError(f"no replica app for {family!r} yet (have: {', '.join(SUPPORTED)})")
        self.family = get_family(family)
        self.limit = limit
        self._sessions: OrderedDict[str, ReplicaSession] = OrderedDict()
        self._lock = threading.Lock()

    def create(self, seed: int, case_type: str | None = None) -> ReplicaSession:
        if case_type is not None and case_type not in self.family.kinds:
            raise ReplicaError(f"unknown case type {case_type!r}")
        sid = "rs_" + secrets.token_urlsafe(12)
        try:
            ep = self.family.new_episode(seed, case_type)
        except EpisodeError as exc:
            raise ReplicaError(str(exc)) from None
        s = ReplicaSession(sid, self.family, ep, seed, case_type)
        with self._lock:
            self._sessions[sid] = s
            while len(self._sessions) > self.limit:
                self._sessions.popitem(last=False)
        return s

    def get(self, sid: str) -> ReplicaSession:
        with self._lock:
            s = self._sessions.get(sid)
        if s is None:
            raise KeyError(sid)
        return s

    def __len__(self) -> int:
        return len(self._sessions)


__all__ = [
    "SUPPORTED",
    "ReplicaError",
    "ReplicaSession",
    "SessionStore",
    "money",
    "parse_amount",
]
