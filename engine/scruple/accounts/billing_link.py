"""The accounts side of Stripe billing: plan changes, customers, coupons, processed events.

    link = BillingLink(accounts)                      # accounts: an AccountService
    BillingService.from_settings(settings, plan_sink=link, accounts=link,
                                 processed=SQLProcessedEvents(accounts))
    OutboxSender(UsageOutbox(accounts), client, customer_for=link.customer_id)

`BillingLink` implements both billing seams (`scruple.billing.ports`):

- `PlanSink.apply(change)`: a verified Stripe event's plan and status reach the
  account. The account's plan changes through `AccountService.set_plan`, so the
  managing tenant's audit chain records it, with the Stripe event id and type; every
  applied event is also audited as `accounts.billing_event`. Stripe does not deliver
  in order, so the event time of the last plan change and of the last status change
  are stored per account (`account_billing`), and an event older than the one
  already applied changes nothing: a late `customer.subscription.updated` (growth)
  cannot undo a newer `customer.subscription.deleted` (free). Applying the same
  event twice changes nothing either. An event for an account that does not exist is
  logged and acknowledged (Stripe would otherwise retry it for days).
- `BillingAccounts`: a caller manages the billing of accounts its own tenant manages
  (`Account.tenant`); the account's Stripe customer id is the one stored from its
  first checkout webhook; only an account with the `design_partner` flag may apply
  the design-partner coupon (`set_design_partner`, audited; `POST
  /v1/accounts/{account_id}/billing` and `scrumple keys partner --api`).

`SQLProcessedEvents` is the persistent `ProcessedEvents`: webhook event ids in
`billing_webhook_events`, so a redelivery after a restart is still a duplicate.

Tables: `scruple.storage.account_billing` (created on first use on SQLite; migration
0019 on PostgreSQL).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, StrictBool

from scruple.accounts.plans import PlanName
from scruple.accounts.service import AccountService, UnknownAccountError
from scruple.audit.log import AuditLog
from scruple.auth.models import DEFAULT_TENANT
from scruple.billing.catalog import DESIGN_PARTNER_COUPON
from scruple.billing.ports import PlanChange
from scruple.storage import account_billing as tables
from scruple.storage.lazy import Dialect, connection_of, ensure_tables, table_exists
from scruple.storage.sql import Connection, Row

if TYPE_CHECKING:
    import httpx

    from scruple.billing.api import BillingService
    from scruple.settings import Settings

LOG = logging.getLogger("scruple.accounts.billing")

EVENT_BILLING_EVENT = "accounts.billing_event"
EVENT_DESIGN_PARTNER_SET = "accounts.design_partner_set"
STRIPE_ACTOR = "stripe-webhook"


def _ts(d: datetime) -> str:
    return d.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _dt(s: str | None) -> datetime | None:
    return None if s is None else datetime.fromisoformat(s.replace("Z", "+00:00"))


class AccountBilling(BaseModel):
    """An account's billing link, as `GET /v1/accounts/{account_id}/billing` shows it."""

    model_config = ConfigDict(frozen=True)

    account_id: str
    plan: PlanName
    design_partner: bool = False
    stripe_customer_id: str | None = None
    subscription_id: str | None = None
    subscription_status: str | None = None
    plan_event_at: datetime | None = None
    plan_event_id: str | None = None
    status_event_at: datetime | None = None
    updated_at: datetime | None = None


class DesignPartnerIn(BaseModel):
    """`POST /v1/accounts/{account_id}/billing`."""

    model_config = ConfigDict(extra="forbid")

    design_partner: StrictBool


class _Store:
    def __init__(self, accounts: AccountService) -> None:
        self.accounts = accounts
        self.conn: Connection
        self.dialect: Dialect
        self.conn, self.dialect = connection_of(accounts.storage)

    def ensure(self) -> None:
        ensure_tables(self.conn, tables.statements(self.dialect), self.dialect)

    def exists(self) -> bool:
        return table_exists(self.conn, self.dialect, tables.BILLING)


