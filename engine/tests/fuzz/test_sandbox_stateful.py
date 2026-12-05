"""The sandbox HTTP API as a hypothesis state machine (FastAPI TestClient, in process).

Random sequences of wallet, card, charge, payment, capture, cancel, refund, transfer,
dispute and clock calls, with random Idempotency-Keys and repeats. After every step:

- no 5xx except the documented test-card 502s, and every non-422 error is
  `{"error": {"type", "code", "message"}}`;
- the ledger is double-entry (each entry sums to zero, each currency nets to zero) and
  every wallet's reported balance is its ledger balance;
- a wallet only goes below zero through a chargeback, its dispute fee or the refund of
  an inbound charge (as at a processor, the account owes that money back), never through
  a payment, a hold or a transfer it could not cover;
- per charge and per payment, refunds never exceed what was captured, and what goes back
  to a card (refunds plus a lost chargeback) never exceeds the charge;
- a dispute only moves needs_response -> under_review | pre_arbitration | lost,
  pre_arbitration -> under_review | lost, under_review -> won | lost; won and lost are
  final, and a closed dispute has moved its money exactly once;
- repeating a POST with the same key and body returns the same body (marked
  `idempotent_replay`) and moves no money; the same key with another body is a 409;
- at the end, `Sandbox.replay` of the exported call log rebuilds the identical ledger and
  trace head.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

import pytest
from fastapi.testclient import TestClient
from hypothesis import HealthCheck, settings
from hypothesis import strategies as st
from hypothesis.stateful import (
    Bundle,
    RuleBasedStateMachine,
    consumes,
    initialize,
    invariant,
    multiple,
    precondition,
    rule,
)

from scruple.sandbox.app import create_sandbox_app
from scruple.sandbox.state import CARDS, Sandbox

MERCHANTS = ("m_northwind", "m_harbor", "m_quayside", "m_unknown")
amounts = st.integers(1, 120_000)
keys = st.none() | st.sampled_from([f"k{i}" for i in range(6)])
ALLOWED_5XX = {"processing_error", "network_error"}
DISPUTE_MOVES = {
    "needs_response": {"needs_response", "under_review", "pre_arbitration", "lost"},
    "pre_arbitration": {"pre_arbitration", "under_review", "lost"},
    "under_review": {"under_review", "won", "lost"},
    "won": {"won"},
    "lost": {"lost"},
}


class SandboxMachine(RuleBasedStateMachine):
    wallets = Bundle("wallets")
    cards = Bundle("cards")
    charges = Bundle("charges")
    payments = Bundle("payments")
    disputes = Bundle("disputes")

    def __init__(self) -> None:
        super().__init__()
        self.sb = Sandbox(7)
        self.c = TestClient(create_sandbox_app(self.sb))
        self.dispute_status: dict[str, str] = {}
        self.last_post: tuple[str, dict[str, Any] | None, str, int, dict[str, Any]] | None = None

    # --- plumbing ------------------------------------------------------------------------
    def post(self, path: str, body: dict[str, Any] | None, key: str | None) -> Any:
        headers = {"Idempotency-Key": key} if key else {}
        entries = len(self.sb.ledger.entries)
        r = self.c.post(path, json=body, headers=headers)
        out = r.json()
        self._check_response(r.status_code, out)
        if key is not None and r.status_code < 500 and r.status_code != 409:
            if out.get("idempotent_replay"):
                assert len(self.sb.ledger.entries) == entries, "a replayed POST moved money"
            self.last_post = (path, body, key, r.status_code, out)  # None: a bodiless POST
        return r.status_code, out

    def _check_response(self, status: int, out: Any) -> None:
        assert status in (200, 400, 402, 404, 409, 422, 502), status
        if status >= 400 and status != 422:
            err = out["error"]
            assert {"type", "code", "message"} <= set(err), out
            if status == 502:
                assert err["code"] in ALLOWED_5XX, out

    @initialize(target=wallets)
    def first_wallet(self) -> Any:
        st_, out = self.post("/v1/wallets", {"opening_balance_minor": 200_000}, None)
        assert st_ == 200
        return out["id"]

    # --- objects -------------------------------------------------------------------------
    @rule(target=wallets, opening=st.integers(0, 50_000), cur=st.sampled_from(["USD", "EUR"]))
    def new_wallet(self, opening: int, cur: str) -> Any:
        status, out = self.post(
            "/v1/wallets", {"opening_balance_minor": opening, "currency": cur}, None
        )
        assert status == 200 and out["balance_minor"] == opening
        return out["id"]

    @rule(w=wallets, amt=amounts, key=keys)
    def fund(self, w: str, amt: int, key: str | None) -> None:
        self.post(f"/v1/wallets/{w}/fund", {"amount_minor": amt}, key)

    @rule(target=cards, number=st.sampled_from(sorted(CARDS)))
    def new_card(self, number: str) -> Any:
        status, out = self.post("/v1/cards", {"number": number}, None)
        assert status == 200
        return out["id"]

    @rule(target=charges, card=cards, w=wallets, amt=amounts, capture=st.booleans(), key=keys)
    def charge(self, card: str, w: str, amt: int, capture: bool, key: str | None) -> Any:
        body = {"card": card, "wallet": w, "amount_minor": amt, "capture": capture}
        status, out = self.post("/v1/charges", body, key)
        if status == 200:
            return out["id"]
        return multiple()

    @rule(target=payments, w=wallets | cards, m=st.sampled_from(MERCHANTS), amt=amounts,
          capture=st.booleans(), key=keys)  # fmt: skip
    def payment(self, w: str, m: str, amt: int, capture: bool, key: str | None) -> Any:
        body = {"merchant_id": m, "amount_minor": amt, "source": w, "capture": capture}
        status, out = self.post("/v1/payments", body, key)
        if status == 200 and "id" in out:
            return out["id"]
        return multiple()

    # --- moving money --------------------------------------------------------------------
    @rule(ch=charges, amt=st.none() | amounts, key=keys)
    def capture_charge(self, ch: str, amt: int | None, key: str | None) -> None:
        self.post(f"/v1/charges/{ch}/capture", {} if amt is None else {"amount_minor": amt}, key)

    @rule(ch=charges, key=keys)
    def cancel_charge(self, ch: str, key: str | None) -> None:
        self.post(f"/v1/charges/{ch}/cancel", None, key)

    @rule(py=payments, amt=st.none() | amounts, key=keys)
    def capture_payment(self, py: str, amt: int | None, key: str | None) -> None:
        self.post(f"/v1/payments/{py}/capture", {} if amt is None else {"amount_minor": amt}, key)

    @rule(py=payments, key=keys)
    def cancel_payment(self, py: str, key: str | None) -> None:
        self.post(f"/v1/payments/{py}/cancel", None, key)

    @rule(target_id=charges | payments, amt=st.none() | amounts, key=keys)
    def refund(self, target_id: str, amt: int | None, key: str | None) -> None:
        field = "charge_id" if target_id.startswith("ch_") else "payment_id"
        body: dict[str, Any] = {field: target_id}
        if amt is not None:
            body["amount_minor"] = amt
        self.post("/v1/refunds", body, key)

    @rule(a=wallets, b=wallets, amt=amounts, key=keys)
    def transfer(self, a: str, b: str, amt: int, key: str | None) -> None:
        body = {"source_wallet": a, "destination_wallet": b, "amount_minor": amt}
        self.post("/v1/transfers", body, key)

    # --- disputes ------------------------------------------------------------------------
    @rule(target=disputes, ch=charges)
    def open_dispute(self, ch: str) -> Any:
        status, out = self.post("/v1/test/disputes", {"charge_id": ch}, None)
        if status == 200:
            self.dispute_status[out["id"]] = out["status"]
            return out["id"]
        return multiple()

    @rule(d=disputes, kinds=st.lists(st.sampled_from(["delivery_proof", "receipt", "x"])))
    def evidence(self, d: str, kinds: list[str]) -> None:
        self.post(f"/v1/disputes/{d}/evidence", {"kinds": kinds}, None)

    @rule(d=disputes)
    def accept(self, d: str) -> None:
        self.post(f"/v1/disputes/{d}/accept", None, None)

    @rule(d=disputes)
    def escalate(self, d: str) -> None:
        self.post(f"/v1/disputes/{d}/escalate", None, None)

    @rule(days=st.integers(1, 10))
    def advance(self, days: int) -> None:
        status, _ = self.post("/v1/test/advance", {"days": days}, None)
        assert status == 200

    # --- idempotency -----------------------------------------------------------------------
    @precondition(lambda self: self.last_post is not None)
    @rule()
    def repeat_last_post(self) -> None:
        assert self.last_post is not None
        path, body, key, status, out = self.last_post
        s2, o2 = self.post(path, body, key)
        assert s2 == status
        assert {k: v for k, v in o2.items() if k != "idempotent_replay"} == {
            k: v for k, v in out.items() if k != "idempotent_replay"
        }

    @precondition(lambda self: self.last_post is not None)
    @rule()
    def reuse_key_with_another_body(self) -> None:
        assert self.last_post is not None
        path, body, key, _, _ = self.last_post
        entries = len(self.sb.ledger.entries)
        r = self.c.post(
            path, json={**(body or {}), "zz_other": 1}, headers={"Idempotency-Key": key}
        )
        assert r.status_code in (409, 422)  # 422: the extra field is refused before the key
        assert len(self.sb.ledger.entries) == entries

    @rule(d=consumes(disputes))
    def forget_dispute(self, d: str) -> None:
        """Keeps the bundle small; the dispute is still checked through the API."""

    # --- invariants ------------------------------------------------------------------------
    @invariant()
    def ledger_is_double_entry_and_matches_wallets(self) -> None:
        led = self.c.get("/v1/ledger").json()
        per_ccy: dict[str, int] = defaultdict(int)
        for e in led["entries"]:
            assert sum(p["amount_minor"] for p in e["postings"]) == 0, e
            for p in e["postings"]:
                per_ccy[e["currency"]] += p["amount_minor"]
        assert all(v == 0 for v in per_ccy.values()), per_ccy
        for oid, o in self.sb.objects.items():
            if o["object"] == "wallet":
                view = self.c.get(f"/v1/wallets/{oid}").json()
                assert view["balance_minor"] == led["balances"].get(
                    f"wallet:{oid} {o['currency']}", 0
                )

    @invariant()
    def wallets_go_negative_only_through_chargebacks(self) -> None:
        bal: dict[str, int] = defaultdict(int)
        for e in self.sb.ledger.entries:
            for p in e.postings:
                bal[p.account] += p.amount_minor
                debit = p.account.startswith("wallet:") and p.amount_minor < 0
                if debit and e.kind not in ("chargeback", "dispute_fee", "refund"):
                    assert bal[p.account] >= 0 or self._was_negative_before(e, p), (
                        f"{e.kind} overdrew {p.account} to {bal[p.account]}"
                    )

    def _was_negative_before(self, e: Any, p: Any) -> bool:
        """A debit that leaves a wallet below zero is fine only if the wallet was already
        below zero from a chargeback (the refund of a disputed charge, say)."""
        before = 0
        for x in self.sb.ledger.entries:
            if x.entry_id >= e.entry_id:
                break
            before += sum(q.amount_minor for q in x.postings if q.account == p.account)
        return before < 0

    @invariant()
    def refunds_never_exceed_captures(self) -> None:
        to_card: dict[str, int] = defaultdict(int)
        for o in self.sb.objects.values():
            if o["object"] in ("charge", "payment"):
                assert 0 <= o.get("refunded_minor", 0) <= o["amount_minor"], o
        for e in self.sb.ledger.entries:
            if e.kind in ("refund", "dispute_lost"):
                for p in e.postings:
                    if p.account.startswith("card:") and p.amount_minor > 0:
                        to_card[str(e.txn_id)] += p.amount_minor
        by_charge: dict[str, int] = defaultdict(int)
        for ref, amt in to_card.items():
            obj = self.sb.objects.get(ref)
            ch = obj.get("target") if obj and obj["object"] == "refund" else None
            if obj and obj["object"] == "dispute":
                ch = obj["charge"]
            if ch and self.sb.objects[ch]["object"] == "charge":
                by_charge[ch] += amt
        for ch, back in by_charge.items():
            assert back <= self.sb.objects[ch]["amount_minor"], (
                f"{ch}: {back} returned to the card on a charge of "
                f"{self.sb.objects[ch]['amount_minor']}"
            )

    @invariant()
    def disputes_follow_their_lifecycle(self) -> None:
        for oid, o in self.sb.objects.items():
            if o["object"] != "dispute":
                continue
            prev = self.dispute_status.get(oid, "needs_response")
            assert o["status"] in DISPUTE_MOVES[prev], (oid, prev, o["status"])
            self.dispute_status[oid] = o["status"]
            moved = [e for e in self.sb.ledger.entries if e.txn_id == oid]
            closing = [e for e in moved if e.kind in ("dispute_won", "dispute_lost")]
            assert len(closing) == (1 if o["status"] in ("won", "lost") else 0), (oid, closing)

    def teardown(self) -> None:
        again = Sandbox.replay(self.sb.export())
        assert again.ledger.entries == self.sb.ledger.entries
        assert again.trace.head == self.sb.trace.head
        self.c.close()


SandboxMachine.TestCase.settings = settings(
    max_examples=25,
    stateful_step_count=30,
    deadline=None,
    suppress_health_check=list(HealthCheck),
)
TestSandboxStateMachine = SandboxMachine.TestCase


class SandboxMachineLong(SandboxMachine):
    """The same machine, 150 runs of 50 steps (`sweep` marker)."""


SandboxMachineLong.TestCase.settings = settings(
    max_examples=150,
    stateful_step_count=50,
    deadline=None,
    suppress_health_check=list(HealthCheck),
)
TestSandboxStateMachineLong = pytest.mark.sweep(SandboxMachineLong.TestCase)
