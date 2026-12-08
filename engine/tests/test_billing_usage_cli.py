"""`scrumple billing usage push|reconcile`: the usage outbox from the command line, on a
SQLite file database, against the in-memory Stripe (no network)."""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from scruple.accounts.billing_link import BillingLink
from scruple.accounts.models import UsageIn
from scruple.accounts.plans import Meter
from scruple.accounts.service import AccountService
from scruple.auth.keys import ScryptParams
from scruple.billing.cli import cmd_usage_push, cmd_usage_reconcile
from scruple.billing.outbox import METERED
from scruple.billing.ports import PlanChange
from scruple.ci.plans import Plan
from scruple.storage import SQLiteStorage
from tests.stripe_selfserve_fake import KEY, FakeStripe

NOW = datetime.now(UTC).replace(microsecond=0)
MONTH = NOW.strftime("%Y-%m")


def _seed(path: Path) -> None:
    db = SQLiteStorage(str(path))
    svc = AccountService(db, params=ScryptParams(n=1024))
    svc.create_account("acme", "ops")
    BillingLink(svc).apply(
        PlanChange(
            account_id="acme",
            plan=Plan.GROWTH,
            status="active",
            customer_id="cus_Cli1",
            subscription_id="sub_1",
            event_id="evt_1",
            event_type="customer.subscription.created",
            occurred_at=NOW,
            livemode=False,
        )
    )

    def use(key: str, n: int) -> None:
        svc.ingest(
            "acme",
            [UsageIn(meter=Meter.GUARD_CHECKS, quantity=n, occurred_at=NOW, idempotency_key=key)],
        )

    use("before-outbox", 10)  # recorded while Stripe was not configured
    svc.outbox_meters = METERED
    use("queued", 5)
    db.close()


def _args(db: Path, **kw: object) -> argparse.Namespace:
    base: dict[str, object] = {
        "db": str(db),
        "json": True,
        "allow_live": False,
        "month": MONTH,
        "account": None,
        "dry_run": False,
        "retry_failed": False,
    }
    base.update(kw)
    return argparse.Namespace(**base)


def test_push_then_reconcile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "gate.db"
    _seed(db)
    fake = FakeStripe()
    assert cmd_usage_push(_args(db)) == 2  # no Stripe key: refused, nothing sent
    capsys.readouterr()
    monkeypatch.setenv("SCRUPLE_STRIPE_SECRET_KEY", KEY)

    assert cmd_usage_push(_args(db), transport=fake.transport()) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["sent_events"], out["sent_units"]) == (1, 5)

    assert cmd_usage_reconcile(_args(db, dry_run=True)) == 0  # no Stripe needed to look
    dry = json.loads(capsys.readouterr().out)
    (line,) = dry["before"]
    assert (line["used"], line["sent"], line["missing"]) == (15, 5, 10)
    assert len(fake.meter_events) == 1

    assert cmd_usage_reconcile(_args(db), transport=fake.transport()) == 0
    done = json.loads(capsys.readouterr().out)
    assert done["enqueued"] == 1 and done["push"]["sent_units"] == 10
    assert done["after"][0]["balanced"] and done["after"][0]["sent"] == 15
    assert sum(int(e["payload"]["value"]) for e in fake.meter_events.values()) == 15

    assert cmd_usage_reconcile(_args(db, json=False), transport=fake.transport()) == 0
    text = capsys.readouterr().out
    assert "all usage accounted for" in text and "balanced" in text
    assert len(fake.meter_events) == 2  # nothing sent twice


def test_the_parser_has_the_commands() -> None:
    from scruple.cli.main import build_parser

    p = build_parser()
    ns = p.parse_args(["billing", "usage", "reconcile", "--month", "2026-12", "--dry-run"])
    assert ns.fn is cmd_usage_reconcile and ns.dry_run and ns.month == "2026-12"
    assert p.parse_args(["billing", "usage", "push", "--json"]).fn is cmd_usage_push