class BillingLink:
    """`PlanSink` and `BillingAccounts` over an `AccountService` (see the module doc)."""

    def __init__(self, accounts: AccountService) -> None:
        self._accounts = accounts
        self._store = _Store(accounts)

    @property
    def _conn(self) -> Connection:
        return self._store.conn

    def _audit(self, tenant: str, event: str, actor: str, payload: dict[str, object]) -> None:
        AuditLog(self._accounts.storage.for_tenant(tenant), self._accounts.clock).append(
            event, actor, payload
        )

    def _row(self, account_id: str, *, lock: bool = False) -> Row | None:
        if not self._store.exists():
            return None
        sql = "SELECT * FROM account_billing WHERE account_id=?"
        if lock and self._store.dialect == "postgres":
            sql += " FOR UPDATE"  # concurrent deliveries for one account apply in turn
        rows = self._conn.query(sql, (account_id,))
        return rows[0] if rows else None

    def _ensure_row(self, account_id: str) -> Row:
        self._store.ensure()
        self._conn.execute(
            "INSERT INTO account_billing (account_id, design_partner, updated_at) "
            "VALUES (?,0,?) ON CONFLICT (account_id) DO NOTHING",
            (account_id, _ts(self._accounts.now())),
        )
        row = self._row(account_id, lock=True)
        assert row is not None
        return row

    # --- reads ----------------------------------------------------------------------

    def get(self, account_id: str, tenant: str | None = None) -> AccountBilling:
        """The account's billing link. With `tenant`, only an account that tenant
        manages (else `UnknownAccountError`)."""
        acct = self._accounts.get_account(account_id)
        if acct is None or (tenant is not None and acct.tenant != tenant):
            raise UnknownAccountError(f"no account {account_id}")
        r = self._row(account_id)
        if r is None:
            return AccountBilling(account_id=account_id, plan=acct.plan)
        return AccountBilling(
            account_id=account_id,
            plan=acct.plan,
            design_partner=bool(r["design_partner"]),
            stripe_customer_id=r["stripe_customer_id"],
            subscription_id=r["subscription_id"],
            subscription_status=r["subscription_status"],
            plan_event_at=_dt(r["plan_event_at"]),
            plan_event_id=r["plan_event_id"],
            status_event_at=_dt(r["status_event_at"]),
            updated_at=_dt(r["updated_at"]),
        )

    # --- BillingAccounts ------------------------------------------------------------

    def can_manage(self, tenant: str, account_id: str) -> bool:
        acct = self._accounts.get_account(account_id)
        return acct is not None and acct.tenant == tenant

    def customer_id(self, account_id: str) -> str | None:
        r = self._row(account_id)
        return None if r is None else r["stripe_customer_id"]

    def coupon_allowed(self, account_id: str, coupon_id: str) -> bool:
        if coupon_id != DESIGN_PARTNER_COUPON.id:
            return False
        r = self._row(account_id)
        return r is not None and bool(r["design_partner"])

    # --- admin ----------------------------------------------------------------------

    def set_design_partner(
        self, account_id: str, on: bool, actor: str, tenant: str = DEFAULT_TENANT
    ) -> AccountBilling:
        """Allow (or stop allowing) the design-partner coupon for `account_id`."""
        acct = self._accounts.get_account(account_id)
        if acct is None or acct.tenant != tenant:
            raise UnknownAccountError(f"no account {account_id} in tenant {tenant}")
        with self._conn.transaction():
            row = self._ensure_row(account_id)
            if bool(row["design_partner"]) != on:
                self._conn.execute(
                    "UPDATE account_billing SET design_partner=?, updated_at=? WHERE account_id=?",
                    (int(on), _ts(self._accounts.now()), account_id),
                )
                self._audit(
                    tenant,
                    EVENT_DESIGN_PARTNER_SET,
                    actor,
                    {"account_id": account_id, "design_partner": on},
                )
        return self.get(account_id)

    # --- PlanSink -------------------------------------------------------------------

    def apply(self, change: PlanChange) -> None:
        """Apply a Stripe plan or status change to the account (see the module doc).
        Raises only on a storage failure (the webhook answers 503 and Stripe retries)."""
        acct = self._accounts.get_account(change.account_id)
        if acct is None:
            LOG.warning(
                "billing event %s (%s) names unknown account %r; ignored",
                change.event_id,
                change.event_type,
                change.account_id,
            )
            return
        at = _ts(change.occurred_at)
        with self._conn.transaction():
            row = self._ensure_row(acct.account_id)
            if row["plan_event_id"] == change.event_id:
                return  # this very event was applied already (a redelivery)
            plan_at, status_at = row["plan_event_at"], row["status_event_at"]
            status_fresh = status_at is None or at >= status_at
            plan_fresh = change.plan is not None and (plan_at is None or at >= plan_at)
            customer = row["stripe_customer_id"]
            new_customer = bool(
                change.customer_id
                and change.customer_id != customer
                and (customer is None or status_fresh)
            )
            if not (status_fresh or plan_fresh or new_customer):
                LOG.info(
                    "billing event %s for %s is older than the state applied; ignored",
                    change.event_id,
                    acct.account_id,
                )
                return
            sets: list[str] = ["updated_at=?"]
            params: list[object] = [_ts(self._accounts.now())]
            if new_customer:
                sets.append("stripe_customer_id=?")
                params.append(change.customer_id)
            if status_fresh:
                sets += ["subscription_status=?", "status_event_at=?"]
                params += [change.status, at]
                if change.subscription_id:
                    sets.append("subscription_id=?")
                    params.append(change.subscription_id)
            if plan_fresh:
                sets += ["plan_event_at=?", "plan_event_id=?"]
                params += [at, change.event_id]
            self._conn.execute(
                f"UPDATE account_billing SET {', '.join(sets)} WHERE account_id=?",  # noqa: S608  # column names are literals above; values are bound ? parameters  # nosec B608
                (*params, acct.account_id),
            )
            before = acct.plan
            if plan_fresh and change.plan is not None:
                acct = self._accounts.set_plan(
                    acct.account_id,
                    PlanName(change.plan.value),
                    STRIPE_ACTOR,
                    acct.tenant,
                    detail={
                        "source": "stripe",
                        "event_id": change.event_id,
                        "event_type": change.event_type,
                    },
                )
            self._audit(
                acct.tenant,
                EVENT_BILLING_EVENT,
                STRIPE_ACTOR,
                {
                    "account_id": acct.account_id,
                    "event_id": change.event_id,
                    "event_type": change.event_type,
                    "occurred_at": at,
                    "status": change.status if status_fresh else None,
                    "plan_from": before.value,
                    "plan_to": acct.plan.value,
                    "customer_id": change.customer_id if new_customer else None,
                    "livemode": change.livemode,
                },
            )


