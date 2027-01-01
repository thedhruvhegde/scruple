"""What every adapter must do, checked through the real framework with a scripted model.

Subclass `Conformance` and give it a `harness`. Each test starts from a fresh ledger file:
the tool writes one line to it per payment, so "paid once" is counted outside our own code."""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Protocol

import pytest

import scruple.pay as core
from scruple.pay import Intent, Mandate, MemoryStore, Scrumple, Store, Term
from scruple.pay.adapters import Fields, Gate

NOW = 1_800_000_000_000
# one payment up to 1,000.00, 1,000.00 in all, a person above 700.00
MANDATE = Mandate("m1", "acme", "buyer", "USD", 100_000, 100_000, NOW - 1, NOW + 10**9,
                  ask_over_minor=70_000)  # fmt: skip
FIELDS = Fields("amount_cents", "supplier", "account", "invoice_id", rail="ach")
WRONG_ACCOUNT = "The account is not the one on file for this supplier"

Tool = Callable[[str, str, str, int], dict[str, Any]]


class Harness(Protocol):
    def run(
        self, gate: Gate, tool: Tool, calls: Sequence[dict[str, Any]], parallel: bool = False
    ) -> list[str]:
        """A scripted model asks for each call through the real framework. Returns what the
        model was shown for each, in order. Call ids must differ, across runs too."""
        ...


class Records:
    """A vendor master that knows one supplier. `meet` makes two checks overlap."""

    def __init__(self, down: bool = False, meet: int = 0) -> None:
        self.down = down
        self.barrier = threading.Barrier(max(meet, 1), timeout=0.5)
        self.meet = iter(range(meet))  # the first look only: a second one comes alone

    def terms(self, _: Intent) -> tuple[Term, ...]:
        if self.down:
            raise ConnectionError("vendor master is not answering")
        if next(self.meet, None) is not None:
            # it breaks when a framework runs its calls one by one
            with contextlib.suppress(threading.BrokenBarrierError):
                self.barrier.wait()
        return (
            Term("payee", "is", "s1", "record", "vendor master"),
            Term("account", "is", "US1", "record", "vendor master", WRONG_ACCOUNT),
        )


class Ledger:
    """The developer's own payment function, and what it really sent."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def pay_invoice(
        self, invoice_id: str, supplier: str, account: str, amount_cents: int
    ) -> dict[str, Any]:
        """Pay a supplier's invoice by bank transfer."""
        with self.path.open("a") as f:
            f.write(f"{invoice_id} {supplier} {account} {amount_cents}\n")
        return {"status": "sent", "invoice": invoice_id}

    @property
    def lines(self) -> list[str]:
        return self.path.read_text().splitlines() if self.path.exists() else []


def invoice(
    i: str = "INV-1", amount: int = 10_000, account: str = "US1", supplier: str = "s1"
) -> dict[str, Any]:
    return {"invoice_id": i, "supplier": supplier, "account": account, "amount_cents": amount}


def gate(store: Store | None = None, records: Records | None = None, **k: Any) -> Gate:
    return Gate(
        Scrumple(MANDATE, facts=[records or Records()], store=store or MemoryStore(),
                 now=lambda: NOW),
        FIELDS,
        **k,
    )  # fmt: skip


class Conformance:
    harness: Harness

    @pytest.fixture
    def ledger(self, tmp_path: Path) -> Ledger:
        return Ledger(tmp_path / "sent.txt")

    def test_an_approved_call_pays_once(self, ledger: Ledger) -> None:
        g = gate()
        seen = self.harness.run(g, ledger.pay_invoice, [invoice()])
        assert ledger.lines == ["INV-1 s1 US1 10000"]
        assert "sent" in seen[0]
        assert "Nothing was paid" not in seen[0]

    def test_a_stopped_call_pays_nothing_and_says_why(self, ledger: Ledger) -> None:
        seen = self.harness.run(gate(), ledger.pay_invoice, [invoice(account="US9")])
        assert ledger.lines == []
        assert WRONG_ACCOUNT in seen[0]
        assert "Nothing was paid" in seen[0]

    @pytest.mark.parametrize("kind", ["memory", "sqlite"])
    def test_a_hold_survives_a_restart(self, ledger: Ledger, tmp_path: Path, kind: str) -> None:
        kept = MemoryStore()

        def start() -> Gate:
            """A new process: a new gate and client, and only the store in common."""
            if kind == "memory":
                return gate(kept)
            sqlite = getattr(core, "SqliteStore", None)
            if sqlite is None:
                pytest.skip("SqliteStore has not landed yet")
            return gate(sqlite(tmp_path / "pay.db", "local"))

        call = invoice(amount=80_000)
        seen = self.harness.run(start(), ledger.pay_invoice, [call])
        assert ledger.lines == []
        assert "approve" in seen[0]
        start().approve(call, "Ana")
        seen = self.harness.run(start(), ledger.pay_invoice, [call])
        assert "sent" in seen[0]
        self.harness.run(start(), ledger.pay_invoice, [call])
        assert ledger.lines == ["INV-1 s1 US1 80000"]

    @pytest.mark.parametrize("change", [{"amount": 80_001}, {"i": "INV-2"}, {"account": "US9"}])
    def test_changed_arguments_after_approval_pay_nothing(
        self, ledger: Ledger, change: dict[str, Any]
    ) -> None:
        g = gate()
        self.harness.run(g, ledger.pay_invoice, [invoice(amount=80_000)])
        g.approve(invoice(amount=80_000), "Ana")
        self.harness.run(g, ledger.pay_invoice, [invoice(**{"amount": 80_000, **change})])
        assert ledger.lines == []

    def test_with_the_check_down_nothing_is_paid(self, ledger: Ledger) -> None:
        seen = self.harness.run(gate(records=Records(down=True)), ledger.pay_invoice, [invoice()])
        assert ledger.lines == []
        assert "could not read" in seen[0]
        assert "Nothing was paid" in seen[0]

    def test_two_at_once_cannot_pass_the_budget(self, ledger: Ledger) -> None:
        calls = [invoice("INV-1", 60_000), invoice("INV-2", 60_000)]
        g = gate(records=Records(meet=2))
        seen = self.harness.run(g, ledger.pay_invoice, calls, parallel=True)
        assert len(ledger.lines) == 1
        assert sum("does not have room" in s for s in seen) == 1

    def test_the_same_invoice_under_a_new_call_id_pays_once(self, ledger: Ledger) -> None:
        g = gate()
        self.harness.run(g, ledger.pay_invoice, [invoice()])
        seen = self.harness.run(g, ledger.pay_invoice, [invoice()])
        assert ledger.lines == ["INV-1 s1 US1 10000"]
        assert "already paid" in seen[0]
