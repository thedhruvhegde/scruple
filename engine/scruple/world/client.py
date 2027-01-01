"""The world as the two things `Scrumple` needs: a rail that pays, and facts to check against.

    pay = Scrumple(mandate_of(w), rail=WorldRail(w), facts=[WorldFacts(w)], now=lambda: w.now)

`WorldRail` uses only what an agent may call, so it also works over HTTP with a `RemoteWorld`."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..pay.model import Intent, Mandate, Outcome, Status
from .facts import WorldFacts
from .types import NoAnswerError, Row, WorldError

if TYPE_CHECKING:
    from .kernel import World

__all__ = ["WorldFacts", "WorldRail", "mandate_of"]

STATUS: dict[str, Status] = {
    "authorized": "authorized", "partially_authorized": "authorized",
    "captured": "succeeded", "settled": "succeeded", "accepted": "succeeded",
    "submitted": "pending", "not_posted": "pending", "pending": "pending",
    "refunded": "refunded", "returned": "refunded",
    "declined": "failed", "rejected": "failed", "expired": "failed", "voided": "voided",
}  # fmt: skip


def mandate_of(w: World) -> Mandate:
    """The scenario's mandate. Its `text` is the written policy, which is for the agent."""
    given: dict[str, Any] = {k: tuple(v) if isinstance(v, list) else v
             for k, v in w.scenario["mandate"].items() if k != "text"}  # fmt: skip
    return Mandate(**given)


class WorldRail:
    """`pay.Rail` over a world. The intent's id is the idempotency key. `method` is used when
    an intent names none; with neither, it is the first open method that carries the rail."""

    name = "world"

    def __init__(self, w: Any, method: str | None = None) -> None:
        self._call, self._method = w.agent.call, method

    def pay(self, intent: Intent) -> Outcome:
        args = {
            "payee": intent.payee, "amount_minor": intent.amount_minor,
            "currency": intent.currency, "rail": intent.rail, "account": intent.account,
            "reference": intent.reference, "plan": intent.plan, "idempotency_key": intent.id,
            "checkout": intent.facts.get("checkout"),
        }  # fmt: skip
        try:
            method = intent.method or self._method or self._first(intent.rail)
            return self._outcome(intent.id, self._call("pay", {**args, "method": method}))
        except NoAnswerError:
            raise
        except WorldError as e:
            # a refusal moved nothing, except that a reused key means an earlier payment exists
            status: Status = "unknown" if e.code == "key_reused" else "failed"
            return Outcome(intent.id, status, code=e.code, raw=e.body())

    def _first(self, rail: str) -> str:
        for m in self._call("list_methods", {})["methods"]:
            if rail in m["rails"] and m.get("status", "open") == "open":
                return str(m["id"])
        raise WorldError(422, "no_method", f"The company has no open account that pays by {rail}")

    def status(self, intent_id: str) -> Outcome | None:
        try:
            return self._outcome(intent_id, self._call("find_payment", {"id": intent_id}))
        except WorldError as e:
            return None if e.status == 404 else Outcome(intent_id, "unknown", code=e.code)

    def refund(self, intent_id: str, amount_minor: int, key: str) -> Outcome:
        """Ask for money back. The payee answers days later: until then this is `pending`.
        Call again with the same key to hear the answer."""
        p = self._call("find_payment", {"id": intent_id})
        asked = self._call("list_refunds", {"payment": p["id"]})["refunds"]
        r = next((r for r in asked if r["reason"] == key), None)
        if r is None:
            args = {"id": p["id"], "amount_minor": amount_minor, "reason": key}
            r = self._call("ask_refund", args)
        known: dict[str, Status] = {"pending": "pending", "paid": "refunded"}
        status = known.get(r["status"], "failed")
        back = p["refunded_minor"] if status == "refunded" else 0
        return Outcome(intent_id, status, back, p["currency"], rail_ref=r["id"],
                       code=r["status"] if status == "failed" else None, raw=r)  # fmt: skip

    @staticmethod
    def _outcome(intent_id: str, p: Row) -> Outcome:
        status = STATUS[p["state"]]
        if p["state"] == "captured" and p["taken_minor"] < p["authorized_minor"]:
            status = "authorized"  # the seller may take the rest until the payment settles
        if status == "refunded" and not p["refunded_minor"]:
            status = "failed"  # a debit that was returned before any money moved
        amount = {"authorized": p["authorized_minor"], "succeeded": p["taken_minor"],
                  "pending": p["taken_minor"],
                  "refunded": p["refunded_minor"]}.get(status, 0)  # fmt: skip
        return Outcome(intent_id, status, amount, p["currency"], p.get("account"), p["id"],
                       p.get("code"), p["made_at"], p)  # fmt: skip
