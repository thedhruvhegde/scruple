"""`scruple billing plan|push|catalog|offer|usage`: Stripe billing (test mode first).

    scruple billing plan --config billing.toml          # what would be sent; sends nothing
    SCRUPLE_STRIPE_BILLING_KEY=sk_test_... scruple billing push --config billing.toml
    scruple billing catalog show                        # the price catalogue, offline
    SCRUPLE_STRIPE_SECRET_KEY=sk_test_... scruple billing catalog sync --dry-run
    SCRUPLE_STRIPE_SECRET_KEY=sk_test_... scruple billing offer invoice --offer audit \
        --customer cus_... --amount-usd 12000 --reference Q-1 --invoice
    SCRUPLE_STRIPE_SECRET_KEY=sk_test_... scruple billing usage push    # the usage outbox
    SCRUPLE_STRIPE_SECRET_KEY=sk_test_... scruple billing usage reconcile --month 2026-12

Each configured tenant's decisions are metered first (`scruple usage sync`), then the
per-day totals not yet pushed are sent (`scruple.billing.push`). A live key is
refused unless the config says `mode = "live"` and `--allow-live` is passed.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import TYPE_CHECKING, Any

import httpx

if TYPE_CHECKING:
    from scruple.billing.stripe import StripeBillingClient

KEY_ENV = "SCRUPLE_STRIPE_BILLING_KEY"


def _prepare(args: argparse.Namespace) -> tuple[Any, Any, Any, Any, list[str]]:
    from scruple.billing.push import BillingConfig, ledger_for
    from scruple.service import AgentGate
    from scruple.settings import load_settings
    from scruple.storage import open_storage
    from scruple.usage.meter import usage_store_for

    config = BillingConfig.load(args.config)
    settings = load_settings()
    storage = open_storage(args.db or settings.database_dsn())
    tenants = [args.tenant] if args.tenant else sorted(config.customers)
    ledger = ledger_for(storage)
    usage = usage_store_for(storage)
    if ledger is None or usage is None:  # pragma: no cover - every backend here is SQL
        storage.close()
        raise ValueError("this database keeps no usage or billing ledger")
    for t in tenants:
        usage.sync(AgentGate(storage.for_tenant(t)))
    return config, storage, usage, ledger, tenants


def _print(report: Any, as_json: bool, dry: bool) -> None:
    def row(p: Any) -> dict[str, Any]:
        return {
            "tenant": p.tenant,
            "meter": p.meter.value,
            "day": p.day.isoformat(),
            "value": p.delta,
            "cumulative": p.cumulative,
            "event_name": p.event_name,
            "customer": p.customer,
            "identifier": p.identifier,
            "timestamp": p.timestamp,
        }

    if as_json:
        out = {
            "dry_run": dry,
            "planned": [row(p) for p in report.planned],
            "sent": [row(p) for p in report.sent],
            "failed": [{**row(p), "error": e} for p, e in report.failed],
            "stale": [
                {"tenant": t, "meter": m.value, "day": d.isoformat(), "value": v}
                for t, m, d, v in report.stale
            ],
        }
        print(json.dumps(out, sort_keys=True))
        return
    items = report.planned if dry else report.sent
    verb = "would send" if dry else "sent"
    for p in items:
        print(f"{verb} {p.tenant} {p.day} {p.meter.value}={p.delta} -> {p.event_name} {p.customer}")
    for p, e in report.failed:
        print(f"FAILED {p.tenant} {p.day} {p.meter.value}={p.delta}: {e}", file=sys.stderr)
    for t, m, d, v in report.stale:
        print(f"STALE {t} {d} {m.value}={v}: older than the lookback; not sent", file=sys.stderr)
    if not items and not report.failed:
        print("nothing to send")


def cmd_plan(args: argparse.Namespace) -> int:
    from scruple.billing.push import plan
    from scruple.clock import SystemClock

    config, storage, usage, ledger, tenants = _prepare(args)
    try:
        report = plan(config, usage, ledger, SystemClock().now(), tenants)
    finally:
        storage.close()
    _print(report, args.json, dry=True)
    return 0


def cmd_push(args: argparse.Namespace, transport: httpx.BaseTransport | None = None) -> int:
    from scruple.billing.push import push
    from scruple.billing.stripe import StripeBillingClient
    from scruple.clock import SystemClock

    key = os.environ.get(KEY_ENV, "")
    if not key:
        print(f"error: set {KEY_ENV} (an sk_test_ key) to push", file=sys.stderr)
        return 2
    config, storage, usage, ledger, tenants = _prepare(args)
    allow_live = bool(args.allow_live and config.mode == "live")
    try:
        with StripeBillingClient(key, transport=transport, allow_live=allow_live) as client:
            report = push(config, client, usage, ledger, SystemClock(), tenants)
    finally:
        storage.close()
    _print(report, args.json, dry=False)
    return 0 if report.ok else 1


SECRET_KEY_ENV = "SCRUPLE_STRIPE_SECRET_KEY"  # noqa: S105 - an env var name


def _client(
    args: argparse.Namespace, transport: httpx.BaseTransport | None
) -> StripeBillingClient | None:
    """The self-serve billing client from settings, or None (an error is printed)."""
    from scruple.billing.stripe import BillingError, StripeBillingClient
    from scruple.settings import load_settings

    key = load_settings().stripe_secret_key
    if key is None:
        print(f"error: set {SECRET_KEY_ENV} (an sk_test_ key)", file=sys.stderr)
        return None
    try:
        return StripeBillingClient(
            key.get_secret_value(), transport=transport, allow_live=bool(args.allow_live)
        )
    except BillingError as e:
        print(f"error: {e}", file=sys.stderr)
        return None


def cmd_catalog_show(args: argparse.Namespace) -> int:
    from scruple.billing import catalog as c

    data: dict[str, Any] = {
        "plans": [
            {
                "plan": s.plan.value,
                "monthly_usd": s.monthly_usd,
                "commitment": s.commitment,
                "prices": [s.base_price, *s.metered_prices],
            }
            for s in c.PLAN_SPECS.values()
        ],
        "guard_tiers": [
            {"up_to": t.up_to, "unit_cents": format(t.unit_cents.normalize(), "f")}
            for t in c.GUARD_TIERS
        ],
        "meters": [{"meter": m.meter.value, "event_name": m.event_name} for m in c.METERS],
        "offers": [
            {"offer": o.key, "name": o.name, "min_usd": o.min_usd, "max_usd": o.max_usd}
            for o in c.OFFERS.values()
        ],
        "coupons": [
            {
                "id": k.id,
                "percent_off": str(k.percent_off),
                "months": k.duration_in_months,
            }
            for k in c.COUPONS.values()
        ],
    }
    if args.json:
        print(json.dumps(data, sort_keys=True))
        return 0
    for p in data["plans"]:
        print(f"plan {p['plan']}: ${p['monthly_usd']:,}/month ({p['commitment']}) {p['prices']}")
    tiers = ", ".join(
        f"{'rest' if t['up_to'] is None else 'to ' + format(t['up_to'], ',')} @ {t['unit_cents']}c"
        for t in data["guard_tiers"]
    )
    print(f"guard checks (monthly, graduated): {tiers}")
    for m in data["meters"]:
        print(f"meter {m['meter']} -> {m['event_name']}")
    for o in data["offers"]:
        print(f"offer {o['offer']}: {o['name']}, ${o['min_usd']:,} to ${o['max_usd']:,}")
    for k in data["coupons"]:
        print(f"coupon {k['id']}: {k['percent_off']}% off for {k['months']} months")
    return 0


def cmd_catalog_sync(args: argparse.Namespace, transport: httpx.BaseTransport | None = None) -> int:
    from scruple.billing.stripe import BillingError
    from scruple.billing.sync import sync_catalog

    client = _client(args, transport)
    if client is None:
        return 2
    try:
        with client:
            report = sync_catalog(client, dry_run=bool(args.dry_run))
    except BillingError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report.as_json(), sort_keys=True))
    else:
        mode = "live" if report.livemode else "test"
        head = "plan (dry run, nothing changed)" if report.dry_run else "applied"
        print(f"stripe catalog sync, {mode} mode: {head}")
        for a in report.actions:
            print(f"  {a.line()}")
        if not report.pending and not report.conflicts:
            print("  in sync")
    return 1 if report.conflicts else 0


def cmd_offer_invoice(
    args: argparse.Namespace, transport: httpx.BaseTransport | None = None
) -> int:
    from scruple.billing.offers import invoice_offer
    from scruple.billing.stripe import BillingError

    client = None
    if not args.dry_run:
        client = _client(args, transport)
        if client is None:
            return 2
    try:
        out = invoice_offer(
            client,
            offer=args.offer,
            customer=args.customer,
            amount_usd=args.amount_usd,
            reference=args.reference,
            description=args.description,
            invoice=bool(args.invoice),
            finalize=bool(args.finalize),
            dry_run=bool(args.dry_run),
        )
    except BillingError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    finally:
        if client is not None:
            client.close()
    if args.json:
        print(json.dumps(out.as_json(), sort_keys=True))
        return 0
    verb = "would" if out.dry_run else "did"
    for step in out.steps:
        print(f"{verb}: {step}")
    if out.invoice_item_id:
        print(f"invoice item {out.invoice_item_id}")
    if out.invoice_id:
        print(f"invoice {out.invoice_id} {out.invoice_url or '(draft)'}")
    return 0


def _outbox(
    args: argparse.Namespace, transport: httpx.BaseTransport | None
) -> tuple[Any, Any, Any, int]:
    """(storage, outbox, sender or None, error code) for `billing usage ...`."""
    from scruple.accounts.billing_link import BillingLink
    from scruple.accounts.service import AccountService
    from scruple.billing.outbox import OutboxSender, UsageOutbox
    from scruple.settings import load_settings
    from scruple.storage import open_storage

    need_stripe = not getattr(args, "dry_run", False)
    client = _client(args, transport) if need_stripe else None
    if need_stripe and client is None:
        return None, None, None, 2
    storage = open_storage(args.db or load_settings().database_dsn())
    accounts = AccountService(storage)
    outbox = UsageOutbox(accounts)
    sender = None
    if client is not None:
        link = BillingLink(accounts)
        sender = OutboxSender(outbox, client, customer_for=link.customer_id)
    return storage, outbox, sender, 0


def cmd_usage_push(args: argparse.Namespace, transport: httpx.BaseTransport | None = None) -> int:
    """`scrumple billing usage push`: send the usage outbox to Stripe's meters, one pass."""
    storage, _, sender, code = _outbox(args, transport)
    if code:
        return code
    try:
        report = sender.push()
    finally:
        storage.close()
    if args.json:
        print(json.dumps(report.as_json(), sort_keys=True))
    else:
        print(
            f"sent {report.sent_events} meter events ({report.sent_units:,} units, "
            f"{report.sent_rows} usage events); claimed {report.claimed}; "
            f"{report.retry_later} to retry later; {report.failed} refused"
        )
        for reason, n in sorted(report.skipped.items()):
            print(f"  skipped {n} ({reason})")
        for e in report.errors:
            print(f"FAILED {e}", file=sys.stderr)
    return 1 if report.failed else 0


