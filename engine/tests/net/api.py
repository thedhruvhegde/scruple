"""Two companies and their keys over a real app, for the API and isolation tests."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from fastapi.testclient import TestClient

from scruple.auth.authn import Authenticator
from scruple.auth.keys import ApiKeyService, ScryptParams
from scruple.auth.limits import Limits
from scruple.auth.ratelimit import Limit
from scruple.auth.rbac import key_permissions
from scruple.integrations.signing import LinkSigner
from scruple.net.app import create_net_app
from scruple.net.keys import Keyring
from scruple.net.service import Net
from scruple.net.store import SqlDb
from scruple.storage import SQLiteStorage

NOW = 1_800_000_000_000
DAY = 86_400_000
ACCOUNT = "GB00TEST000123456789"
ROLES = {"agent": "agent", "ada": "approver", "bo": "approver", "owner": "risk_admin",
         "erp": "records", "feed": "bank_feed", "eve": "auditor"}  # fmt: skip
OPEN = Limits(default=Limit(10**6, 10**6), anonymous=Limit(10**6, 10**6),
              auth_failures=Limit(10**6, 10**6))  # fmt: skip


@dataclass
class World:
    tenants: tuple[str, ...] = ("acme", "globex")
    limits: Limits = OPEN
    at: int = NOW
    storage: SQLiteStorage = field(default_factory=lambda: SQLiteStorage(":memory:"))
    after: list[tuple[str, str | None]] = field(default_factory=list)

    def __post_init__(self) -> None:
        db = SqlDb.of(self.storage)
        self.net = Net(db, Keyring(db, [b"0123456789abcdef0123456789abcdef"], NOW),
                       now=lambda: self.at, links=LinkSigner({"k": b"l" * 32}, "k"))  # fmt: skip
        self.keys = ApiKeyService(
            self.storage, params=ScryptParams(n=1024), permissions_for=key_permissions
        )
        self.tokens = {
            (tenant, who): self.keys.create(who, [], "test", tenant=tenant, roles=[role])[1]
            for tenant in self.tenants
            for who, role in ROLES.items()
        }
        self.app = create_net_app(
            self.net, Authenticator(self.keys), limits=self.limits,
            after=lambda tenant, payment: self.after.append((tenant, payment)),
        )  # fmt: skip
        self.http = TestClient(self.app)

    def call(self, who: str, method: str, path: str, body: Any = None, *,
             tenant: str = "acme", **kw: Any) -> Any:  # fmt: skip
        """The status and the JSON of one call made with one person's key."""
        headers = kw.pop("headers", {})
        if who:
            headers["X-API-Key"] = self.tokens[tenant, who].get_secret_value()
        sent = {} if body is None else {"json": body}
        r = self.http.request(method, path, headers=headers, **sent, **kw)
        return r.status_code, r.json()

    def ok(self, who: str, method: str, path: str, body: Any = None, **kw: Any) -> Any:
        status, out = self.call(who, method, path, body, **kw)
        assert status == 200, (method, path, out)
        return out

    def set_up(self, tenant: str = "acme") -> World:
        """A mandate, a supplier, and two orders that arrived and were invoiced."""
        mandate = {
            "principal": tenant, "agent": "agent", "currency": "USD", "per_payment_minor": 50_000,
            "total_minor": 100_000, "valid_from": NOW - DAY, "valid_until": NOW + 30 * DAY,
            "ask_over_minor": 20_000,
        }  # fmt: skip
        self.ok("owner", "PUT", "/v1/mandates/m1", mandate, tenant=tenant)
        account = {"id": ACCOUNT, "verified_at": NOW - 90 * DAY, "how": "known_contact"}
        payee = {"name": "Chairs Ltd", "accounts": [account]}
        self.ok("erp", "PUT", "/v1/records/payee/chairs", payee, tenant=tenant)
        for number, total in (("INV-1", 4_200), ("INV-2", 30_000)):
            lines = [{"item": "chair", "quantity": 1, "unit_minor": total}]
            order = {"payee": "chairs", "currency": "USD", "total_minor": total, "lines": lines}
            self.ok("erp", "PUT", f"/v1/records/order/PO-{number}", order, tenant=tenant)
            goods = {"order": f"PO-{number}", "lines": [{"item": "chair"}], "at": NOW - DAY}
            self.ok("erp", "PUT", f"/v1/records/receipt_of_goods/D-{number}", goods, tenant=tenant)
            invoice = order | {"order": f"PO-{number}"}
            self.ok("erp", "PUT", f"/v1/records/invoice/{number}", invoice, tenant=tenant)
        return self


def intent(
    id: str = "pay-1", amount: int = 4_200, ref: str = "INV-1", **more: Any
) -> dict[str, Any]:
    return {
        "id": id, "agent": "agent", "mandate": "m1", "amount_minor": amount, "currency": "USD",
        "payee": "chairs", "account": ACCOUNT, "rail": "ach", "reference": ref, **more,
    }  # fmt: skip