class SQLProcessedEvents:
    """`ProcessedEvents` in the gate database: a redelivery after a restart is still
    recognised."""

    def __init__(self, accounts: AccountService) -> None:
        self._store = _Store(accounts)
        self._clock = accounts.clock

    def seen(self, event_id: str) -> bool:
        if not table_exists(self._store.conn, self._store.dialect, tables.EVENTS):
            return False
        rows = self._store.conn.query(
            "SELECT 1 FROM billing_webhook_events WHERE event_id=?", (event_id,)
        )
        return bool(rows)

    def mark(self, event_id: str) -> None:
        self._store.ensure()
        self._store.conn.execute(
            "INSERT INTO billing_webhook_events (event_id, processed_at) VALUES (?,?) "
            "ON CONFLICT (event_id) DO NOTHING",
            (event_id, _ts(self._clock.now())),
        )


def wire_billing(
    settings: Settings,
    accounts: AccountService,
    *,
    transport: httpx.BaseTransport | None = None,
) -> tuple[BillingService, BillingLink]:
    """The billing service wired to `accounts` (what `scruple.api.app` mounts).

    Plan changes from the webhook reach the accounts (`BillingLink`), processed event
    ids are kept in the database, and `accounts.sink` becomes a `MeteringWorker`: a
    background thread, woken by each ingest, that delivers usage alerts
    (`scruple.accounts.alerts`) and, when a Stripe key is configured, sends the usage
    outbox to Stripe's meters (`scruple.billing.outbox`): with a key, every new
    `guard_checks` and `ci_cases` event is written to the outbox in its ingest
    transaction, and the worker also starts at once, so rows left by a restart are
    sent. A key Stripe would refuse (live without `stripe_allow_live`, malformed)
    leaves Stripe reporting off and is logged; checkout then answers 503 with the
    reason. `transport` is for tests."""
    from scruple.accounts.alerts import AlertDeliverer, AlertSettings
    from scruple.billing.api import BillingNotConfiguredError, BillingService
    from scruple.billing.outbox import METERED, MeteringWorker, OutboxSender, UsageOutbox

    link = BillingLink(accounts)
    billing = BillingService.from_settings(
        settings,
        plan_sink=link,
        accounts=link,
        processed=SQLProcessedEvents(accounts),
        transport=transport,
    )
    jobs: list[Callable[[], object]] = [AlertDeliverer(AlertSettings(accounts)).deliver_due]
    sender: OutboxSender | None = None
    if settings.stripe_secret_key is not None:
        try:
            client, _ = billing.stripe()
        except BillingNotConfiguredError as e:
            LOG.warning("Stripe usage reporting is off: %s", e)
        else:
            sender = OutboxSender(UsageOutbox(accounts), client, customer_for=link.customer_id)
            jobs.insert(0, sender.push)
            accounts.outbox_meters = METERED
    worker = MeteringWorker(jobs)
    accounts.sink = worker
    if sender is not None:
        worker.start()
    return billing, link


__all__ = [
    "EVENT_BILLING_EVENT",
    "EVENT_DESIGN_PARTNER_SET",
    "STRIPE_ACTOR",
    "AccountBilling",
    "BillingLink",
    "DesignPartnerIn",
    "SQLProcessedEvents",
    "wire_billing",
]