def cmd_usage_reconcile(
    args: argparse.Namespace, transport: httpx.BaseTransport | None = None
) -> int:
    """`scrumple billing usage reconcile --month YYYY-MM`: the month's usage against what
    the outbox sent; enqueue and send what is missing (Stripe de-duplicates resends)."""
    from scruple.billing.outbox import reconcile

    storage, outbox, sender, code = _outbox(args, transport)
    if code:
        return code
    try:
        report = reconcile(
            outbox,
            sender,
            args.month,
            account_id=args.account,
            dry_run=bool(args.dry_run),
            retry_failed=bool(args.retry_failed),
        )
    finally:
        storage.close()
    if args.json:
        print(json.dumps(report.as_json(), sort_keys=True))
        return 0
    head = "dry run, nothing changed" if report.dry_run else "applied"
    print(f"usage reconciliation for {report.month} ({head})")
    for x in report.before:
        state = "balanced" if x.balanced and not x.missing else f"{x.missing:,} missing"
        print(
            f"  {x.account_id} {x.meter}: used {x.used:,}; sent {x.sent:,}, pending "
            f"{x.pending:,}, skipped {x.skipped:,}, failed {x.failed:,}; {state}"
        )
        if x.missing_hours:
            print(f"    missing hours: {', '.join(x.missing_hours)}")
    if not report.dry_run:
        print(f"enqueued {report.enqueued} events; put back {report.requeued_failed} failed")
        if report.push is not None:
            p = report.push
            print(f"sent {p.sent_events} meter events ({p.sent_units:,} units)")
        left = [x for x in report.after if x.missing or x.pending or x.failed]
        print("all usage accounted for" if not left else f"{len(left)} lines still open")
    return 0


