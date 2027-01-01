"""What every adapter with a native pause must do, run through the real framework.

`pause(gate, tool, args)` has a fake model ask for one payment, and returns None if the run
did not stop to ask a person. If it did, it returns `resume(gate, tool, by, yes)`, which
carries on from the framework's saved state and returns what the model saw."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol

from scruple.pay import Intent, Mandate, MemoryStore, Scrumple, Signer, Term
from scruple.pay.adapters import Fields, Gate

NOW = 1_800_000_000_000
CALL = {"invoice_id": "INV-1", "supplier": "s1", "account": "US1", "amount_cents": 60_000}
Tool = Callable[..., Any]
Resume = Callable[[Gate, Tool, str | None, bool], str]


class Records:
    later = False  # the account changed while the run waited for a person

    def terms(self, _: Intent) -> tuple[Term, ...]:
        new = Term("account_change", "deny", True, "record", "vendor master", "Changed just now")
        return (
            *((new,) if self.later else ()),
            Term("payee", "is", "s1", "record", "vendor master", "Not a known supplier"),
            Term("account", "is", "US1", "record", "vendor master", "Not the verified account"),
        )


class Rig:
    """A gate that holds payments over 500.00, and a tool that counts how often it ran."""

    def __init__(self, mode: Any = "enforce") -> None:
        self.store, self.signer, self.mode = MemoryStore(), Signer(), mode
        self.paid: list[str] = []
        self.records = Records()
        self.gate = self.restart()

    def restart(self) -> Gate:
        """What a new process would build over the same store."""
        m = Mandate("m1", "acme", "buyer", "USD", 90_000, 200_000, NOW - 1, NOW + 10**9,
                    ask_over_minor=50_000)  # fmt: skip
        pay = Scrumple(m, facts=[self.records], store=self.store, signer=self.signer,
                       mode=self.mode, now=lambda: NOW)  # fmt: skip
        return Gate(pay, Fields("amount_cents", "supplier", "account", "invoice_id", rail="ach"))

    def pay_invoice(
        self, invoice_id: str, supplier: str, account: str, amount_cents: int, note: str = ""
    ) -> dict[str, str]:
        """Pay a supplier invoice by bank transfer."""
        self.paid.append(invoice_id)
        return {"status": "sent", "id": f"tr_{len(self.paid)}"}


class Pauses(Protocol):
    def pause(self, gate: Gate, tool: Tool, args: dict[str, Any]) -> Resume | None: ...


class NativePause:
    harness: Pauses

    def start(self, rig: Rig, **change: Any) -> Resume | None:
        out = self.harness.pause(rig.gate, rig.pay_invoice, {**CALL, **change})
        assert out is None or rig.paid == []
        return out

    def test_a_named_yes_pays_once_even_after_a_restart(self) -> None:
        rig = Rig()
        resume = self.start(rig)
        assert resume is not None
        assert "tr_1" in resume(rig.restart(), rig.pay_invoice, "maria", True)
        assert rig.paid == ["INV-1"]
        resume(rig.restart(), rig.pay_invoice, "maria", True)
        assert rig.paid == ["INV-1"]  # the same saved run, resumed twice

    def test_a_yes_without_a_name_pays_nothing(self) -> None:
        for by in (None, "", "  "):
            rig = Rig()
            resume = self.start(rig)
            assert resume is not None
            assert "does not say who" in resume(rig.gate, rig.pay_invoice, by, True)
            assert rig.paid == []

    def test_the_agent_cannot_approve_itself(self) -> None:
        rig = Rig()
        resume = self.start(rig)
        assert resume is not None
        assert "own payment" in resume(rig.gate, rig.pay_invoice, "buyer", True)
        assert rig.paid == []

    def test_a_yes_does_not_cover_a_problem_nobody_was_shown(self) -> None:
        rig = Rig()
        resume = self.start(rig)
        assert resume is not None
        rig.records.later = True
        seen = resume(rig.restart(), rig.pay_invoice, "maria", True)
        assert rig.paid == []
        assert "Changed just now" in seen or "as it is now" in seen

    def test_a_no_pays_nothing(self) -> None:
        rig = Rig()
        resume = self.start(rig)
        assert resume is not None
        resume(rig.gate, rig.pay_invoice, "maria", False)
        assert rig.paid == []

    def test_only_a_hold_asks(self) -> None:
        rig = Rig()
        assert self.start(rig, amount_cents=100) is None and rig.paid == ["INV-1"]
        rig = Rig()
        assert self.start(rig, account="XX9") is None and rig.paid == []
        rig = Rig("watch")
        assert self.start(rig) is None and rig.paid == ["INV-1"]
