"""What happens after the response: events become webhook deliveries, and decisions are
metered. Nothing here can slow or change a decision, and nothing here may raise."""

from __future__ import annotations

import hashlib
import logging
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from scruple.integrations.store import GateEvent, IntegrationStore
from scruple.integrations.webhooks import enqueue
from scruple.jobs.queue import JobQueue
from scruple.net.model import Doc
from scruple.net.service import Net
from scruple.pay import digest

if TYPE_CHECKING:
    from scruple.accounts.service import AccountService
    from scruple.storage import Storage

log = logging.getLogger("scruple.net")
CURSOR, PAGE = "webhooks", 500


def _event(tenant: str, d: Doc) -> GateEvent:
    return GateEvent(
        id="evt_" + digest([tenant, d.id])[:24],
        type=str(d.body["type"]),
        tenant=tenant,
        created_at=datetime.fromtimestamp(d.at / 1000, UTC),
        audit_seq=d.seq,
        audit_entry_hash=digest(d.body),
        data=dict(d.body["data"]),
    )


def pump(net: Net, storage: Storage, queue: JobQueue, tenant: str) -> int:
    """Queue a delivery for each event since the last time, for each endpoint that wants it.
    The cursor moves last and every step is idempotent, so a crash or a second worker repeats
    work and never loses or doubles a delivery. An endpoint gets no events older than itself."""
    store = IntegrationStore(storage.for_tenant(tenant))
    if tenant not in IntegrationStore.tenants(storage):
        return 0
    endpoints = [e for e in store.endpoints() if e.active]
    if not endpoints:
        return 0
    sent = 0
    while True:
        with net.db.begin(tenant, write=False) as tx:
            at = tx.doc("cursor", CURSOR)
            events = tx.docs("event", after=int(at.body["seq"]) if at else 0, limit=PAGE)
        if not events:
            return sent
        for e in (_event(tenant, d) for d in events):
            wanted = [x for x in endpoints if e.type in x.events and x.created_at <= e.created_at]
            if wanted:
                store.put_event(e)
            for endpoint in wanted:
                enqueue(store, queue, endpoint, e, e.created_at)
                sent += 1
        last = events[-1].seq
        with net.db.begin(tenant) as tx:
            now = tx.doc("cursor", CURSOR)
            if now is None or int(now.body["seq"]) < last:
                tx.put("cursor", CURSOR, {"seq": last}, at=net.now(), by="webhooks")


def meter(accounts: AccountService, tenant: str, payment: str) -> None:
    """One guard check per payment, however often it is retried. It counts for the tenant's
    first account; a tenant with no account is not metered."""
    from scruple.accounts.models import UsageIn
    from scruple.accounts.plans import Meter

    found = accounts.list_accounts(tenant)
    if not found:
        return
    first = min(found, key=lambda a: a.created_at)
    key = "net-" + hashlib.sha256(f"{tenant}\x00{payment}".encode()).hexdigest()[:40]
    event = UsageIn(
        meter=Meter.GUARD_CHECKS, quantity=1, occurred_at=accounts.now(), idempotency_key=key
    )
    accounts.ingest(first.account_id, [event])


class AfterWrite:
    """The `After` of a real deployment. `sweep` does the same for every tenant on a timer: it
    also closes holds nobody answered and finds payments the bank never showed."""

    def __init__(
        self, net: Net, storage: Storage, queue: JobQueue | None, accounts: AccountService | None
    ) -> None:
        self.net, self.storage, self.queue, self.accounts = net, storage, queue, accounts

    def __call__(self, tenant: str, payment: str | None) -> None:
        if payment is not None and self.accounts is not None:
            self._safely("metering", meter, self.accounts, tenant, payment)
        if self.queue is not None:
            self._safely("webhooks", pump, self.net, self.storage, self.queue, tenant)

    def sweep(self) -> None:
        for tenant in self.net.db.tenants():
            self._safely("sweep", self.net.tick, tenant)
            self(tenant, None)

    @staticmethod
    def _safely(what: str, do: Any, *args: Any) -> None:
        try:
            do(*args)
        except Exception as e:  # the payment was decided; the next write or sweep tries again
            log.error("%s failed after a write: %s", what, type(e).__name__)