def add_billing_parser(sub: Any, default_db: str) -> None:
    b = sub.add_parser("billing", help="push usage to Stripe metered billing (test mode)")
    bs = b.add_subparsers(dest="billing_cmd", required=True)

    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--config", required=True, help="billing TOML file ([billing] table)")
        p.add_argument(
            "--db",
            default=None,
            help=f"SQLite path or postgresql:// URL (default: $SCRUPLE_DATABASE_URL, "
            f"else {default_db})",
        )
        p.add_argument("--tenant", default=None, help="one tenant (default: every configured)")
        p.add_argument("--json", action="store_true")

    p = bs.add_parser("plan", help="show what would be sent; sends nothing")
    common(p)
    p.set_defaults(fn=cmd_plan)
    q = bs.add_parser("push", help=f"send unpushed usage (key from ${KEY_ENV})")
    common(q)
    q.add_argument("--allow-live", action="store_true", help='with mode = "live" only')
    q.set_defaults(fn=cmd_push)

    cat = bs.add_parser("catalog", help="the price catalogue and its Stripe sync")
    cs = cat.add_subparsers(dest="catalog_cmd", required=True)
    show = cs.add_parser("show", help="print the catalogue (offline)")
    show.add_argument("--json", action="store_true")
    show.set_defaults(fn=cmd_catalog_show)
    sync = cs.add_parser(
        "sync", help=f"create/update Stripe meters, products, prices, coupon (${SECRET_KEY_ENV})"
    )
    sync.add_argument("--dry-run", action="store_true", help="print the plan; change nothing")
    sync.add_argument("--allow-live", action="store_true", help="accept an sk_live_ key")
    sync.add_argument("--json", action="store_true")
    sync.set_defaults(fn=cmd_catalog_sync)

    off = bs.add_parser("offer", help="fixed-fee offers (audit, red-team pack, sample)")
    os_ = off.add_subparsers(dest="offer_cmd", required=True)
    inv = os_.add_parser("invoice", help="invoice a fixed-fee offer to a Stripe customer")
    inv.add_argument("--offer", required=True, help="audit, redteam or environment-sample")
    inv.add_argument("--customer", required=True, help="Stripe customer id (cus_...)")
    inv.add_argument("--amount-usd", type=int, required=True, help="the quoted fixed fee")
    inv.add_argument("--reference", required=True, help="quote or PO id (idempotency)")
    inv.add_argument("--description", default=None)
    inv.add_argument("--invoice", action="store_true", help="put it on a new invoice now")
    inv.add_argument("--finalize", action="store_true", help="finalize (send) that invoice")
    inv.add_argument("--dry-run", action="store_true", help="print the steps; call nothing")
    inv.add_argument("--allow-live", action="store_true", help="accept an sk_live_ key")
    inv.add_argument("--json", action="store_true")
    inv.set_defaults(fn=cmd_offer_invoice)

    use = bs.add_parser("usage", help="the durable usage outbox to Stripe's meters")
    us = use.add_subparsers(dest="usage_cmd", required=True)

    def db_flag(p: argparse.ArgumentParser) -> None:
        p.add_argument(
            "--db",
            default=None,
            help=f"SQLite path or postgresql:// URL (default: $SCRUPLE_DATABASE_URL, "
            f"else {default_db})",
        )
        p.add_argument("--allow-live", action="store_true", help="accept an sk_live_ key")
        p.add_argument("--json", action="store_true")

    up = us.add_parser("push", help=f"send pending usage to Stripe, one pass (${SECRET_KEY_ENV})")
    db_flag(up)
    up.set_defaults(fn=cmd_usage_push)
    rc = us.add_parser(
        "reconcile", help="compare a month's usage with what was sent; send what is missing"
    )
    rc.add_argument("--month", required=True, help="YYYY-MM (UTC)")
    rc.add_argument("--account", default=None, help="one account (default: all)")
    rc.add_argument("--dry-run", action="store_true", help="report only; change and send nothing")
    rc.add_argument(
        "--retry-failed", action="store_true", help="also resend events Stripe refused before"
    )
    db_flag(rc)
    rc.set_defaults(fn=cmd_usage_reconcile)


__all__ = [
    "KEY_ENV",
    "SECRET_KEY_ENV",
    "add_billing_parser",
    "cmd_catalog_show",
    "cmd_catalog_sync",
    "cmd_offer_invoice",
    "cmd_plan",
    "cmd_push",
    "cmd_usage_push",
    "cmd_usage_reconcile",
]
