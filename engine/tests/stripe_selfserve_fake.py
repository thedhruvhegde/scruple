"""An in-memory Stripe for the self-serve billing tests (`httpx.MockTransport`).

Every response is a copy of the vendored fixture object for its type
(tests/fixtures/stripe_selfserve) with the fields the request set, so scruple parses
Stripe's documented shapes. Every request is checked against the vendored list of
documented parameters for its operation: an undocumented form field fails the test.
Same `Idempotency-Key`, same answer, as Stripe does. No network.
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl

import httpx

FIX = Path(__file__).parent / "fixtures" / "stripe_selfserve"
SPEC: dict[str, Any] = json.loads((FIX / "spec3.selfserve.json").read_text())
RES: dict[str, Any] = json.loads((FIX / "fixtures3.selfserve.json").read_text())["resources"]
KEY = "sk_test_" + "Zx9Yw8Vu7Ts6Rq5P"

_TEMPLATES = [
    (m, re.compile("^" + re.sub(r"\{\w+\}", r"[^/]+", p) + "$"), f"{m} {p}")
    for m, p in (op.split(" ", 1) for op in SPEC["operations"])
]


def fixture(kind: str, **over: Any) -> dict[str, Any]:
    obj: dict[str, Any] = copy.deepcopy(RES[kind])
    obj.update(over)
    return obj


def unflatten(items: list[tuple[str, str]]) -> dict[str, Any]:
    """`a[b][0][c]=v` form fields back into nested dicts and lists."""
    root: dict[str, Any] = {}
    for key, value in items:
        parts = re.findall(r"[^\[\]]+", key)
        node: Any = root
        for i, part in enumerate(parts):
            last = i == len(parts) - 1
            if isinstance(node, list):
                idx = int(part)
                while len(node) <= idx:
                    node.append({})
                if last:
                    node[idx] = value
                else:
                    if not isinstance(node[idx], dict | list) or node[idx] == {}:
                        node[idx] = [] if parts[i + 1].isdigit() else {}
                    node = node[idx]
            else:
                if last:
                    node[part] = value
                else:
                    if part not in node:
                        node[part] = [] if parts[i + 1].isdigit() else {}
                    node = node[part]
    return root


def _err(status: int, code: str, message: str) -> httpx.Response:
    return httpx.Response(
        status, json={"error": {"type": "invalid_request_error", "code": code, "message": message}}
    )


class FakeStripe:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.meters: dict[str, dict[str, Any]] = {}
        self.products: dict[str, dict[str, Any]] = {}
        self.prices: dict[str, dict[str, Any]] = {}
        self.coupons: dict[str, dict[str, Any]] = {}
        self.customers: dict[str, dict[str, Any]] = {}
        self.sessions: list[dict[str, Any]] = []
        self.portal_sessions: list[dict[str, Any]] = []
        self.invoices: dict[str, dict[str, Any]] = {}
        self.invoice_items: list[dict[str, Any]] = []
        self.meter_events: dict[str, dict[str, Any]] = {}
        self.idem: dict[str, httpx.Response] = {}
        self.fail_next: list[int] = []
        self.livemode = False
        self._n = 0

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def _id(self, prefix: str) -> str:
        self._n += 1
        return f"{prefix}_fake{self._n:06d}"

    def writes(self) -> list[str]:
        return [f"{r.method} {r.url.path}" for r in self.requests if r.method == "POST"]

    # --- contract ------------------------------------------------------------------

    def _check(self, request: httpx.Request, form: list[tuple[str, str]]) -> None:
        path = request.url.path
        ops = [op for m, rx, op in _TEMPLATES if m == request.method and rx.match(path)]
        if path == "/v1/billing/meter_events":
            return  # covered by tests/test_billing_stripe.py against its own spec
        assert ops, f"undocumented operation {request.method} {path}"
        # A literal path (/v1/customers/search) wins over a template (/v1/customers/{x}).
        op = SPEC["operations"][sorted(ops, key=lambda o: "{" in o)[0]]
        for key, _ in form:
            top = key.split("[", 1)[0]
            assert top in op["params"], f"{request.method} {path}: undocumented {top}"
            second = re.findall(r"\[([^\]]+)\]", key)
            second = [s for s in second if not s.isdigit()]
            if top in op["nested"] and second and top != "metadata":
                assert second[0] in op["nested"][top], f"{path}: undocumented {key}"

    # --- dispatch ------------------------------------------------------------------

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        assert request.url.host == "api.stripe.com"
        assert request.headers["authorization"] == f"Bearer {KEY}"
        if self.fail_next:
            status = self.fail_next.pop(0)
            if status == 0:
                raise httpx.ConnectError("boom", request=request)
            return httpx.Response(status, json={"error": {"type": "api_error", "message": "x"}})
        if request.method == "GET":
            form = list(request.url.params.multi_items())
        else:
            if request.content:
                assert request.headers["content-type"] == "application/x-www-form-urlencoded"
            form = parse_qsl(request.content.decode(), keep_blank_values=True)
        self._check(request, form)
        key = request.headers.get("idempotency-key")
        if key and key in self.idem:
            return self.idem[key]
        resp = self._route(request.method, request.url.path, form)
        if key and resp.status_code < 300:
            self.idem[key] = resp
        return resp

    def _route(self, method: str, path: str, form: list[tuple[str, str]]) -> httpx.Response:
        data = unflatten(form)
        parts = path.strip("/").split("/")[1:]  # drop v1
        live = self.livemode
        if parts == ["billing", "meters"]:
            if method == "GET":
                return self._list(list(self.meters.values()))
            m = fixture(
                "billing.meter",
                id=self._id("mtr"),
                livemode=live,
                display_name=data["display_name"],
                event_name=data["event_name"],
                default_aggregation=data["default_aggregation"],
                customer_mapping=data["customer_mapping"],
                value_settings=data["value_settings"],
                status="active",
            )
            self.meters[m["id"]] = m
            return httpx.Response(200, json=m)
        if parts == ["billing", "meter_events"]:
            ev = {
                "object": "billing.meter_event",
                "created": 1,
                "event_name": data["event_name"],
                "identifier": data["identifier"],
                "livemode": live,
                "payload": data["payload"],
                "timestamp": int(data["timestamp"]),
            }
            self.meter_events.setdefault(data["identifier"], ev)
            return httpx.Response(200, json=ev)
        if parts[0] == "products":
            if len(parts) == 1:
                p = fixture("product", livemode=live, default_price=None, metadata={})
                p.update(data)
                p["active"] = True
                self.products[p["id"]] = p
                return httpx.Response(200, json=p)
            got = self.products.get(parts[1])
            if got is None:
                return _err(404, "resource_missing", f"No such product: '{parts[1]}'")
            p = got
            if method == "POST":
                if "active" in data:
                    data["active"] = data["active"] == "true"
                p.update(data)
            return httpx.Response(200, json=p)
        if parts[0] == "prices":
            if len(parts) == 1 and method == "GET":
                keys = list(data.get("lookup_keys") or [])
                found = [
                    p
                    for p in self.prices.values()
                    if p["lookup_key"] in keys and (data.get("active") != "true" or p["active"])
                ]
                return self._list(found)
            if len(parts) == 1:
                return self._create_price(data)
            p = self.prices[parts[1]]
            if "active" in data:
                p["active"] = data["active"] == "true"
            for k in ("nickname", "metadata"):
                if k in data:
                    p[k] = data[k]
            return httpx.Response(200, json=p)
        if parts[0] == "coupons":
            if len(parts) == 2:
                c = self.coupons.get(parts[1])
                if c is None:
                    return _err(404, "resource_missing", f"No such coupon: '{parts[1]}'")
                return httpx.Response(200, json=c)
            c = fixture(
                "coupon",
                id=data["id"],
                name=data["name"],
                percent_off=float(data["percent_off"]),
                duration=data["duration"],
                duration_in_months=int(data["duration_in_months"]),
                livemode=live,
                valid=True,
                redeem_by=None,
            )
            self.coupons[c["id"]] = c
            return httpx.Response(200, json=c)
        if parts == ["customers", "search"]:
            q = re.fullmatch(r"metadata\['(\w+)'\]:'([^']*)'", data["query"])
            assert q, data["query"]
            hits = [
                c for c in self.customers.values() if c["metadata"].get(q.group(1)) == q.group(2)
            ]
            return httpx.Response(
                200,
                json={"object": "search_result", "data": hits, "has_more": False, "url": path},
            )
        if parts == ["customers"]:
            c = fixture("customer", id=self._id("cus"), metadata=data.get("metadata", {}))
            self.customers[c["id"]] = c
            return httpx.Response(200, json=c)
        if parts == ["checkout", "sessions"]:
            sid = "cs_test_" + self._id("x").split("_", 1)[1]
            s = fixture(
                "checkout.session",
                id=sid,
                mode=data["mode"],
                customer=data["customer"],
                client_reference_id=data.get("client_reference_id"),
                metadata=data.get("metadata", {}),
                url=f"https://checkout.stripe.com/c/pay/{sid}",
                livemode=live,
                success_url=data["success_url"],
                cancel_url=data["cancel_url"],
            )
            s["_form"] = data
            self.sessions.append(s)
            out = {k: v for k, v in s.items() if k != "_form"}
            return httpx.Response(200, json=out)
        if parts == ["billing_portal", "sessions"]:
            s = fixture(
                "billing_portal.session",
                id=self._id("bps"),
                customer=data["customer"],
                return_url=data["return_url"],
                url="https://billing.stripe.com/p/session/test_fake",
                livemode=live,
            )
            self.portal_sessions.append(s)
            return httpx.Response(200, json=s)
        if parts == ["invoices"]:
            inv = fixture(
                "invoice",
                id=self._id("in"),
                customer=data["customer"],
                status="draft",
                metadata=data.get("metadata", {}),
                collection_method=data["collection_method"],
            )
            self.invoices[inv["id"]] = inv
            return httpx.Response(200, json=inv)
        if parts[0] == "invoices" and parts[-1] == "finalize":
            inv = self.invoices[parts[1]]
            inv["status"] = "open"
            inv["hosted_invoice_url"] = f"https://invoice.stripe.com/i/{inv['id']}"
            return httpx.Response(200, json=inv)
        if parts == ["invoiceitems"]:
            pd = data["price_data"]
            ii = fixture(
                "invoiceitem",
                id=self._id("ii"),
                customer=data["customer"],
                amount=int(pd["unit_amount"]) * int(data.get("quantity", "1")),
                currency=pd["currency"],
                description=data.get("description"),
                invoice=data.get("invoice"),
                metadata=data.get("metadata", {}),
            )
            ii["_product"] = pd["product"]
            self.invoice_items.append(ii)
            return httpx.Response(200, json={k: v for k, v in ii.items() if k != "_product"})
        raise AssertionError(f"unrouted {method} {path}")

    def _list(self, items: list[dict[str, Any]]) -> httpx.Response:
        return httpx.Response(
            200, json={"object": "list", "data": items, "has_more": False, "url": "/v1/x"}
        )

    def _create_price(self, d: dict[str, Any]) -> httpx.Response:
        key = d.get("lookup_key")
        holders = [p for p in self.prices.values() if p["lookup_key"] == key]
        if holders and d.get("transfer_lookup_key") != "true":
            return _err(400, "lookup_key_exists", "lookup_key in use")
        for p in holders:
            p["lookup_key"] = None
        rec = d["recurring"]
        tiers = None
        if "tiers" in d:
            tiers = []
            for t in d["tiers"]:
                dec = t["unit_amount_decimal"]
                tiers.append(
                    {
                        "flat_amount": None,
                        "flat_amount_decimal": None,
                        "unit_amount": int(dec) if dec.isdigit() else None,
                        "unit_amount_decimal": dec,
                        "up_to": None if t["up_to"] == "inf" else int(t["up_to"]),
                    }
                )
        unit = d.get("unit_amount")
        p = fixture(
            "price",
            id=self._id("price"),
            product=d["product"],
            currency=d["currency"],
            nickname=d.get("nickname"),
            lookup_key=key,
            metadata=d.get("metadata", {}),
            livemode=self.livemode,
            billing_scheme=d.get("billing_scheme", "per_unit"),
            tiers_mode=d.get("tiers_mode"),
            unit_amount=int(unit) if unit is not None else None,
            unit_amount_decimal=unit,
            recurring={
                "interval": rec["interval"],
                "interval_count": 1,
                "meter": rec.get("meter"),
                "trial_period_days": None,
                "usage_type": rec["usage_type"],
            },
            transform_quantity=None,
        )
        if tiers is not None:
            p["tiers"] = tiers
        self.prices[p["id"]] = p
        return httpx.Response(200, json=p)
