"""Scrumple Guard kit quickstart: a pre-flight mandate check before each agent payment.

    uv run python examples/guard_quickstart.py

Offline and deterministic: every mandate, merchant, amount and key below is synthetic.
Walks through docs/guard/QUICKSTART.md: an allowed payment, a denied one with its
reasons and the in-mandate alternative, a step-up, the same check on an AP2 object, and
the local meter.
"""

from __future__ import annotations

import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

from scruple.guard.kit import FileUsageStore, Guard, ProtocolPayment
from scruple.guard.kit.guard import Decision
from scruple.guard.mandate import Mandate, MerchantRecord, PaymentRequest, sign_mandate
from scruple.guard.protocols import ENCODERS
from scruple.guard.protocols.intent import POLICY_KEY, generate

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=UTC)
USER_KEY = "synthetic-user-mandate-key"  # in production: the user's wallet signs the mandate


def show(label: str, d: Decision) -> None:
    print(f"\n{label}: {d.verdict.upper()}  ({d.latency_ms:.2f} ms, meter: {d.metered})")
    for r in d.reasons:
        print(f"  - {r.rule} [{r.outcome}] {r.detail}")
    if d.alternative_amount_minor is not None:
        print(f"  in-mandate alternative: {d.alternative_amount_minor / 100:.2f} {d.currency}")


def payment(
    n: int, cents: int, hour: int, merchant: str = "office-depot-synthetic"
) -> PaymentRequest:
    return PaymentRequest(
        request_id=f"pay-{n}",
        mandate_id="ops-agent-dec",
        agent_id="procurement-agent",
        merchant_id=merchant,
        mcc="5943",
        payee_account=f"acct-{merchant}",
        currency="USD",
        amount_minor=cents,
        shipping_minor=cents,  # no itemised cart in this example: the amount is the cart
        idempotency_key=f"idem-{n}",
        at=T0 + timedelta(hours=hour),
    )


def main(usage_dir: Path | None = None) -> list[Decision]:
    # 1. The mandate the user signed (synthetic): 50.00 per payment, 200.00 in total,
    #    the user approves anything above 30.00 (also across split payments in 24 h).
    mandate = sign_mandate(
        Mandate(
            mandate_id="ops-agent-dec",
            principal_id="acme-finance",
            agent_id="procurement-agent",
            currency="USD",
            issued_at=T0,
            expires_at=T0 + timedelta(days=31),
            per_txn_cap_minor=50_00,
            cumulative_cap_minor=200_00,
            step_up_above_minor=30_00,
        ),
        USER_KEY,
    )
    merchants = {
        "office-depot-synthetic": MerchantRecord(
            merchant_id="office-depot-synthetic",
            mcc="5943",
            payee_account="acct-office-depot-synthetic",
        )
    }
    with tempfile.TemporaryDirectory() as tmp:
        store = FileUsageStore((usage_dir or Path(tmp)) / "guard-usage.json")
        guard = Guard(
            mandate,
            "developer",
            registry=merchants,
            key=USER_KEY,
            usage_store=store,
            api_key=None,
            clock=lambda: T0,
        )

        # 2. One call before each payment.
        out = [guard.check(payment(1, 24_00, hour=1))]
        show("24.00 toner", out[-1])

        out.append(guard.check(payment(2, 72_00, hour=30)))  # over the per-payment cap
        show("72.00 chair", out[-1])

        # 3. The agent retries inside the mandate, at the alternative the Guard offered.
        alt = out[-1].alternative_amount_minor
        assert alt is not None
        out.append(guard.check(payment(3, alt, hour=30)))
        show(f"{alt / 100:.2f} chair instead", out[-1])

        # A second purchase from the same merchant within 24 h: split-purchase step-up.
        out.append(guard.check(payment(4, 18_00, hour=31)))
        show("18.00 desk lamp", out[-1])
        if out[-1].verdict == "step_up":
            print("  -> ask the user to approve (scruple.guard.rules.approval_prompt)")

        # 4. The same check on a protocol object: a synthetic AP2 mandate chain. Protocol
        #    amounts are canonical micro-units (USD 1.00 = 1_000_000).
        intent = generate(3).with_(items=())
        ap2 = Guard(
            intent.policy(),
            registry=intent.registry_for("ap2"),
            key=POLICY_KEY,
            context=intent.keyring.context(intent.now),
            usage_store=store,
            api_key=None,
            clock=lambda: T0,
        )
        out.append(ap2.check(ProtocolPayment("ap2", ENCODERS["ap2"](intent)), now=intent.now))
        show("AP2 object", out[-1])

        u = guard.usage()
        print(
            f"\nmeter {u.month}: {u.checks} checks on the {u.plan} plan, "
            f"{u.free_remaining} of {u.free_checks_per_month} free left (local count)"
        )
    return out


if __name__ == "__main__":
    main()
